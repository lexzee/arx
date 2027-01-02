"""Writable WinFsp adapter for ARX.

The adapter decrypts metadata once at mount, maintains an in-memory namespace,
and decrypts only the AES-GCM chunks requested by Windows. Stage 5 permits one
writable mount of a vault across processes; full shared writable namespaces
remain a later-stage limitation.
"""
from __future__ import annotations

import hashlib
import os
import struct
import threading
import uuid
import weakref
from dataclasses import dataclass, field
from functools import wraps
from pathlib import Path, PureWindowsPath

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from .crypto import CHUNK_SIZE, MAGIC, VaultCryptoError, decrypt_bytes
from .paths import (
    validate_object_id,
    validate_vault_name,
    vault_name_collision_key,
)
from .mount_lock import acquire_writable_mount
from .vault import (
    VaultError,
    process_vault_lock,
    vault_lock,
    vault_path_key,
)

try:
    from winfspy import (
        BaseFileSystemOperations,
        FILE_ATTRIBUTE,
        NTStatusAccessDenied,
        NTStatusObjectNameNotFound,
        NTStatusNotADirectory,
        NTStatusDirectoryNotEmpty,
        NTStatusMediaWriteProtected,
        NTStatusObjectNameCollision,
        CREATE_FILE_CREATE_OPTIONS,
    )
    from winfspy.plumbing.security_descriptor import SecurityDescriptor
    from winfspy.plumbing.win32_filetime import filetime_now
except ImportError as exc:  # pragma: no cover - Windows integration dependency
    raise RuntimeError(
        "WinFsp and winfspy are required. Install WinFsp, then run "
        "`pip install winfspy`."
    ) from exc


@dataclass
class VaultNode:
    path: PureWindowsPath
    is_directory: bool
    object_id: str | None = None
    encrypted_path: Path | None = None
    file_size: int = 0
    chunk_offsets: tuple[int, ...] = ()
    chunk_lengths: tuple[int, ...] = ()
    nonce_prefix: bytes = b""

    creation_time: int = 0
    last_access_time: int = 0
    last_write_time: int = 0
    change_time: int = 0
    attributes: int = 0

    # ``identity`` is stable for the lifetime of a logical vault entry.  It is
    # deliberately separate from ``object_id``: flushing a file creates a new
    # encrypted object, while renaming a file must not create a new file.
    # ``attached`` is false for a node removed from the live namespace by a
    # replacement or delete.  Open handles retain that old node and its object.
    identity: str | None = None
    attached: bool = True
    parent: VaultNode | None = field(default=None, repr=False, compare=False)
    # Deletion is a property of the logical node, not of a pathname.  This
    # keeps a delete request attached to the right entry across renames and
    # prevents a stale handle from marking a replacement at the same path.
    delete_requested: bool = False
    delete_cancelled: bool = False

    def __post_init__(self):
        if self.identity is None:
            self.identity = uuid.uuid4().hex

    @property
    def name(self) -> str:
        return self.path.name


@dataclass
class FileWriteState:
    buffer: bytearray | None = None
    dirty: bool = False
    is_new: bool = False
    object_id: str | None = None
    contexts: list = None
    retired_object_ids: set = None
    identity: str | None = None
    node: VaultNode | None = None
    attached: bool = True

    def __post_init__(self):
        if self.contexts is None:
            self.contexts = []
        if self.retired_object_ids is None:
            self.retired_object_ids = set()
        if self.identity is None:
            self.identity = (
                self.node.identity if self.node is not None else self.object_id
            )


@dataclass
class OpenContext:
    node: VaultNode
    granted_access: int = 0
    delete_processed: bool = False
    closed: bool = False
    registered: bool = False
    registered_object_id: str | None = None
    write_state: FileWriteState | None = None
    # ``delete_on_close`` comes from FILE_DELETE_ON_CLOSE.  The node-level
    # request is shared by handles; cleanup_received lets the last local
    # cleanup finish a request when WinFsp does not set FspCleanupDelete.
    delete_on_close: bool = False
    delete_requested: bool = False
    cleanup_received: bool = False

    _buffer: bytearray | None = None
    _dirty: bool = False
    _is_new: bool = False

    @property
    def buffer(self):
        if self.write_state is not None:
            return self.write_state.buffer
        return self._buffer

    @buffer.setter
    def buffer(self, value):
        if self.write_state is not None:
            self.write_state.buffer = value
        else:
            self._buffer = value

    @property
    def dirty(self):
        if self.write_state is not None:
            return self.write_state.dirty
        return self._dirty

    @dirty.setter
    def dirty(self, value):
        if self.write_state is not None:
            self.write_state.dirty = value
        else:
            self._dirty = value

    @property
    def is_new(self):
        if self.write_state is not None:
            return self.write_state.is_new
        return self._is_new

    @is_new.setter
    def is_new(self, value):
        if self.write_state is not None:
            self.write_state.is_new = value
        else:
            self._is_new = value


class _VaultSharedState:
    """Process-local coherent state shared by mounts of one vault."""

    def __init__(self, lock):
        self.lock = lock
        self.root = PureWindowsPath("\\")
        self.nodes = {self.root: VaultNode(self.root, True)}
        self.folded_paths = {str(self.root).casefold(): self.root}
        self.open_handles: dict[str, int] = {}
        self.open_contexts: list[OpenContext] = []
        self.file_write_states: dict[str, FileWriteState] = {}
        self.pending_object_deletions: set[str] = set()
        self.initialized = False


def _with_operation_lock(method):
    @wraps(method)
    def wrapped(self, *args, **kwargs):
        with self._lock:
            return method(self, *args, **kwargs)

    return wrapped


def _synchronize_operation_callbacks(cls):
    """Serialize complete callbacks on the shared per-vault reentrant lock."""
    for name in (
        "create",
        "open",
        "cleanup",
        "close",
        "read",
        "write",
        "set_file_size",
        "overwrite",
        "flush",
        "get_file_info",
        "set_basic_info",
        "rename",
        "get_security",
        "set_security",
        "read_directory",
        "get_security_by_name",
        "get_dir_info_by_name",
        "can_delete",
        "set_delete",
        "get_volume_info",
    ):
        setattr(cls, name, _with_operation_lock(getattr(cls, name)))
    return cls


def _canonical_windows_path(file_name: str) -> PureWindowsPath:
    """Convert WinFsp's rooted Windows path into our canonical key."""
    path = PureWindowsPath(file_name)
    parts = [part for part in path.parts if part not in ("\\", "/", "")]
    if not parts:
        return PureWindowsPath("\\")
    relative = validate_vault_name("/".join(parts))
    return PureWindowsPath("\\") / PureWindowsPath(relative.replace("/", "\\"))


def _remap_windows_path(
    path: PureWindowsPath,
    old_path: PureWindowsPath,
    new_path: PureWindowsPath,
) -> PureWindowsPath:
    """Replace a path prefix without relying on its string length."""
    old_parts = old_path.parts
    path_parts = path.parts
    if len(path_parts) < len(old_parts) or any(
        left.casefold() != right.casefold()
        for left, right in zip(old_parts, path_parts)
    ):
        raise VaultError(f"Path is outside rename subtree: {path}")
    suffix = path_parts[len(old_parts):]
    if not suffix:
        return PureWindowsPath(new_path)
    return PureWindowsPath(new_path).joinpath(*suffix)


_POSIX_UNLINK_RENAME_FLAG = 0x20000000
_VOLUME_PARAMS_FLAGS_OFFSET = 36
_MINIMUM_POSIX_WINFSP_VERSION = 0x0001000A  # WinFsp 1.10 (2022)
_FILE_DELETE_ON_CLOSE = 0x00001000
_FSP_CLEANUP_DELETE = 0x01


def _check_posix_winfsp_support() -> None:
    """Refuse to mount with a driver that cannot implement POSIX semantics."""
    from winfspy.plumbing import ffi, lib, nt_success

    # Use the binding's own typedef: CFFI does not treat a separately spelled
    # uint32_t pointer as interchangeable with PUINT32 at a function call.
    version = ffi.new("PUINT32")
    try:
        result = lib.FspVersion(version)
    except (AttributeError, OSError) as exc:
        raise RuntimeError(
            "This winfspy installation cannot query the WinFsp version. "
            "Install WinFsp 2022 (1.10) or newer and rebuild winfspy."
        ) from exc
    if not nt_success(result):
        raise RuntimeError(
            "Unable to query the installed WinFsp version. Install WinFsp "
            "2022 (1.10) or newer to use open-handle rename semantics."
        )
    if version[0] < _MINIMUM_POSIX_WINFSP_VERSION:
        major = version[0] >> 16
        minor = version[0] & 0xFFFF
        raise RuntimeError(
            f"WinFsp {major}.{minor} does not support POSIX unlink/rename. "
            "Install WinFsp 2022 (1.10) or newer."
        )


