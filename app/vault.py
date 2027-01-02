import errno
import json
import os
import shutil
import threading
import time
import uuid

from functools import wraps
from pathlib import Path

from .crypto import (
    generate_data_key,
    wrap_data_key,
    unwrap_data_key,
    encrypt_file,
    decrypt_file,
    VaultCryptoError,
    encrypt_metadata,
    decrypt_metadata,
)

from .state import (
    initialise_secret,
    read_attempts,
    write_attempts,
    clear_attempts,
    MAX_FAILURES,
    StateError,
)

from .paths import (
    UnsafePathError,
    validate_vault_name,
    vault_name_collision_key,
    validate_object_id,
    validate_extraction_destination,
)


# Metadata updates are read-modify-write transactions.  Each vault has a
# reentrant process mutex and an OS-backed lock file so separate Python
# processes cannot interleave authenticated metadata transactions.  The lock
# file is persistent and lives beside the vault; metadata replacement must
# never replace the inode on which other processes are waiting.
_VAULT_LOCKS = {}
_VAULT_LOCKS_GUARD = threading.RLock()


def vault_path_key(vault) -> str:
    """Return a stable, case-normalized key for a vault path."""
    try:
        path = str(vault.path.resolve())
    except (AttributeError, OSError):
        path = str(vault.path)
    return os.path.normcase(path)


def _vault_lock_path(vault) -> Path:
    """Return a stable sibling lock path for a vault."""
    try:
        path = Path(vault.path).resolve()
    except (AttributeError, OSError):
        path = Path(vault.path).absolute()
    return path.parent / f".{path.name or 'vault'}.arx.lock"


def _lock_descriptor(fd: int) -> None:
    """Acquire an exclusive lock, waiting without a stale-lock timeout."""
    if os.name == "nt":
        import msvcrt

        # LK_NBLCK lets us wait indefinitely instead of inheriting the CRT's
        # short retry timeout.  The operating system releases the lock if a
        # process exits, so a crashed writer cannot leave a stale lock behind.
        conflict_errors = {errno.EACCES, errno.EAGAIN}
        if hasattr(errno, "EDEADLK"):
            conflict_errors.add(errno.EDEADLK)
        if hasattr(errno, "EWOULDBLOCK"):
            conflict_errors.add(errno.EWOULDBLOCK)
        while True:
            os.lseek(fd, 0, os.SEEK_SET)
            try:
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                return
            except OSError as exc:
                if exc.errno not in conflict_errors:
                    raise
                time.sleep(0.05)
    else:
        import fcntl

        fcntl.flock(fd, fcntl.LOCK_EX)


def _unlock_descriptor(fd: int) -> None:
    if os.name == "nt":
        import msvcrt

        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
    else:
        import fcntl

        fcntl.flock(fd, fcntl.LOCK_UN)