def _enable_posix_unlink_rename(volume_params) -> None:
    """Set SupportsPosixUnlinkRename before FspFileSystemCreate copies params."""
    from winfspy.plumbing import ffi

    # The V0 fields occupy 36 bytes before the 32-bit flag word.  In WinFsp
    # 1.10+, SupportsPosixUnlinkRename is bit 29 (0x20000000) of that word.
    # Char-pointer arithmetic avoids adding another struct declaration to the
    # binding's CFFI instance.
    flags = ffi.cast(
        "PUINT32",
        ffi.cast("char *", volume_params) + _VOLUME_PARAMS_FLAGS_OFFSET,
    )
    flags[0] |= _POSIX_UNLINK_RENAME_FLAG


def _scan_encrypted_object(path: Path):
    """Validate the chunk framing and collect offsets without decrypting data."""
    offsets: list[int] = []
    lengths: list[int] = []
    total_plaintext = 0

    with path.open("rb") as src:
        if src.read(len(MAGIC)) != MAGIC:
            raise VaultError(f"Invalid encrypted object header: {path.name}")

        nonce_prefix = src.read(8)
        if len(nonce_prefix) != 8:
            raise VaultError(f"Truncated encrypted object: {path.name}")

        saw_partial_chunk = False
        while True:
            record_offset = src.tell()
            raw_length = src.read(4)
            if len(raw_length) != 4:
                raise VaultError(f"Truncated encrypted object: {path.name}")

            chunk_length = struct.unpack(">I", raw_length)[0]
            if chunk_length == 0:
                if src.read(1):
                    raise VaultError(f"Trailing data in encrypted object: {path.name}")
                break

            if saw_partial_chunk:
                raise VaultError(f"Invalid chunk sequence in object: {path.name}")
            if chunk_length < 16 or chunk_length > CHUNK_SIZE + 16:
                raise VaultError(f"Invalid encrypted chunk size: {path.name}")

            ciphertext = src.read(chunk_length)
            if len(ciphertext) != chunk_length:
                raise VaultError(f"Truncated encrypted chunk: {path.name}")

            plaintext_length = chunk_length - 16
            if plaintext_length <= 0 or plaintext_length > CHUNK_SIZE:
                raise VaultError(f"Invalid plaintext chunk size: {path.name}")

            offsets.append(record_offset)
            lengths.append(chunk_length)
            total_plaintext += plaintext_length
            if plaintext_length < CHUNK_SIZE:
                saw_partial_chunk = True

            if len(offsets) > 0xFFFFFFFF:
                raise VaultError("Encrypted object exceeds supported chunk count")

    return total_plaintext, tuple(offsets), tuple(lengths), nonce_prefix


@_synchronize_operation_callbacks
class ARXOperations(BaseFileSystemOperations):
    """Writable virtual view over one authenticated ARX."""

    MAX_EDIT_SIZE = 64 * 1024 * 1024

    # Weak values let an idle runtime disappear after its last mount adapter is
    # released, allowing a later remount to rebuild from current metadata.
    _shared_states = weakref.WeakValueDictionary()
    _shared_states_lock = threading.RLock()

    # A vault can be mounted more than once in a process.  Keep weak references
    # to active adapters so orphan collection and final-close reclamation do
    # not invalidate handles belonging to a peer mount.
    _active_instances = weakref.WeakSet()
    _active_instances_lock = threading.RLock()

    def __init__(self, vault, data_key: bytes):
        super().__init__()
        self.vault = vault
        self._data_key = data_key
        self._aes = AESGCM(data_key)
        self._security = SecurityDescriptor.from_string(
            "O:BAG:BAD:P(A;;FA;;;SY)(A;;FA;;;BA)(A;;FA;;;WD)"
        )
        self._shared_state_key, self._shared_state = self._acquire_shared_state(
            vault, data_key
        )
        self._lock = self._shared_state.lock
        self._root = self._shared_state.root
        self._nodes = self._shared_state.nodes
        self._folded_paths = self._shared_state.folded_paths
        self._open_handles = self._shared_state.open_handles
        # Unlike _open_handles, this includes directory contexts and contexts
        # whose file has no encrypted object.  Delete-on-close must account for
        # every handle, not only encrypted-file references.
        self._open_contexts = self._shared_state.open_contexts
        self._file_write_states = self._shared_state.file_write_states
        self._pending_object_deletions = (
            self._shared_state.pending_object_deletions
        )
        self._trace_next_open_id = 0
        self._trace_debug = False

        with self._active_instances_lock:
            self._active_instances.add(self)
        try:
            with self._lock:
                # Live mounts share one namespace.  If no contexts are open,
                # rebuilding is safe and ensures an idle remount observes any
                # metadata written through a direct Vault caller since the
                # previous mount.
                if not self._shared_state.initialized or not self._open_contexts:
                    # Serialize the metadata snapshot and mount-time orphan
                    # scan with Vault writers in other processes.  The
                    # in-memory namespace itself remains process-local.
                    with vault_lock(self.vault):
                        self._reset_shared_namespace()
                        peers = self._active_peers(self)
                        if not any(
                            peer._pending_object_deletions for peer in peers
                        ):
                            self.vault.collect_orphan_objects(data_key)
                        self._build_index(data_key)
                        self._refresh_volume_info()
                        self._shared_state.initialized = True
                else:
                    self._refresh_volume_info()
        except Exception:
            with self._lock:
                if not self._shared_state.initialized:
                    self._reset_shared_namespace()
            with self._active_instances_lock:
                self._active_instances.discard(self)
            raise

    @staticmethod
    def _vault_key(vault):
        try:
            vault_id = vault.vault_id
        except (AttributeError, OSError):
            vault_id = None
        return vault_path_key(vault), vault_id

    @classmethod
    def _acquire_shared_state(cls, vault, data_key: bytes):
        # Never share decrypted state across different keys, even if a vault
        # path and identifier are reused.  The fingerprint is not the key.
        key = (*cls._vault_key(vault), hashlib.sha256(data_key).hexdigest())
        with cls._shared_states_lock:
            state = cls._shared_states.get(key)
            if state is None:
                state = _VaultSharedState(process_vault_lock(vault))
                cls._shared_states[key] = state
            return key, state

    def _reset_shared_namespace(self) -> None:
        """Clear a partial or idle namespace before rebuilding it."""
        shared = self._shared_state
        shared.nodes.clear()
        shared.folded_paths.clear()
        root_node = VaultNode(shared.root, True)
        shared.nodes[shared.root] = root_node
        shared.folded_paths[str(shared.root).casefold()] = shared.root
        shared.open_handles.clear()
        shared.open_contexts.clear()
        shared.file_write_states.clear()
        shared.pending_object_deletions.clear()
        shared.initialized = False

    def _refresh_volume_info(self) -> None:
        file_size = sum(
            node.file_size
            for node in self._nodes.values()
            if not node.is_directory
        )
        self._volume_info = {
            "total_size": max(1024**3, file_size),
            "free_size": max(0, 1024**3 - file_size),
            "volume_label": "ARX",
        }

    def _build_index(self, data_key: bytes) -> None:
        from .crypto import decrypt_metadata

        try:
            metadata = decrypt_metadata(
                self.vault.metadata_path.read_bytes(),
                data_key,
                self.vault.vault_id,
            )
        except (OSError, VaultCryptoError) as exc:
            raise VaultError(f"Unable to read vault metadata: {exc}") from exc

        if not isinstance(metadata, dict):
            raise VaultError("Invalid vault metadata")

        objects = metadata.get("objects")
        if not isinstance(objects, dict):
            raise VaultError("Invalid vault objects index")

        directories = metadata.get("directories", [])
        if not isinstance(directories, list):
            raise VaultError("Invalid vault directories index")

        file_info = metadata.setdefault("file_info", {})
        if not isinstance(file_info, dict):
            raise VaultError("Invalid vault file information index")

        now = filetime_now()
        changed = False

        def apply_info(node: VaultNode, name: str) -> None:
            nonlocal changed

            info = file_info.get(name)
            if not isinstance(info, dict):
                info = {}
                file_info[name] = info
                changed = True

            defaults = {
                "creation_time": now,
                "last_access_time": now,
                "last_write_time": now,
                "change_time": now,
                "attributes": (
                    int(FILE_ATTRIBUTE.FILE_ATTRIBUTE_DIRECTORY)
                    if node.is_directory
                    else int(FILE_ATTRIBUTE.FILE_ATTRIBUTE_ARCHIVE)
                ),
            }

            for key, value in defaults.items():
                if key not in info:
                    info[key] = value
                    changed = True

            # Identities live in the existing file_info mapping rather than in
            # the object index, so old metadata remains readable and object
            # replacement does not change the logical file's identity.
            identity = info.get("identity")
            if identity is None:
                identity = uuid.uuid4().hex
                info["identity"] = identity
                changed = True
            else:
                try:
                    identity = validate_object_id(identity)
                except ValueError as exc:
                    raise VaultError(f"Invalid file identity: {identity!r}") from exc
            owner = vault_name_collision_key(name)
            previous_owner = identity_owners.get(identity)
            if previous_owner is not None and previous_owner != owner:
                raise VaultError(
                    f"Duplicate logical identity in metadata: {identity}"
                )
            identity_owners[identity] = owner
            node.identity = identity

            node.creation_time = int(info["creation_time"])
            node.last_access_time = int(info["last_access_time"])
            node.last_write_time = int(info["last_write_time"])
            node.change_time = int(info["change_time"])
            node.attributes = int(info["attributes"])

            if node.is_directory:
                node.attributes |= int(FILE_ATTRIBUTE.FILE_ATTRIBUTE_DIRECTORY)
            else:
                node.attributes &= ~int(FILE_ATTRIBUTE.FILE_ATTRIBUTE_DIRECTORY)

        collision_keys: set[str] = set()
        identity_owners: dict[str, str] = {}

        for stored_name, stored_value in objects.items():
            try:
                canonical_name = validate_vault_name(stored_name)
                object_id = (
                    stored_value
                    if isinstance(stored_value, str)
                    else stored_value["id"]
                )
                object_id = validate_object_id(object_id)
            except (KeyError, TypeError, ValueError) as exc:
                raise VaultError(
                    f"Invalid metadata entry: {stored_name!r}"
                ) from exc

            collision_key = canonical_name.casefold()
            if collision_key in collision_keys:
                raise VaultError(
                    f"Filename collision in metadata: {canonical_name}"
                )
            collision_keys.add(collision_key)

            encrypted_path = self.vault.objects_path / object_id
            if not encrypted_path.is_file():
                raise VaultError(f"Encrypted object is missing: {object_id}")

            size, offsets, lengths, nonce_prefix = _scan_encrypted_object(
                encrypted_path
            )
            win_path = _canonical_windows_path(canonical_name)

            parent = win_path.parent
            while parent != self._root:
                folded_parent = str(parent).casefold()
                actual_parent = self._folded_paths.get(folded_parent)

                if actual_parent is not None:
                    if not self._nodes[actual_parent].is_directory:
                        raise VaultError(
                            f"File/directory path collision: {parent}"
                        )
                else:
                    parent_node = VaultNode(parent, True)
                    self._nodes[parent] = parent_node
                    self._folded_paths[folded_parent] = parent
                    parent_name = parent.relative_to(self._root).as_posix()
                    apply_info(parent_node, parent_name)

                parent = parent.parent

            folded_file_path = str(win_path).casefold()
            if folded_file_path in self._folded_paths:
                raise VaultError(
                    f"Duplicate or case-colliding vault path: {canonical_name}"
                )

            node = VaultNode(
                path=win_path,
                is_directory=False,
                object_id=object_id,
                encrypted_path=encrypted_path,
                file_size=size,
                chunk_offsets=offsets,
                chunk_lengths=lengths,
                nonce_prefix=nonce_prefix,
            )
            apply_info(node, canonical_name)

            self._nodes[win_path] = node
            self._folded_paths[folded_file_path] = win_path

        for stored_name in directories:
            try:
                canonical_name = validate_vault_name(stored_name)
                win_path = _canonical_windows_path(canonical_name)
            except (TypeError, ValueError) as exc:
                raise VaultError(
                    f"Invalid directory entry: {stored_name!r}"
                ) from exc

            parent = win_path.parent
            while parent != self._root:
                parent_key = str(parent).casefold()
                actual_parent = self._folded_paths.get(parent_key)

                if actual_parent is not None:
                    if not self._nodes[actual_parent].is_directory:
                        raise VaultError(
                            f"File/directory path collision: {parent}"
                        )
                else:
                    parent_node = VaultNode(parent, True)
                    self._nodes[parent] = parent_node
                    self._folded_paths[parent_key] = parent
                    parent_name = parent.relative_to(self._root).as_posix()
                    apply_info(parent_node, parent_name)

                parent = parent.parent

            key = str(win_path).casefold()
            if key in self._folded_paths:
                existing = self._nodes[self._folded_paths[key]]
                if not existing.is_directory:
                    raise VaultError(
                        f"File/directory path collision: {canonical_name}"
                    )
                continue

            node = VaultNode(win_path, True)
            apply_info(node, canonical_name)
            self._nodes[win_path] = node
            self._folded_paths[key] = win_path

        self._refresh_parent_links()
        if changed:
            self.vault._save_metadata(metadata, data_key)

    def _node(self, file_name: str) -> VaultNode:
        path = _canonical_windows_path(file_name)
        actual_path = self._folded_paths.get(str(path).casefold())
        if actual_path is None:
            raise NTStatusObjectNameNotFound()
        return self._nodes[actual_path]


    @staticmethod
    def _access_flags(granted_access: int) -> tuple[bool, bool]:
        """
        Return (can_read, can_write) from the Windows granted-access mask.
        """
        mask = int(granted_access)

        read_mask = (
            0x80000000  # GENERIC_READ
            | 0x00000001  # FILE_READ_DATA
            | 0x00000008  # FILE_READ_EA
            | 0x00000080  # FILE_READ_ATTRIBUTES
        )

        write_mask = (
            0x40000000  # GENERIC_WRITE
            | 0x00000002  # FILE_WRITE_DATA
            | 0x00000004  # FILE_APPEND_DATA
            | 0x00000010  # FILE_WRITE_EA
            | 0x00000100  # FILE_WRITE_ATTRIBUTES
        )

        return bool(mask & read_mask), bool(mask & write_mask)

    def _register_handle(self, context: OpenContext) -> None:
        node = context.node

        with self._lock:
            # This diagnostic ID is monotonic for the lifetime of the adapter.
            # Unlike id(context) or a CFFI pointer, it is not reused after close.
            if not hasattr(context, "_arx_trace_open_id"):
                self._trace_next_open_id += 1
                context._arx_trace_open_id = self._trace_next_open_id

            if all(item is not context for item in self._open_contexts):
                self._open_contexts.append(context)

            if context.delete_on_close:
                context.delete_requested = True
                node.delete_requested = True
                node.delete_cancelled = False

            if node.is_directory or not node.object_id:
                return

            state = context.write_state or self._get_file_write_state(node)
            context.write_state = state
            identity = node.identity or state.object_id
            state.identity = identity
            state.node = node
            state.attached = node.attached
            if state.object_id is None:
                state.object_id = node.object_id
            self._file_write_states[identity] = state

            if all(item is not context for item in state.contexts):
                state.contexts.append(context)

            object_id = state.object_id or node.object_id

            self._open_handles[object_id] = (
                self._open_handles.get(object_id, 0) + 1
            )

            context.registered_object_id = object_id
            context.registered = True

    def _unregister_handle(self, context: OpenContext) -> None:
        with self._lock:
            if context.closed:
                return

            context.closed = True
            self._open_contexts[:] = [
                item for item in self._open_contexts if item is not context
            ]
            state = context.write_state

            if state is not None:
                for index, item in enumerate(state.contexts):
                    if item is context:
                        del state.contexts[index]
                        break

            if context.registered:
                object_id = context.registered_object_id

                if object_id:
                    count = self._open_handles.get(object_id, 0)
                    if count <= 1:
                        self._open_handles.pop(object_id, None)
                    else:
                        self._open_handles[object_id] = count - 1

                    self._delete_object_if_unreferenced(object_id)

                context.registered = False
                context.registered_object_id = None

            if state is not None:
                self._release_retired_objects(state)

            # A peer may have deferred one of our objects because this handle
            # was its last reference.  Retry pending deletions now that the
            # reference count has changed.
            self._retry_pending_deletions(self)

    def _contexts_for_node(self, node: VaultNode) -> list[OpenContext]:
        return [
            context for context in self._open_contexts
            if context.node is node
            or context.node.identity == node.identity
        ]

    def _all_contexts_cleaned_up(self, node: VaultNode) -> bool:
        # Closed contexts have already been removed by _unregister_handle.
        # Treat an unexpectedly closed entry as cleaned up as well, so a close
        # fallback cannot leave a delete request stuck forever.
        return all(
            context.cleanup_received or context.closed
            for context in self._contexts_for_node(node)
        )

    @classmethod
    def _retry_pending_deletions(cls, source) -> None:
        for instance in [source, *cls._active_peers(source)]:
            try:
                pending = list(instance._pending_object_deletions)
            except RuntimeError:
                continue
            for object_id in pending:
                try:
                    instance._delete_object_if_unreferenced(object_id)
                except RuntimeError:
                    # A concurrently changing peer state is retried on a
                    # subsequent close or mount; never risk premature cleanup.
                    continue

    def _retarget_shared_state_after_replace(
        self,
        context: OpenContext,
        old_id: str,
        new_id: str,
        size: int,
    ) -> None:
        state = context.write_state

        if state is None:
            raise VaultError("Missing shared file write state")

        with self._lock:
            # The old generation remains pending until the last handle in this
            # logical file state closes.  This is intentionally stronger than
            # merely keeping it alive during the metadata update.
            state.retired_object_ids.add(old_id)
            self._pending_object_deletions.add(old_id)

            # Rebind every registered handle to the new encrypted generation.
            # Handles are rebound individually so an unusual partially-open
            # state cannot leave a stale reference count behind.
            for handle in state.contexts:
                if not handle.registered:
                    continue
                registered_id = handle.registered_object_id
                if registered_id != new_id:
                    if registered_id:
                        count = self._open_handles.get(registered_id, 0)
                        if count <= 1:
                            self._open_handles.pop(registered_id, None)
                        else:
                            self._open_handles[registered_id] = count - 1
                    self._open_handles[new_id] = (
                        self._open_handles.get(new_id, 0) + 1
                    )
                handle.registered_object_id = new_id

            state.object_id = new_id
            state.node = context.node
            state.attached = context.node.attached
            identity = state.identity or context.node.identity
            state.identity = identity

            # Older stages keyed this map by object ID.  Remove any such key
            # while retaining the stable-identity key used by this stage.
            for key, value in list(self._file_write_states.items()):
                if value is state and key != identity:
                    self._file_write_states.pop(key, None)
            self._file_write_states[identity] = state

            # Open contexts and the namespace share VaultNode instances.  Use
            # identity-based de-duplication anyway so this remains safe if a
            # caller supplies a snapshot node.
            nodes = {}
            for handle in state.contexts:
                nodes[id(handle.node)] = handle.node
            namespace_node = next(
                (
                    node for node in self._nodes.values()
                    if node.identity == context.node.identity
                ),
                None,
            )
            if namespace_node is not None:
                nodes[id(namespace_node)] = namespace_node
            for node in nodes.values():
                self._refresh_file_node(node, new_id, size)

    @staticmethod
    def _require_read(context: OpenContext) -> None:
        can_read, _ = ARXOperations._access_flags(
            context.granted_access
        )
        if not can_read:
            raise NTStatusAccessDenied()


    @staticmethod
    def _require_write(context: OpenContext) -> None:
        _, can_write = ARXOperations._access_flags(
            context.granted_access
        )
        if not can_write:
            raise NTStatusAccessDenied()

        if context.node.attributes & int(FILE_ATTRIBUTE.FILE_ATTRIBUTE_READONLY):
            raise NTStatusAccessDenied()



    @staticmethod
    def _file_attributes(node: VaultNode) -> int:
        attributes = node.attributes

        if node.is_directory:
            attributes |= int(FILE_ATTRIBUTE.FILE_ATTRIBUTE_DIRECTORY)
            attributes &= ~int(FILE_ATTRIBUTE.FILE_ATTRIBUTE_NORMAL)
        else:
            attributes &= ~int(FILE_ATTRIBUTE.FILE_ATTRIBUTE_DIRECTORY)
            if attributes == 0:
                attributes = int(FILE_ATTRIBUTE.FILE_ATTRIBUTE_ARCHIVE)

        return attributes


    @staticmethod
    def _index_number(node_or_path) -> int:
        # A Windows file index identifies the logical entry, not its current
        # pathname.  In particular it must not change after a rename.
        if isinstance(node_or_path, VaultNode):
            path = node_or_path.path
            identity = node_or_path.identity
        else:
            path = node_or_path
            identity = None
        key = identity or str(path).casefold()
        return int.from_bytes(
            hashlib.sha256(key.encode("utf-8")).digest()[:8],
            "little",
        )


    def _file_info(self, node: VaultNode) -> dict:
        size = node.file_size
        allocation = ((size + 4095) // 4096) * 4096

        return {
            "file_attributes": self._file_attributes(node),
            "allocation_size": allocation,
            "file_size": size,
            "creation_time": node.creation_time,
            "last_access_time": node.last_access_time,
            "last_write_time": node.last_write_time,
            "change_time": node.change_time,
            "index_number": self._index_number(node),
        }

    def _store_node_info(self, node: VaultNode) -> None:
        if node.path == self._root:
            return
        if not node.attached:
            raise VaultError("Cannot update metadata for a detached node")

        relative_name = node.path.relative_to(self._root).as_posix()

        self.vault.update_file_info(
            relative_name,
            {
                "identity": node.identity,
                "creation_time": node.creation_time,
                "last_access_time": node.last_access_time,
                "last_write_time": node.last_write_time,
                "change_time": node.change_time,
                "attributes": self._file_attributes(node),
            },
            self._data_key,
        )


    def _initialize_node_info(
        self,
        node: VaultNode,
        requested_attributes: int = 0,
    ) -> None:
        now = filetime_now()

        node.creation_time = now
        node.last_access_time = now
        node.last_write_time = now
        node.change_time = now

        if node.is_directory:
            node.attributes = int(FILE_ATTRIBUTE.FILE_ATTRIBUTE_DIRECTORY)
        else:
            node.attributes = int(FILE_ATTRIBUTE.FILE_ATTRIBUTE_ARCHIVE)

        requested_attributes = int(requested_attributes or 0)

        if requested_attributes not in (
            0,
            int(FILE_ATTRIBUTE.INVALID_FILE_ATTRIBUTES),
        ):
            node.attributes = requested_attributes

        if node.is_directory:
            node.attributes |= int(FILE_ATTRIBUTE.FILE_ATTRIBUTE_DIRECTORY)
        else:
            node.attributes &= ~int(FILE_ATTRIBUTE.FILE_ATTRIBUTE_DIRECTORY)
            if node.attributes == 0:
                node.attributes = int(FILE_ATTRIBUTE.FILE_ATTRIBUTE_ARCHIVE)

        self._store_node_info(node)

    def _get_file_write_state(self, node: VaultNode) -> FileWriteState:
        if not node.object_id:
            raise VaultError("File has no encrypted object")

        # Object IDs identify encrypted generations and change on every flush.
        # The logical identity remains stable across flushes, renames, and
        # replacement of a different file at the same pathname.
        identity = node.identity or node.object_id
        state = self._file_write_states.get(identity)

        if state is None:
            state = FileWriteState(
                object_id=node.object_id,
                identity=identity,
                node=node,
                attached=node.attached,
            )
            self._file_write_states[identity] = state
        else:
            state.node = node
            state.attached = node.attached

        return state


    def _trace_object_deletion(self, object_id: str, reason: str, **details) -> None:
        """Report why a pending object was retained when debug tracing is on."""
        if not self._trace_debug:
            return
        import sys

        suffix = " ".join(f"{key}={value}" for key, value in details.items())
        print(
            f"ARX:object-delete object={object_id} reason={reason}"
            + (f" {suffix}" if suffix else ""),
            file=sys.stderr,
            flush=True,
        )

    def _delete_object_if_unreferenced(self, object_id: str) -> None:
        open_count = self._open_handles.get(object_id, 0)
        if open_count > 0:
            if object_id in self._pending_object_deletions:
                self._trace_object_deletion(
                    object_id, "open-handle", open_count=open_count
                )
            return
        if object_id not in self._pending_object_deletions:
            return
        self._trace_object_deletion(object_id, "pending", open_count=open_count)

        # Never collect an object that is still the current generation of a
        # live namespace entry, even if metadata and the in-memory index are
        # temporarily out of sync during an operation.
        live_nodes = [
            node
            for node in list(self._nodes.values())
            if node.attached
            and not node.is_directory
            and node.object_id == object_id
        ]
        if live_nodes:
            self._trace_object_deletion(
                object_id,
                "live-namespace",
                nodes=[f"{node.path}:{node.object_id}" for node in live_nodes],
            )
            return

        # A state keeps all of its retired generations until its final handle
        # closes.  This also covers a detached node whose current object was
        # retired by replacement or deletion.
        open_states = [
            state
            for state in list(self._file_write_states.values())
            if state.contexts
            and (
                state.object_id == object_id
                or object_id in state.retired_object_ids
            )
        ]
        if open_states:
            self._trace_object_deletion(
                object_id,
                "open-state",
                states=[
                    f"0x{id(state):x}:{state.object_id}"
                    for state in open_states
                ],
            )
            return

        if self._object_has_peer_reference(self, object_id):
            self._trace_object_deletion(object_id, "peer-reference")
            return

        try:
            object_id = validate_object_id(object_id)
        except ValueError:
            self._trace_object_deletion(object_id, "invalid-object-id")
            return
        object_path = self.vault.objects_path / object_id
        try:
            object_path.unlink(missing_ok=True)
        except OSError as exc:
            # Windows can transiently deny deletion while another thread has
            # the object open.  Keep it pending for a later retry.
            self._trace_object_deletion(
                object_id,
                "unlink-error",
                errno=exc.errno,
                winerror=getattr(exc, "winerror", None),
                error=str(exc),
            )
            return

        try:
            # DeleteFile can report success while leaving a delete-pending
            # name visible until the last handle closes.  Enumerate on
            # Windows even when exists() hides that state; elsewhere only
            # inspect the directory if unlink left a name behind.
            if os.name == "nt" or object_path.exists():
                with os.scandir(object_path.parent) as entries:
                    still_listed = any(
                        entry.name == object_id for entry in entries
                    )
            else:
                still_listed = False
        except OSError as exc:
            self._trace_object_deletion(
                object_id,
                "verification-error",
                errno=exc.errno,
                winerror=getattr(exc, "winerror", None),
                error=str(exc),
            )
            return
        if still_listed:
            self._trace_object_deletion(object_id, "delete-pending")
            return

        self._pending_object_deletions.discard(object_id)
        self._trace_object_deletion(object_id, "unlinked")

    def _retire_object(self, object_id: str, state: FileWriteState | None = None):
        if not object_id:
            return
        self._pending_object_deletions.add(object_id)

        if state is not None:
            state.retired_object_ids.add(object_id)

        self._delete_object_if_unreferenced(object_id)

    def _subtree_nodes(self, node: VaultNode) -> list[tuple[PureWindowsPath, VaultNode]]:
        """Return nodes belonging to *node* by identity, never just by path."""
        removed = []
        for path, candidate in list(self._nodes.items()):
            ancestor = candidate
            while ancestor is not None:
                if ancestor.identity == node.identity:
                    removed.append((path, candidate))
                    break
                ancestor = ancestor.parent
        return removed

    def _validate_delete(self, node: VaultNode) -> None:
        if node.path == self._root:
            raise NTStatusAccessDenied()
        if node.is_directory and any(
            candidate is not node
            for _path, candidate in self._subtree_nodes(node)
        ):
            raise NTStatusDirectoryNotEmpty()

    def _delete_node(self, node: VaultNode) -> None:
        """Remove an attached logical node and retain its objects for handles."""
        if not self._is_attached(node):
            return
        self._validate_delete(node)

        relative_name = node.path.relative_to(self._root).as_posix()
        try:
            displaced_id = self.vault.delete_path(
                relative_name,
                self._data_key,
                allow_implicit_directory=node.is_directory,
            )
        except VaultError as exc:
            if "not empty" in str(exc).lower():
                raise NTStatusDirectoryNotEmpty() from exc
            raise NTStatusAccessDenied() from exc

        # Parent links, rather than a pathname prefix, identify the old
        # subtree.  A replacement directory at the same pathname has a new
        # identity and its children must not be detached with the old node.
        removed = self._subtree_nodes(node)
        if not any(candidate is node for _path, candidate in removed):
            removed.append((node.path, node))
        for path, candidate in removed:
            self._detach_node(candidate)
            folded = str(path).casefold()
            mapped_path = self._folded_paths.get(folded)
            mapped_node = (
                self._nodes.get(mapped_path) if mapped_path is not None else None
            )
            if self._nodes.get(path) is candidate:
                self._nodes.pop(path, None)
            if mapped_node is candidate:
                self._folded_paths.pop(folded, None)

        state = self._file_write_states.get(node.identity)
        if displaced_id:
            # _detach_node normally already retired this ID.  Keep this
            # fallback for metadata/index mismatches without unlinking early.
            self._retire_object(displaced_id, state)
        self._refresh_parent_links()
        for context in self._contexts_for_node(node):
            context.delete_processed = True

    def _detach_node(self, node: VaultNode) -> None:
        """Detach a replaced/deleted node without invalidating its handles."""
        node.attached = False
        state = self._file_write_states.get(node.identity)
        if state is not None:
            state.attached = False
            # Uncommitted data must not turn into writes to a replacement at
            # the same pathname.  Reads fall back to the retained old object.
            state.buffer = None
            state.dirty = False
            state.is_new = False
        if node.object_id:
            self._retire_object(node.object_id, state)


    def _release_retired_objects(self, state: FileWriteState) -> None:
        if state.contexts:
            return

        for object_id in tuple(state.retired_object_ids):
            self._pending_object_deletions.add(object_id)
            self._delete_object_if_unreferenced(object_id)

        state.retired_object_ids.clear()

        identity = state.identity
        if identity and self._file_write_states.get(identity) is state:
            self._file_write_states.pop(identity, None)
        # Compatibility with states created by an earlier stage.
        if (
            state.object_id
            and self._file_write_states.get(state.object_id) is state
        ):
            self._file_write_states.pop(state.object_id, None)


    def get_volume_info(self):
        return self._volume_info

    def get_security_by_name(self, file_name):
        node = self._node(file_name)
        return (
            self._file_attributes(node),
            self._security.handle,
            self._security.size,
        )

    def _refresh_parent_links(self) -> None:
        for node in self._nodes.values():
            if node.path == self._root:
                node.parent = None
                continue
            parent_path = self._folded_paths.get(
                str(node.path.parent).casefold()
            )
            node.parent = (
                self._nodes.get(parent_path) if parent_path is not None else None
            )

    def _is_attached(self, node: VaultNode) -> bool:
        if not node.attached:
            return False
        actual_path = self._folded_paths.get(str(node.path).casefold())
        return (
            actual_path is not None
            and self._nodes[actual_path].identity == node.identity
        )

    def _require_attached(self, context: OpenContext) -> None:
        if not self._is_attached(context.node):
            raise NTStatusAccessDenied()

    def open(self, file_name, create_options, granted_access):
        with self._lock:
            path = _canonical_windows_path(file_name)
            folded = str(path).casefold()
            actual_path = self._folded_paths.get(folded)

            if actual_path is None:
                raise NTStatusObjectNameNotFound()

            # Share the logical node, not a path-based snapshot.  Renaming a
            # node therefore updates every existing handle, including handles
            # for children of a renamed directory.  Replacement removes the
            # old node from the namespace instead of mutating that shared node.
            node = self._nodes[actual_path]
            delete_on_close = bool(create_options & _FILE_DELETE_ON_CLOSE)

            # A delete-pending node must not be resurrected by a new open.
            # Existing handles retain their detached node after deletion and
            # remain readable, but path-based opens go through this check.
            if node.delete_requested:
                raise NTStatusAccessDenied()
            if delete_on_close and path == self._root:
                raise NTStatusAccessDenied()

            if not node.is_directory:
                if node.attributes & int(
                    FILE_ATTRIBUTE.FILE_ATTRIBUTE_READONLY
                ):
                    _, can_write = self._access_flags(granted_access)
                    if can_write:
                        raise NTStatusAccessDenied()

            state = None if node.is_directory else self._get_file_write_state(node)

            context = OpenContext(
                node=node,
                granted_access=int(granted_access),
                delete_on_close=delete_on_close,
                write_state=state,
            )

            self._register_handle(context)
            return context


    def close(self, file_context):
        with self._lock:
            if file_context.closed:
                return None

            node = file_context.node
            # WinFsp normally sends Cleanup before Close.  Keep a close
            # fallback for callback-level users and for drivers that coalesce
            # the two notifications; never flush an ordinary close here.
            file_context.cleanup_received = True
            self._unregister_handle(file_context)

            # A delete-on-close request can arrive without FspCleanupDelete
            # when another file node shares the Windows name record.  Once
            # every local handle has cleaned up (or closed), finish it.  The
            # node identity check prevents this from touching a replacement.
            if (
                node.delete_requested
                and self._is_attached(node)
                and self._all_contexts_cleaned_up(node)
            ):
                self._delete_node(node)

            self._retry_pending_deletions(self)
        return None

    def get_file_info(self, file_context):
        info = self._file_info(file_context.node)
        if file_context.buffer is not None and not file_context.node.is_directory:
            size = len(file_context.buffer)
            info["file_size"] = size
            info["allocation_size"] = ((size + 4095) // 4096) * 4096
        return info

    def get_security(self, file_context):
        return self._security

    @classmethod
    def _active_peers(cls, source) -> list:
        vault_key = vault_path_key(source.vault)
        with cls._active_instances_lock:
            instances = list(cls._active_instances)
        peers = []
        for instance in instances:
            if instance is source:
                continue
            if vault_path_key(instance.vault) == vault_key:
                peers.append(instance)
        return peers

    @classmethod
    def _object_has_peer_reference(cls, source, object_id: str) -> bool:
        for peer in cls._active_peers(source):
            try:
                # Snapshot peer dictionaries without taking their locks.  A
                # concurrent peer operation must conservatively postpone
                # collection rather than cause a dictionary-size error.
                open_count = peer._open_handles.get(object_id, 0)
                states = list(peer._file_write_states.values())
            except RuntimeError:
                return True
            if open_count > 0:
                return True
            for state in states:
                if state.contexts and (
                    state.object_id == object_id
                    or object_id in state.retired_object_ids
                ):
                    return True
        return False

    def read_directory(self, file_context, marker):
        node = file_context.node
        if not node.is_directory:
            raise NTStatusNotADirectory()

        entries = []
        if node.path != self._root:
            entries.append({"file_name": ".", **self._file_info(node)})
            if node.parent is not None:
                entries.append({"file_name": "..", **self._file_info(node.parent)})

        # Parent links are logical identities.  A replacement at the same
        # pathname has a different identity and therefore cannot leak its
        # children into a detached directory handle.
        children = [
            child for child in self._nodes.values()
            if child is not node
            and child.parent is not None
            and child.parent.identity == node.identity
        ]
        entries.extend(
            {"file_name": child.name, **self._file_info(child)}
            for child in children
        )
        entries.sort(key=lambda item: (item["file_name"].casefold(), item["file_name"]))

        if marker is not None:
            marker_key = (marker.casefold(), marker)
            entries = [
                entry for entry in entries
                if (entry["file_name"].casefold(), entry["file_name"]) > marker_key
            ]
        return entries

    def get_dir_info_by_name(self, file_context, file_name):
        parent = file_context.node
        if not parent.is_directory:
            raise NTStatusNotADirectory()

        if self._is_attached(parent):
            # Preserve support for WinFsp's relative nested-name form.
            child_path = parent.path / file_name
            actual_path = self._folded_paths.get(str(child_path).casefold())
            if actual_path is not None:
                child = self._nodes[actual_path]
                return {"file_name": child.name, **self._file_info(child)}

        # A detached directory can only be empty under the supported delete /
        # replacement rules, but identity-based lookup is safe if older
        # metadata ever leaves children attached to that old node.
        child = next(
            (
                candidate for candidate in self._nodes.values()
                if candidate.parent is not None
                and candidate.parent.identity == parent.identity
                and candidate.name.casefold() == file_name.casefold()
            ),
            None,
        )
        if child is None:
            raise NTStatusObjectNameNotFound()
        return {"file_name": child.name, **self._file_info(child)}

    def read(self, file_context, offset: int, length: int) -> bytes:
        self._require_read(file_context)
        node = file_context.node
        if node.is_directory:
            raise NTStatusNotADirectory()
        if offset < 0 or length < 0:
            raise NTStatusAccessDenied()
        
        state = file_context.write_state

        if state is not None and state.buffer is not None:
            buffer = state.buffer

            if offset >= len(buffer):
                return b""

            return bytes(buffer[offset:offset + length])
        if file_context.buffer is not None:
            return bytes(file_context.buffer[offset:offset + length])
        if length == 0 or offset >= node.file_size:
            return b""

        end = min(node.file_size, offset + length)
        first_chunk = offset // CHUNK_SIZE
        last_chunk = (end - 1) // CHUNK_SIZE
        output = bytearray()

        assert node.encrypted_path is not None
        with node.encrypted_path.open("rb") as src:
            for chunk_index in range(first_chunk, last_chunk + 1):
                src.seek(node.chunk_offsets[chunk_index])
                raw_length = src.read(4)
                if len(raw_length) != 4:
                    raise NTStatusAccessDenied()
                chunk_length = struct.unpack(">I", raw_length)[0]
                if chunk_length != node.chunk_lengths[chunk_index]:
                    raise NTStatusAccessDenied()
                ciphertext = src.read(chunk_length)
                if len(ciphertext) != chunk_length:
                    raise NTStatusAccessDenied()

                nonce = node.nonce_prefix + struct.pack(">I", chunk_index)
                aad = MAGIC + struct.pack(">I", chunk_index)
                try:
                    plaintext = self._aes.decrypt(nonce, ciphertext, aad)
                except InvalidTag as exc:
                    raise NTStatusAccessDenied() from exc

                chunk_start = chunk_index * CHUNK_SIZE
                slice_start = max(offset, chunk_start) - chunk_start
                slice_end = min(end, chunk_start + len(plaintext)) - chunk_start
                output.extend(plaintext[slice_start:slice_end])

        return bytes(output)

    def _refresh_file_node(self, node: VaultNode, object_id: str, size: int) -> None:
        encrypted_path = self.vault.objects_path / object_id
        scanned_size, offsets, lengths, nonce_prefix = _scan_encrypted_object(encrypted_path)
        node.object_id = object_id
        node.encrypted_path = encrypted_path
        node.file_size = scanned_size
        node.chunk_offsets = offsets
        node.chunk_lengths = lengths
        node.nonce_prefix = nonce_prefix

    def _ensure_buffer(self, context: OpenContext) -> bytearray:
        node = context.node
        if node.is_directory:
            raise NTStatusAccessDenied()
        if context.buffer is None:
            if node.file_size > self.MAX_EDIT_SIZE:
                raise NTStatusAccessDenied()
            try:
                # Decrypt the node's own object, not the object currently at
                # node.path.  The latter may belong to a replacement after a
                # rename, or may no longer exist after deletion.
                if node.encrypted_path is None:
                    raise VaultError("File has no encrypted object")
                context.buffer = bytearray(
                    decrypt_bytes(node.encrypted_path, self._data_key)
                )
            except Exception as exc:
                raise NTStatusAccessDenied() from exc
        return context.buffer

    def create(
        self, file_name, create_options, granted_access, file_attributes,
        security_descriptor, allocation_size
    ):
        path = _canonical_windows_path(file_name)
        if path == self._root:
            raise NTStatusObjectNameCollision()

        with self._lock:
            key = str(path).casefold()
            if key in self._folded_paths:
                raise NTStatusObjectNameCollision()

            parent_key = str(path.parent).casefold()
            actual_parent = self._folded_paths.get(parent_key)
            if actual_parent is None:
                raise NTStatusObjectNameNotFound()
            if not self._nodes[actual_parent].is_directory:
                raise NTStatusNotADirectory()

            relative_name = path.relative_to(self._root).as_posix()
            is_directory = bool(
                create_options & CREATE_FILE_CREATE_OPTIONS.FILE_DIRECTORY_FILE
            )
            delete_on_close = bool(create_options & _FILE_DELETE_ON_CLOSE)
            try:
                if is_directory:
                    self.vault.create_directory(relative_name, self._data_key)
                    node = VaultNode(path, True)
                    
                    self._initialize_node_info(node, file_attributes)
                    
                    context = OpenContext(
                        node=node,
                        granted_access=int(granted_access),
                        delete_on_close=delete_on_close,
                    )
                else:
                    object_id = self.vault.create_file(relative_name, self._data_key)
                    encrypted_path = self.vault.objects_path / object_id
                    size, offsets, lengths, nonce_prefix = _scan_encrypted_object(encrypted_path)
                    node = VaultNode(
                        path, False, object_id, encrypted_path,
                        size, offsets, lengths, nonce_prefix
                    )
                    self._initialize_node_info(node, file_attributes)
                    state = FileWriteState(
                        buffer=bytearray(),
                        dirty=False,
                        is_new=True,
                        object_id=object_id,
                    )

                    context = OpenContext(
                        node=node,
                        granted_access=int(granted_access),
                        delete_on_close=delete_on_close,
                        write_state=state,
                    )
            except VaultError as exc:
                if "already exists" in str(exc).lower() or "path already exists" in str(exc).lower():
                    raise NTStatusObjectNameCollision() from exc
                raise NTStatusAccessDenied() from exc

            self._nodes[path] = node
            self._folded_paths[key] = path
            self._refresh_parent_links()
            self._register_handle(context)
            return context

    def write(self, file_context, buffer, offset, write_to_end_of_file, constrained_io):
        self._require_write(file_context)
        if offset < 0:
            raise NTStatusAccessDenied()
        with self._lock:
            self._require_attached(file_context)
            target = self._ensure_buffer(file_context)
            data = bytes(buffer)
            if not data:
                return 0
            if write_to_end_of_file:
                offset = len(target)
            if constrained_io:
                if offset >= len(target):
                    return 0
                data = data[:len(target) - offset]
            end = offset + len(data)
            if end > self.MAX_EDIT_SIZE:
                raise NTStatusAccessDenied()
            if offset > len(target):
                target.extend(b"\x00" * (offset - len(target)))
            if end > len(target):
                target.extend(b"\x00" * (end - len(target)))
            target[offset:end] = data
            if data:
                file_context.dirty = True
            if data:
                now = filetime_now()
                file_context.node.last_write_time = now
                file_context.node.change_time = now
            return len(data)

    def set_file_size(self, file_context, new_size, set_allocation_size):
        self._require_write(file_context)
        with self._lock:
            self._require_attached(file_context)
            if set_allocation_size:
                return None
            if new_size < 0 or new_size > self.MAX_EDIT_SIZE:
                raise NTStatusAccessDenied()
            target = self._ensure_buffer(file_context)
            if new_size < len(target):
                del target[new_size:]
            elif new_size > len(target):
                target.extend(b"\x00" * (new_size - len(target)))
            file_context.dirty = True
            now = filetime_now()
            file_context.node.last_write_time = now
            file_context.node.change_time = now
        return None

    def overwrite(self, file_context, file_attributes, replace_file_attributes, allocation_size):
        self._require_write(file_context)
        with self._lock:
            self._require_attached(file_context)
            if file_context.node.is_directory:
                raise NTStatusAccessDenied()
            file_context.buffer = bytearray()
            file_context.dirty = True
            now = filetime_now()
            file_context.node.last_write_time = now
            file_context.node.change_time = now
        return None

    def flush(self, file_context):
        if file_context.closed:
            return None
        with self._lock:
            node = file_context.node
            if node.is_directory or not file_context.dirty:
                return None

            # A detached handle may still read its old encrypted object, but
            # it must never flush through a pathname now owned by a replacement.
            if not self._is_attached(node):
                file_context.dirty = False
                return None

            target = file_context.buffer
            if target is None:
                return None
            state = file_context.write_state
            old_id = state.object_id if state else node.object_id
            relative_name = node.path.relative_to(self._root).as_posix()
            try:
                object_id = self.vault.replace_file_bytes(
                    relative_name,
                    bytes(target),
                    self._data_key,
                )
                self._retarget_shared_state_after_replace(
                    file_context,
                    old_id,
                    object_id,
                    len(target),
                )
                self._store_node_info(node)
                if state is not None:
                    for handle in state.contexts:
                        handle.dirty = False
                        handle.is_new = False
                else:
                    file_context.dirty = False
                    file_context.is_new = False
            except Exception as exc:
                raise NTStatusAccessDenied() from exc
        return None

    def cleanup(self, file_context, file_name, flags):
        # Cleanup is not Close: Windows may still issue operations on this
        # context afterwards.  Only close() releases the object reference.
        with self._lock:
            if file_context.closed:
                return None

            node = file_context.node
            file_context.cleanup_received = True
            attached = self._is_attached(node)
            delete_flag = bool(flags & _FSP_CLEANUP_DELETE)

            # If another handle already replaced or deleted this logical node,
            # its old pathname may now name a different file.  Never perform a
            # pathname-based delete through this stale handle.
            if not attached:
                if delete_flag or file_context.delete_on_close:
                    file_context.delete_requested = True
                    file_context.delete_processed = True
                return None

            # Preserve Stage 3C's read-after-delete behavior: flush attached
            # modifications before retiring the old generation.  A detached
            # handle never reaches this flush and therefore cannot write through
            # a replacement at the old pathname.
            self.flush(file_context)

            if delete_flag:
                # SetDelete(false) is a real cancellation request.  Cleanup
                # Delete is only a new request when no cancellation is pending.
                if node.delete_cancelled and not node.delete_requested:
                    file_context.delete_processed = True
                    return None
                self._validate_delete(node)
                node.delete_requested = True
                node.delete_cancelled = False
                file_context.delete_requested = True

            # POSIX CleanupDelete removes the visible name immediately.  If
            # WinFsp instead coalesces the notification, a node-level request
            # (SetDelete or FILE_DELETE_ON_CLOSE) finishes at the last local
            # cleanup.  Both paths retain objects until the final Close.
            if node.delete_requested and (
                delete_flag or self._all_contexts_cleaned_up(node)
            ):
                self._delete_node(node)
                file_context.delete_processed = True
        return None

    def rename(self, file_context, file_name, new_file_name, replace_if_exists):
        self.flush(file_context)
        with self._lock:
            source = file_context.node
            # A handle to an already replaced/deleted node must not rename the
            # new occupant of its old pathname.
            if not self._is_attached(source):
                raise NTStatusObjectNameNotFound()

            old_path = source.path
            new_path = _canonical_windows_path(new_file_name)
            if old_path == self._root or new_path == self._root:
                raise NTStatusAccessDenied()

            parent_key = str(new_path.parent).casefold()
            parent_actual = self._folded_paths.get(parent_key)
            if parent_actual is None:
                raise NTStatusObjectNameNotFound()
            if not self._nodes[parent_actual].is_directory:
                raise NTStatusNotADirectory()

            old_key = str(old_path).casefold()
            new_key = str(new_path).casefold()
            source_prefix = old_key + "\\"
            moving = [
                (path, node) for path, node in self._nodes.items()
                if (
                    node.identity == source.identity
                    and str(path).casefold() == old_key
                ) or (
                    source.is_directory
                    and str(path).casefold().startswith(source_prefix)
                )
            ]
            if not moving:
                raise NTStatusObjectNameNotFound()
            moving_identities = {node.identity for _, node in moving}
            same_identity = old_key == new_key
            if not same_identity and any(
                str(path).casefold() == new_key
                or str(path).casefold().startswith(new_key + "\\")
                for path, _ in moving
            ):
                raise NTStatusAccessDenied()

            destination_prefix = new_key + "\\"
            replaced_nodes = [
                (path, node) for path, node in self._nodes.items()
                if (
                    str(path).casefold() == new_key
                    or str(path).casefold().startswith(destination_prefix)
                )
                and node.identity not in moving_identities
            ]
            if replaced_nodes and not replace_if_exists:
                raise NTStatusObjectNameCollision()

            old_relative = old_path.relative_to(self._root).as_posix()
            new_relative = new_path.relative_to(self._root).as_posix()
            try:
                displaced_ids = self.vault.rename_path(
                    old_relative,
                    new_relative,
                    self._data_key,
                    replace_existing=bool(replace_if_exists),
                    allow_implicit_directory=source.is_directory,
                )
            except VaultError as exc:
                message = str(exc).lower()
                if "already exists" in message or "collid" in message:
                    raise NTStatusObjectNameCollision() from exc
                if "parent directory does not exist" in message:
                    raise NTStatusObjectNameNotFound() from exc
                if "not empty" in message:
                    raise NTStatusDirectoryNotEmpty() from exc
                raise NTStatusAccessDenied() from exc

            # Detach only the displaced destination nodes.  Their handles keep
            # the old node and encrypted generation; source handles share the
            # moving nodes and therefore follow the rename automatically.
            for path, node in replaced_nodes:
                self._detach_node(node)
                self._nodes.pop(path, None)
                self._folded_paths.pop(str(path).casefold(), None)
            for object_id in displaced_ids or []:
                state = next(
                    (
                        candidate for candidate in self._file_write_states.values()
                        if candidate.object_id == object_id
                        or object_id in candidate.retired_object_ids
                    ),
                    None,
                )
                self._retire_object(object_id, state)

            for path, _ in moving:
                self._nodes.pop(path, None)
                self._folded_paths.pop(str(path).casefold(), None)

            for path, node in moving:
                remapped = _remap_windows_path(path, old_path, new_path)
                # VaultNode instances are shared with all open handles.
                node.path = remapped
                self._nodes[remapped] = node
                self._folded_paths[str(remapped).casefold()] = remapped
            self._refresh_parent_links()
        return None

    def set_basic_info(
        self,
        file_context,
        file_attributes,
        creation_time,
        last_access_time,
        last_write_time,
        change_time,
        file_info,
    ):
        with self._lock:
            self._require_attached(file_context)
            node = file_context.node

            if file_attributes not in (
                0,
                int(FILE_ATTRIBUTE.INVALID_FILE_ATTRIBUTES),
            ):
                attributes = int(file_attributes)

                # The directory flag cannot be changed by SetBasicInfo.
                if node.is_directory:
                    attributes |= int(FILE_ATTRIBUTE.FILE_ATTRIBUTE_DIRECTORY)
                else:
                    attributes &= ~int(FILE_ATTRIBUTE.FILE_ATTRIBUTE_DIRECTORY)

                # NORMAL must not be combined with other attributes.
                if attributes != int(FILE_ATTRIBUTE.FILE_ATTRIBUTE_NORMAL):
                    attributes &= ~int(FILE_ATTRIBUTE.FILE_ATTRIBUTE_NORMAL)

                node.attributes = attributes

            if creation_time:
                node.creation_time = int(creation_time)

            if last_access_time:
                node.last_access_time = int(last_access_time)

            if last_write_time:
                node.last_write_time = int(last_write_time)

            if change_time:
                node.change_time = int(change_time)

            try:
                self._store_node_info(node)
            except Exception as exc:
                raise NTStatusAccessDenied() from exc

            return self.get_file_info(file_context)

    def set_security(self, *args, **kwargs):
        raise NTStatusMediaWriteProtected()

    def set_delete(self, file_context, file_name, delete_file):
        """Set or clear the delete request for this logical node.

        Overriding SetDelete is important: winfspy then uses SetDelete instead
        of falling back to CanDelete, allowing a request to be cancelled before
        Cleanup.  A detached context is deliberately a no-op for the live
        namespace; its old pathname may belong to a replacement.
        """
        with self._lock:
            if file_context.closed:
                raise NTStatusAccessDenied()
            node = file_context.node
            delete_file = bool(delete_file)

            if not self._is_attached(node):
                file_context.delete_requested = delete_file
                if delete_file:
                    file_context.delete_processed = True
                return None

            if delete_file:
                self._validate_delete(node)

            node.delete_requested = delete_file
            node.delete_cancelled = not delete_file
            file_context.delete_requested = delete_file
            return None

    def can_delete(self, file_context, file_name):
        with self._lock:
            self._require_attached(file_context)
            self._validate_delete(file_context.node)
            return None


def _trace_run_id(path):
    """Return the Stage 3C run marker embedded in a vault path, if present."""
    import re

    match = re.search(
        r"__stage3c_([0-9a-f]{32})", str(path), flags=re.IGNORECASE
    )
    return match.group(1).lower() if match else "-"


def _trace_winfsp_interop(operations):
    """Log the CFFI descriptor used by WinFsp's user-context-2 mode.

    ``OpenContext`` is the Python object passed to the high-level callbacks;
    WinFsp instead carries the CFFI handle in ``UserContext2``.  Logging both
    makes a trace unambiguous when handles are opened and closed asynchronously.
    This is diagnostics only: callback results and exceptions are unchanged.
    """
    import sys

    try:
        from winfspy.plumbing import ffi
    except (ImportError, AttributeError):
        # The Linux callback shim intentionally does not provide CFFI bindings.
        return

    def context_details(context):
        try:
            if context == ffi.NULL:
                return "file_context=0x0"
            token = int(ffi.cast("size_t", context))
            cooked = ffi.from_handle(context)
            open_id = getattr(cooked, "_arx_trace_open_id", "unknown")
            return (
                f"file_context=0x{token:016X} open_id={open_id}"
            )
        except Exception as exc:
            return f"file_context={context!r} context_error={type(exc).__name__}"

    def opened_objects():
        try:
            return len(getattr(operations, "_opened_objs", {}))
        except Exception:
            return "unknown"

    for name in ("ll_create", "ll_open", "ll_cleanup", "ll_close"):
        callback = getattr(operations, name, None)
        if callback is None:
            continue

        def traced(*args, _name=name, _callback=callback):
            details = (
                context_details(args[0])
                if _name in {"ll_cleanup", "ll_close"} and args
                else "file_context=missing"
            )
            if _name == "ll_close":
                print(
                    f"ARX:interop {_name} enter {details} "
                    f"opened_objs={opened_objects()}",
                    file=sys.stderr,
                    flush=True,
                )
            else:
                print(
                    f"ARX:interop {_name} enter {details} argc={len(args)}",
                    file=sys.stderr,
                    flush=True,
                )
            try:
                result = _callback(*args)
            except Exception as exc:
                print(
                    f"ARX:interop {_name} raise {type(exc).__name__}: {exc}",
                    file=sys.stderr,
                    flush=True,
                )
                raise

            if _name == "ll_close":
                print(
                    f"ARX:interop {_name} return {details} "
                    f"opened_objs={opened_objects()}",
                    file=sys.stderr,
                    flush=True,
                )
            elif result == 0 and len(args) >= 2:
                # Both low-level open/create callbacks receive p_file_context
                # immediately before file_info.
                details = context_details(args[-2][0])
                print(
                    f"ARX:interop {_name} return result=0 {details} "
                    f"opened_objs={opened_objects()}",
                    file=sys.stderr,
                    flush=True,
                )
            return result

        setattr(operations, name, traced)


def _trace_winfsp_callbacks(operations):
    """Log callback inputs and failures when a debug mount is requested."""
    import reprlib
    import sys

    operations._trace_debug = True

    names = (
        "create",
        "open",
        "get_security_by_name",
        "rename",
        "write",
        "read",
        "flush",
        "can_delete",
        "set_delete",
        "cleanup",
        "close",
    )
    formatter = reprlib.Repr()
    formatter.maxlevel = 2
    formatter.maxstring = 160
    formatter.maxlist = 8
    formatter.maxdict = 8
    detailed_names = {
        "rename", "write", "read", "flush", "set_delete", "cleanup", "close"
    }

    def callback_state(args):
        if not args:
            return ""
        context = args[0]
        node = getattr(context, "node", None)
        if node is None:
            return ""
        try:
            with operations._lock:
                state = getattr(context, "write_state", None)
                retired = sorted(state.retired_object_ids) if state is not None else []
                pending = sorted(operations._pending_object_deletions)
                open_state = (
                    operations._open_handles.get(state.object_id, 0)
                    if state is not None
                    else 0
                )
                open_registered = operations._open_handles.get(
                    context.registered_object_id, 0
                )
                opened_objs = len(getattr(operations, "_opened_objs", {}))
                state_id = id(state) if state is not None else 0
                open_id = getattr(context, "_arx_trace_open_id", "unknown")
                run_id = _trace_run_id(node.path)
                return (
                    f" open_id={open_id} run_id={run_id}"
                    f" path={node.path} node_object={node.object_id}"
                    f" identity={node.identity}"
                    f" attached={operations._is_attached(node)}"
                    f" delete_requested={node.delete_requested}"
                    f" delete_cancelled={node.delete_cancelled}"
                    f" delete_on_close={context.delete_on_close}"
                    f" cleanup_received={context.cleanup_received}"
                    f" registered_id={context.registered_object_id}"
                    f" closed={context.closed}"
                    f" state_id=0x{state_id:x}"
                    f" state_object={state.object_id if state is not None else None}"
                    f" contexts={len(state.contexts) if state is not None else 0}"
                    f" retired={retired}"
                    f" open_node={operations._open_handles.get(node.object_id, 0)}"
                    f" open_state={open_state}"
                    f" open_registered={open_registered}"
                    f" opened_objs={opened_objs}"
                    f" pending={pending}"
                )
        except Exception as exc:  # Diagnostics must never mask a callback.
            return f" state_error={type(exc).__name__}: {exc}"

    _trace_winfsp_interop(operations)

    for name in names:
        callback = getattr(operations, name, None)
        if callback is None:
            continue

        def traced(*args, _name=name, _callback=callback):
            state_text = (
                callback_state(args) if _name in detailed_names else ""
            )
            print(
                f"ARX:{_name} enter args={formatter.repr(args)}{state_text}",
                file=sys.stderr,
                flush=True,
            )
            try:
                result = _callback(*args)
            except Exception as exc:
                state_text = (
                    callback_state(args) if _name in detailed_names else ""
                )
                status = getattr(exc, "value", None)
                status_text = (
                    f" NTSTATUS=0x{status & 0xFFFFFFFF:08X}"
                    if isinstance(status, int)
                    else ""
                )
                print(
                    f"ARX:{_name} raise {type(exc).__name__}{status_text}: {exc}{state_text}",
                    file=sys.stderr,
                    flush=True,
                )
                raise
            state_text = (
                callback_state(args) if _name in detailed_names else ""
            )
            result_text = ""
            if _name in {"create", "open"} and result is not None:
                result_text = (
                    f" open_id={getattr(result, '_arx_trace_open_id', 'unknown')}"
                    f" run_id={_trace_run_id(result.node.path)}"
                )
            print(
                f"ARX:{_name} return{state_text}{result_text}",
                file=sys.stderr,
                flush=True,
            )
            return result

        setattr(operations, name, traced)


def mount_vault(vault, data_key: bytes, mountpoint: str, debug: bool = False):
    """Create and start a writable WinFsp mount. Returns the FileSystem."""
    from winfspy import FileSystem
    from winfspy.plumbing.win32_filetime import filetime_now

    if debug:
        import sys

        from winfspy import enable_debug_log

        enable_debug_log()
        source = Path(__file__).resolve()
        digest = hashlib.sha256(source.read_bytes()).hexdigest()
        print(
            f"ARX:mount source={source} sha256={digest}",
            file=sys.stderr,
            flush=True,
        )

    # Stage 5 prevents independent writable mount processes from using
    # separate in-memory namespaces and write buffers for the same vault.
    lease = acquire_writable_mount(vault)
    fs = None
    try:
        operations = ARXOperations(vault, data_key)
        if debug:
            _trace_winfsp_callbacks(operations)

        class PosixFileSystem(FileSystem):
            def _apply_volume_params(self):
                super()._apply_volume_params()
                # This must happen before FileSystem._create_file_system calls
                # FspFileSystemCreate.  Otherwise the kernel rejects renames
                # with open descendants before our rename callback is invoked.
                _check_posix_winfsp_support()
                _enable_posix_unlink_rename(self._volume_params)

            def stop(self):
                # Keep the lease after a failed native stop.  The old mount
                # may still be active, and another writer must not start until
                # a successful stop has completed.
                result = super().stop()
                lease.release()
                return result

        fs = PosixFileSystem(
            str(mountpoint),
            operations,
            sector_size=512,
            sectors_per_allocation_unit=1,
            volume_creation_time=filetime_now(),
            volume_serial_number=0,
            file_info_timeout=1000,
            case_sensitive_search=0,
            case_preserved_names=1,
            unicode_on_disk=1,
            persistent_acls=1,
            read_only_volume=False,
            post_cleanup_when_modified_only=1,
            um_file_context_is_user_context2=1,
            file_system_name="ARX",
            debug=debug,
        )
        fs.start()
    except Exception:
        # FileSystem.start() marks the filesystem as started before asking
        # WinFsp to mount it.  If mounting or dispatcher startup fails, stop()
        # releases the native handle instead of leaking it in the GUI worker.
        if fs is not None:
            try:
                fs.stop()
            except Exception:
                # A failed native stop deliberately retains the lease.
                pass
        else:
            try:
                lease.release()
            except Exception:
                pass
        raise
    return fs