class _VaultLock:
    """Reentrant process mutex plus an interprocess file lock."""

    def __init__(self, path: Path):
        self.path = path
        self._process_lock = threading.RLock()
        self._local = threading.local()
        self._fd = None
        if hasattr(os, "register_at_fork"):
            os.register_at_fork(after_in_child=self._after_fork)

    @property
    def process_lock(self):
        """Return the mutex used for process-local mount state."""
        return self._process_lock

    def _after_fork(self) -> None:
        # A child must not inherit a locked Python mutex or an inherited lock
        # descriptor.  The parent's descriptor remains open, so its lock is
        # not released by this child-side cleanup.
        self._process_lock = threading.RLock()
        self._local = threading.local()
        fd, self._fd = self._fd, None
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass

    def _acquire_os(self) -> None:
        flags = (
            os.O_RDWR
            | os.O_CREAT
            | getattr(os, "O_BINARY", 0)
            | getattr(os, "O_CLOEXEC", 0)
        )
        fd = os.open(self.path, flags, 0o600)
        try:
            if os.name == "nt" and os.fstat(fd).st_size == 0:
                # msvcrt locks a byte range, so give the persistent lock file
                # one byte before the first Windows lock attempt.
                os.lseek(fd, 0, os.SEEK_SET)
                os.write(fd, b"\0")
                os.fsync(fd)
            _lock_descriptor(fd)
        except Exception:
            os.close(fd)
            raise
        self._fd = fd

    def _release_os(self) -> None:
        fd, self._fd = self._fd, None
        if fd is None:
            return
        try:
            _unlock_descriptor(fd)
        finally:
            os.close(fd)

    def __enter__(self):
        self._process_lock.acquire()
        depth = getattr(self._local, "depth", 0)
        if depth:
            self._local.depth = depth + 1
            return self
        try:
            self._acquire_os()
        except Exception:
            self._process_lock.release()
            raise
        self._local.depth = 1
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        depth = getattr(self._local, "depth", 0)
        if depth <= 0:
            raise RuntimeError("Vault lock released without acquisition")
        if depth > 1:
            self._local.depth = depth - 1
            self._process_lock.release()
            return False
        try:
            self._release_os()
        finally:
            self._local.depth = 0
            self._process_lock.release()
        return False

    # Keep the familiar lock API for callers that use acquire/release rather
    # than a with statement.  Nesting follows the same thread-local depth.
    def acquire(self):
        self.__enter__()

    def release(self):
        self.__exit__(None, None, None)


def vault_lock(vault):
    """Return the reentrant process and interprocess lock for a vault."""
    key = vault_path_key(vault)
    with _VAULT_LOCKS_GUARD:
        lock = _VAULT_LOCKS.get(key)
        if lock is None:
            lock = _VaultLock(_vault_lock_path(vault))
            _VAULT_LOCKS[key] = lock
        return lock


def process_vault_lock(vault):
    """Return only the process-local mutex for in-memory mount state."""
    return vault_lock(vault).process_lock


def _with_vault_lock(method):
    @wraps(method)
    def wrapped(self, *args, **kwargs):
        with vault_lock(self):
            return method(self, *args, **kwargs)

    return wrapped


def _synchronize_vault_methods(cls):
    """Serialize complete metadata transactions across threads and processes."""
    for name in (
        "create_file",
        "create_directory",
        "replace_file_bytes",
        "read_file_bytes",
        "rename_path",
        "delete_path",
        "collect_orphan_objects",
        "add_file",
        "extract_file",
        "update_file_info",
        "destroy",
        "_load_metadata",
        "_save_metadata",
    ):
        setattr(cls, name, _with_vault_lock(getattr(cls, name)))
    return cls


class VaultError(Exception):
    pass


@_synchronize_vault_methods
class Vault:
    def __init__(self, path: Path):
        self.path = path
        self.key_path = path / "vault.key"
        self.objects_path = path / "objects"
        # self.metadata_path = path / "metadata.json"
        self.metadata_path = path / "metadata.enc"
        self.vault_id_path = path / "vault.id"

    @property
    def vault_id(self) -> str:
        return self.vault_id_path.read_text("utf-8").strip()

    @classmethod
    def create(cls, path: Path, password: str):
        path = path.resolve()

        if path.exists() and any(path.iterdir()):
            raise VaultError("Destination directory is not empty")

        path.mkdir(parents=True, exist_ok=True)

        vault = cls(path)
        vault.objects_path.mkdir(exist_ok=True)

        vault_id = uuid.uuid4().hex
        data_key = generate_data_key()

        wrapped_key = wrap_data_key(password, data_key)

        vault.key_path.write_bytes(wrapped_key)
        vault.vault_id_path.write_text(vault_id, encoding="utf-8")

        # vault.metadata_path.write_text(
        #     json.dumps({
        #         "format": 1,
        #         "objects": {},
        #     }),
        #     encoding="utf-8",
        # )
        
        vault.metadata_path.write_bytes(encrypt_metadata(
            {
                "format": 1,
                "objects": {},
                "directories": [],
            },
            data_key,
            vault_id
        ))

        secret = initialise_secret()
        write_attempts(vault_id, 0, secret)

        return vault

    def authenticate(self, password: str) -> bytes:
        secret = initialise_secret()

        try:
            attempts = read_attempts(self.vault_id, secret)
        except StateError as exc:
            raise VaultError(str(exc)) from exc

        if attempts >= MAX_FAILURES:
            self.destroy()
            raise VaultError("Vault destroyed after repeated failed attempts")

        try:
            wrapped_key = self.key_path.read_bytes()
            data_key = unwrap_data_key(password, wrapped_key)

        except (OSError, VaultCryptoError):
            attempts += 1

            if attempts >= MAX_FAILURES:
                self.destroy()
                raise VaultError(
                    "Maximum failed attempts reached. Vault destruction triggered."
                )

            write_attempts(self.vault_id, attempts, secret)

            remaining = MAX_FAILURES - attempts

            raise VaultError(
                f"Authentication failed. {remaining} attempt(s) remaining."
            )

        write_attempts(self.vault_id, 0, secret)

        return data_key

    def _load_metadata(self, data_key: bytes) -> dict:
        try:
            metadata = decrypt_metadata(
                self.metadata_path.read_bytes(), data_key, self.vault_id
            )
        except (OSError, VaultCryptoError) as exc:
            raise VaultError(f"Unable to read vault metadata: {exc}") from exc

        if not isinstance(metadata, dict):
            raise VaultError("Invalid vault metadata")
        if not isinstance(metadata.get("objects"), dict):
            raise VaultError("Invalid vault objects index")
        if not isinstance(metadata.get("directories", []), list):
            raise VaultError("Invalid vault directories index")
        metadata.setdefault("directories", [])

        metadata.setdefault("file_info", {})
        if not isinstance(metadata["file_info"], dict):
            raise VaultError("Invalid vault file information index")
        return metadata

    def _save_metadata(self, metadata: dict, data_key: bytes) -> None:
        encrypted = encrypt_metadata(metadata, data_key, self.vault_id)
        temporary = self.path / f".metadata-{uuid.uuid4().hex}.tmp"
        try:
            with temporary.open("xb") as file:
                file.write(encrypted)
                file.flush()
                os.fsync(file.fileno())
            os.replace(temporary, self.metadata_path)
        finally:
            temporary.unlink(missing_ok=True)

    @staticmethod
    def _all_names(metadata: dict) -> list[str]:
        return list(metadata["objects"]) + list(metadata.get("directories", []))

    def _assert_name_available(self, metadata: dict, name: str) -> None:
        wanted = vault_name_collision_key(name)
        for existing in self._all_names(metadata):
            if vault_name_collision_key(existing) == wanted:
                raise VaultError(f"Path already exists in vault: {existing}")

    def _assert_parent_directory(self, metadata: dict, name: str) -> None:
        parent = name.rpartition("/")[0]
        if not parent:
            return

        directories = {
            vault_name_collision_key(item)
            for item in metadata.get("directories", [])
        }
        object_names = {
            vault_name_collision_key(item)
            for item in metadata["objects"]
        }
        # A parent directory may be implicit because it contains a file or
        # explicit because it was created empty.
        implicit_dirs = set()
        for existing in self._all_names(metadata):
            parts = existing.split("/")
            for index in range(1, len(parts)):
                implicit_dirs.add(vault_name_collision_key("/".join(parts[:index])))

        parent_key = vault_name_collision_key(parent)
        if parent_key in object_names:
            raise VaultError(f"Parent path is a file: {parent}")
        if parent_key not in directories and parent_key not in implicit_dirs:
            raise VaultError(f"Parent directory does not exist: {parent}")

    def create_file(self, relative_name: str, data_key: bytes) -> str:
        from .crypto import encrypt_bytes

        try:
            name = validate_vault_name(relative_name)
            metadata = self._load_metadata(data_key)
            self._assert_name_available(metadata, name)
            self._assert_parent_directory(metadata, name)
            prefix = vault_name_collision_key(name) + "/"
            if any(
                vault_name_collision_key(existing).startswith(prefix)
                for existing in self._all_names(metadata)
            ):
                raise VaultError(f"A directory already exists at this path: {name}")

            object_id = uuid.uuid4().hex
            destination = self.objects_path / object_id
            encrypt_bytes(b"", destination, data_key)
            try:
                metadata["objects"][name] = object_id
                self._save_metadata(metadata, data_key)
            except Exception:
                destination.unlink(missing_ok=True)
                raise
            return object_id
        except UnsafePathError as exc:
            raise VaultError(f"Unsafe vault path: {exc}") from exc

    def create_directory(self, relative_name: str, data_key: bytes) -> None:
        try:
            name = validate_vault_name(relative_name)
            metadata = self._load_metadata(data_key)
            self._assert_name_available(metadata, name)
            self._assert_parent_directory(metadata, name)
            metadata.setdefault("directories", []).append(name)
            self._save_metadata(metadata, data_key)
        except UnsafePathError as exc:
            raise VaultError(f"Unsafe vault path: {exc}") from exc

    def replace_file_bytes(
        self, relative_name: str, plaintext: bytes, data_key: bytes
    ) -> str:
        from .crypto import encrypt_bytes

        try:
            name = validate_vault_name(relative_name)
            metadata = self._load_metadata(data_key)
            old_value = metadata["objects"].get(name)
            if old_value is None:
                # Resolve a case-insensitive match, but retain the stored key.
                wanted = vault_name_collision_key(name)
                matches = [
                    stored for stored in metadata["objects"]
                    if vault_name_collision_key(stored) == wanted
                ]
                if not matches:
                    raise VaultError(f"File does not exist in vault: {name}")
                name = matches[0]
                old_value = metadata["objects"][name]

            old_id = old_value if isinstance(old_value, str) else old_value["id"]
            old_id = validate_object_id(old_id)
            new_id = uuid.uuid4().hex
            destination = self.objects_path / new_id
            encrypt_bytes(plaintext, destination, data_key)
            try:
                if isinstance(old_value, dict):
                    metadata["objects"][name] = {**old_value, "id": new_id}
                else:
                    metadata["objects"][name] = new_id
                self._save_metadata(metadata, data_key)
            except Exception:
                destination.unlink(missing_ok=True)
                raise

            # Metadata now points to the fully written replacement.
            # (self.objects_path / old_id).unlink(missing_ok=True)
            return new_id
        except UnsafePathError as exc:
            raise VaultError(f"Unsafe vault path: {exc}") from exc

    def read_file_bytes(self, relative_name: str, data_key: bytes) -> bytes:
        from .crypto import decrypt_bytes

        try:
            name = validate_vault_name(relative_name)
            metadata = self._load_metadata(data_key)
            object_value = metadata["objects"].get(name)
            if object_value is None:
                wanted = vault_name_collision_key(name)
                matches = [
                    stored for stored in metadata["objects"]
                    if vault_name_collision_key(stored) == wanted
                ]
                if not matches:
                    raise VaultError(f"File does not exist in vault: {name}")
                object_value = metadata["objects"][matches[0]]
            object_id = object_value if isinstance(object_value, str) else object_value["id"]
            object_id = validate_object_id(object_id)
            encrypted_path = self.objects_path / object_id
            if not encrypted_path.is_file():
                raise VaultError("Encrypted object is missing")
            return decrypt_bytes(encrypted_path, data_key)
        except UnsafePathError as exc:
            raise VaultError(f"Unsafe vault path: {exc}") from exc



    def rename_path(
        self, old_relative_name: str, new_relative_name: str, data_key: bytes,
        replace_existing: bool = False,
        allow_implicit_directory: bool = False,
    ) -> list[str]:
        """Atomically rename a file or directory subtree in encrypted metadata.

        The returned object IDs were displaced by replacement.  They are not
        unlinked here: an open WinFsp handle may still be reading them.
        """
        try:
            old_name = validate_vault_name(old_relative_name)
            new_name = validate_vault_name(new_relative_name)
            old_key = vault_name_collision_key(old_name)
            new_key = vault_name_collision_key(new_name)

            metadata = self._load_metadata(data_key)
            objects = metadata["objects"]
            directories = metadata.setdefault("directories", [])
            file_info = metadata.setdefault("file_info", {})
            all_names = self._all_names(metadata)

            def in_subtree(name: str, root_key: str) -> bool:
                key = vault_name_collision_key(name)
                return key == root_key or key.startswith(root_key + "/")

            def remap(name: str) -> str:
                # Remap by components, not by len(old_name).  Stored names may
                # differ in case (or Unicode normalization) from the requested
                # source name, while their suffix must remain byte-for-byte
                # unchanged.
                name_parts = name.split("/")
                old_parts = old_name.split("/")
                if len(name_parts) < len(old_parts):
                    raise VaultError(f"Invalid rename source: {name}")
                for index, part in enumerate(old_parts):
                    if vault_name_collision_key(part) != vault_name_collision_key(
                        name_parts[index]
                    ):
                        raise VaultError(f"Invalid rename source: {name}")
                return validate_vault_name(
                    "/".join([new_name, *name_parts[len(old_parts):]])
                )

            old_matches = [n for n in all_names if in_subtree(n, old_key) and
                           vault_name_collision_key(n) == old_key]
            descendants = [n for n in all_names if in_subtree(n, old_key) and
                           vault_name_collision_key(n) != old_key]
            if old_matches:
                stored_root = old_matches[0]
                is_directory = stored_root in directories or bool(descendants)
            elif descendants:
                is_directory = True
            elif allow_implicit_directory:
                # Preserve the older support for an empty implicit directory.
                is_directory = True
            else:
                raise VaultError(f"Path does not exist in vault: {old_name}")

            if is_directory and new_key.startswith(old_key + "/"):
                raise VaultError("A directory cannot be moved into itself")
            if old_key != new_key and (
                old_key.startswith(new_key + "/")
                or new_key.startswith(old_key + "/")
            ):
                raise VaultError("Source and destination paths cannot overlap")

            self._assert_parent_directory(metadata, new_name)

            moving = [n for n in all_names if in_subtree(n, old_key)]
            moving_keys = {vault_name_collision_key(n) for n in moving}
            replacements = [
                n for n in all_names
                if in_subtree(n, new_key)
                and vault_name_collision_key(n) not in moving_keys
            ]

            displaced_ids: list[str] = []
            if replacements:
                if not replace_existing:
                    raise VaultError(f"Destination already exists: {new_name}")
                dest_exact = next(
                    (n for n in replacements
                     if vault_name_collision_key(n) == new_key),
                    None,
                )
                dest_is_file = dest_exact is not None and dest_exact in objects
                dest_is_directory = (
                    dest_exact is not None and dest_exact in directories
                ) or any(
                    vault_name_collision_key(n).startswith(new_key + "/")
                    and vault_name_collision_key(n) not in moving_keys
                    for n in all_names
                )
                if not is_directory:
                    if not dest_is_file or len(replacements) != 1:
                        raise VaultError("A file can only replace an existing file")
                elif dest_is_file or not dest_is_directory:
                    raise VaultError(
                        "A directory can only replace an existing directory"
                    )

                for item in replacements:
                    value = objects.pop(item, None)
                    if value is not None:
                        object_id = (
                            value if isinstance(value, str) else value["id"]
                        )
                        displaced_ids.append(validate_object_id(object_id))
                    item_key = vault_name_collision_key(item)
                    directories[:] = [
                        d for d in directories
                        if vault_name_collision_key(d) != item_key
                    ]

                # Remove metadata for the whole displaced directory subtree,
                # including implicit parent records not present in `directories`.
                for info_name in list(file_info):
                    if (
                        in_subtree(info_name, new_key)
                        and vault_name_collision_key(info_name) not in moving_keys
                    ):
                        file_info.pop(info_name, None)

            # file_info can contain implicit parent directories which are not
            # themselves present in objects/directories.  Move those records
            # too, otherwise a remount loses their stable identity.
            moved_info = [
                (name, file_info.pop(name))
                for name in list(file_info)
                if in_subtree(name, old_key)
            ]
            moved_objects = [
                (name, objects.pop(name))
                for name in list(objects)
                if vault_name_collision_key(name) in moving_keys
            ]
            moved_directories = [
                name for name in list(directories)
                if vault_name_collision_key(name) in moving_keys
            ]
            directories[:] = [
                name for name in directories
                if vault_name_collision_key(name) not in moving_keys
            ]

            existing_keys = {
                vault_name_collision_key(name)
                for name in self._all_names(metadata)
            }
            target_keys: set[str] = set()

            def reserve_target(target: str) -> None:
                target_key = vault_name_collision_key(target)
                if target_key in existing_keys or target_key in target_keys:
                    raise VaultError(
                        f"Rename would collide with existing path: {target}"
                    )
                target_keys.add(target_key)

            for old_item, value in moved_objects:
                target = remap(old_item)
                reserve_target(target)
                objects[target] = value
            for old_item in moved_directories:
                target = remap(old_item)
                reserve_target(target)
                directories.append(target)

            info_keys = {
                vault_name_collision_key(name) for name in file_info
            }
            for old_item, value in moved_info:
                target = remap(old_item)
                target_key = vault_name_collision_key(target)
                if target_key in info_keys:
                    raise VaultError(
                        f"Rename would collide with existing path: {target}"
                    )
                file_info[target] = value
                info_keys.add(target_key)

            if allow_implicit_directory and not moving:
                if new_key in existing_keys or new_key in target_keys:
                    raise VaultError(f"Destination already exists: {new_name}")
                directories.append(new_name)

            self._save_metadata(metadata, data_key)
            return displaced_ids
        except UnsafePathError as exc:
            raise VaultError(f"Unsafe vault path: {exc}") from exc

    def delete_path(
        self, relative_name: str, data_key: bytes, *, allow_implicit_directory: bool = False
    ) -> str | None:
        """Remove a file or empty directory from metadata; retain object as orphan.

        The returned object ID is deliberately not unlinked here.  The WinFsp
        adapter retires it after the final handle closes; mount-time orphan
        collection remains a fallback for direct callers and earlier sessions.
        """
        try:
            name = validate_vault_name(relative_name)
            metadata = self._load_metadata(data_key)
            file_info = metadata.setdefault("file_info", {})
            wanted = vault_name_collision_key(name)
            stored = next((n for n in self._all_names(metadata) if vault_name_collision_key(n) == wanted), None)
            if stored is None and not allow_implicit_directory:
                raise VaultError(f"Path does not exist in vault: {name}")

            if any(vault_name_collision_key(n).startswith(wanted + "/") for n in self._all_names(metadata)):
                raise VaultError("Directory is not empty")

            object_value = metadata["objects"].pop(stored, None) if stored is not None else None
            if stored is not None:
                metadata["directories"] = [d for d in metadata["directories"] if d != stored]
                
            info_stored = next(
                (
                    key for key in file_info
                    if vault_name_collision_key(key) == wanted
                ),
                None,
            )
            if info_stored is not None:
                file_info.pop(info_stored, None)

            self._save_metadata(metadata, data_key)
            if object_value is None:
                return None
            object_id = object_value if isinstance(object_value, str) else object_value["id"]
            return validate_object_id(object_id)
        except UnsafePathError as exc:
            raise VaultError(f"Unsafe vault path: {exc}") from exc

    def collect_orphan_objects(self, data_key: bytes) -> int:
        """Delete encrypted object files not referenced by authenticated metadata."""
        metadata = self._load_metadata(data_key)
        referenced = set()
        for value in metadata["objects"].values():
            object_id = value if isinstance(value, str) else value["id"]
            referenced.add(validate_object_id(object_id))
        removed = 0
        for path in self.objects_path.iterdir():
            if path.is_file() and path.name not in referenced:
                try:
                    validate_object_id(path.name)
                except ValueError:
                    continue
                path.unlink(missing_ok=True)
                removed += 1
        return removed

    def add_file(self, source: Path, relative_name: str, data_key: bytes):
        source = Path(source).resolve()

        if not source.is_file():
            raise VaultError("Source must be a file")

        try:
            relative_name = validate_vault_name(relative_name)
            metadata = self._load_metadata(data_key)
            objects = metadata["objects"]

            # Reject duplicate names, including case-insensitive collisions.
            new_key = vault_name_collision_key(relative_name)

            for existing_name in objects:
                existing_key = vault_name_collision_key(existing_name)

                if existing_key == new_key:
                    raise VaultError(
                        f"File already exists in vault: {existing_name}"
                    )

            object_id = uuid.uuid4().hex
            destination = self.objects_path / object_id

            encrypt_file(source, destination, data_key)

            try:
                objects[relative_name] = object_id

                self._save_metadata(metadata, data_key)

            except Exception:
                destination.unlink(missing_ok=True)
                raise

        except UnsafePathError as exc:
            raise VaultError(f"Unsafe vault filename: {exc}") from exc


    def extract_file(
        self,
        relative_name: str,
        destination: Path,
        data_key: bytes,
    ):
        try:
            relative_name = validate_vault_name(relative_name)
            metadata = self._load_metadata(data_key)
            objects = metadata["objects"]
            object_value = objects.get(relative_name)

            if object_value is None:
                raise VaultError("File does not exist in vault")

            object_id = (
                object_value
                if isinstance(object_value, str)
                else object_value["id"]
            )
            object_id = validate_object_id(object_id)

            encrypted_file = self.objects_path / object_id

            if not encrypted_file.is_file():
                raise VaultError("Encrypted object is missing")

            safe_destination = validate_extraction_destination(
                Path(destination),
                self.path,
            )

            decrypt_file(
                encrypted_file,
                safe_destination,
                data_key,
            )

        except UnsafePathError as exc:
            raise VaultError(f"Unsafe path: {exc}") from exc

    def update_file_info(
        self,
        relative_name: str,
        info: dict,
        data_key: bytes,
    ) -> None:
        try:
            name = validate_vault_name(relative_name)
            metadata = self._load_metadata(data_key)

            wanted = vault_name_collision_key(name)
            
            stored = next(
                (
                    key for key in self._all_names(metadata)
                    if vault_name_collision_key(key) == wanted
                ),
                None,
            )

            if stored is None:
                has_descendants = any(
                    vault_name_collision_key(key).startswith(wanted + "/")
                    for key in self._all_names(metadata)
                )
                if not has_descendants:
                    raise VaultError(f"Path does not exist in vault: {name}")

                stored = name

            file_info = metadata.setdefault("file_info", {})
            current = file_info.get(stored, {})
            current.update(info)
            file_info[stored] = current

            self._save_metadata(metadata, data_key)

        except UnsafePathError as exc:
            raise VaultError(f"Unsafe vault path: {exc}") from exc

    def destroy(self):
        """
        Best-effort logical destruction.

        This does not guarantee forensic erasure on SSDs, snapshots,
        backups, synchronised folders, or storage with wear levelling.
        """
        vault_id = None

        try:
            vault_id = self.vault_id
        except OSError:
            pass

        if vault_id:
            try:
                clear_attempts(vault_id)
            except OSError:
                pass

        shutil.rmtree(self.path, ignore_errors=True)