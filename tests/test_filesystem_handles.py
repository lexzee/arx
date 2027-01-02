"""Callback-level tests for logical identity and open-handle lifetimes.

WinFsp is a Windows integration dependency.  The small shim below lets the
callback logic and the real encrypted vault implementation run on other
platforms; it is not used as a substitute for a Windows integration test.
"""
from __future__ import annotations

import importlib.util
import sys
import threading
import time
import types
from concurrent.futures import ThreadPoolExecutor

import pytest


if importlib.util.find_spec("winfspy") is None:
    winfspy = types.ModuleType("winfspy")

    class BaseFileSystemOperations:
        pass

    class WinFspError(Exception):
        pass

    for name in (
        "NTStatusAccessDenied",
        "NTStatusObjectNameNotFound",
        "NTStatusNotADirectory",
        "NTStatusDirectoryNotEmpty",
        "NTStatusMediaWriteProtected",
        "NTStatusObjectNameCollision",
    ):
        setattr(winfspy, name, type(name, (WinFspError,), {}))

    winfspy.BaseFileSystemOperations = BaseFileSystemOperations
    winfspy.FILE_ATTRIBUTE = types.SimpleNamespace(
        FILE_ATTRIBUTE_DIRECTORY=0x10,
        FILE_ATTRIBUTE_ARCHIVE=0x20,
        FILE_ATTRIBUTE_READONLY=0x1,
        FILE_ATTRIBUTE_NORMAL=0x80,
        INVALID_FILE_ATTRIBUTES=-1,
    )
    winfspy.CREATE_FILE_CREATE_OPTIONS = types.SimpleNamespace(
        FILE_DIRECTORY_FILE=0x1,
        FILE_DELETE_ON_CLOSE=0x1000,
    )
    sys.modules["winfspy"] = winfspy
    sys.modules["winfspy.plumbing"] = types.ModuleType("winfspy.plumbing")

    security = types.ModuleType("winfspy.plumbing.security_descriptor")

    class SecurityDescriptor:
        handle = 1
        size = 1

        @classmethod
        def from_string(cls, _value):
            return cls()

    security.SecurityDescriptor = SecurityDescriptor
    sys.modules[security.__name__] = security

    win32_filetime = types.ModuleType("winfspy.plumbing.win32_filetime")
    win32_filetime.filetime_now = lambda: 1
    sys.modules[win32_filetime.__name__] = win32_filetime


from app.crypto import encrypt_metadata, generate_data_key
from app.filesystem import (
    ARXOperations,
    NTStatusAccessDenied,
    NTStatusDirectoryNotEmpty,
    NTStatusObjectNameCollision,
    NTStatusObjectNameNotFound,
)
from app.vault import Vault, vault_lock


ACCESS = 0xC0000000  # GENERIC_READ | GENERIC_WRITE
ARCHIVE = 0x20
DELETE_ON_CLOSE = 0x00001000


def make_operations(tmp_path):
    vault_path = tmp_path / "vault"
    objects = vault_path / "objects"
    objects.mkdir(parents=True)
    vault_id = "0" * 32
    (vault_path / "vault.id").write_text(vault_id, encoding="utf-8")
    vault = Vault(vault_path)
    data_key = generate_data_key()
    (vault_path / "metadata.enc").write_bytes(
        encrypt_metadata(
            {"format": 1, "objects": {}, "directories": []},
            data_key,
            vault_id,
        )
    )
    return ARXOperations(vault, data_key), vault, data_key


def create_file(ops, name, contents):
    context = ops.create(
        "\\" + name,
        0,
        ACCESS,
        ARCHIVE,
        None,
        0,
    )
    ops.write(context, contents, 0, False, False)
    ops.flush(context)
    return context


def create_directory(ops, name):
    return ops.create(
        "\\" + name,
        1,
        ACCESS,
        0x10,
        None,
        0,
    )


def read_all(ops, context):
    return ops.read(context, 0, 1024 * 1024)


def test_file_rename_keeps_handle_identity_and_allows_writes(tmp_path):
    ops, _vault, _key = make_operations(tmp_path)
    first = create_file(ops, "old.txt", b"before")
    second = ops.open("\\old.txt", 0, ACCESS)
    identity = first.node.identity
    index = ops.get_file_info(first)["index_number"]

    ops.rename(first, "\\old.txt", "\\new.txt", False)

    assert first.node.path == second.node.path
    assert str(first.node.path) == "\\new.txt"
    assert first.node.identity == second.node.identity == identity
    assert ops.get_file_info(second)["index_number"] == index
    assert read_all(ops, second) == b"before"

    ops.overwrite(second, 0, False, 0)
    ops.write(second, b"after", 0, False, False)
    ops.flush(second)
    assert read_all(ops, ops.open("\\new.txt", 0, ACCESS)) == b"after"
    with pytest.raises(NTStatusObjectNameNotFound):
        ops.open("\\old.txt", 0, ACCESS)


def test_directory_rename_rebinds_nested_file_handles(tmp_path):
    ops, vault, data_key = make_operations(tmp_path)
    docs = create_directory(ops, "docs")
    create_directory(ops, "docs/sub")
    original = create_file(ops, "docs/sub/file.txt", b"before")
    nested = ops.open("\\docs\\sub\\file.txt", 0, ACCESS)
    directory_handle = ops.open("\\docs\\sub", 0, ACCESS)
    identity = original.node.identity

    ops.rename(docs, "\\docs", "\\archive", False)

    assert str(nested.node.path) == "\\archive\\sub\\file.txt"
    assert str(directory_handle.node.path) == "\\archive\\sub"
    assert read_all(ops, nested) == b"before"

    ops.overwrite(nested, 0, False, 0)
    ops.write(nested, b"after", 0, False, False)
    ops.flush(nested)
    assert read_all(ops, ops.open("\\archive\\sub\\file.txt", 0, ACCESS)) == b"after"

    # Identities are persisted in file_info, so they survive a remount too.
    remounted = ARXOperations(vault, data_key)
    reopened = remounted.open("\\archive\\sub\\file.txt", 0, ACCESS)
    assert reopened.node.identity == identity
    assert read_all(remounted, reopened) == b"after"


def test_detached_directory_handle_does_not_list_replacement(tmp_path):
    ops, _vault, _key = make_operations(tmp_path)
    source = create_directory(ops, "source")
    create_directory(ops, "target")
    old_target = ops.open("\\target", 0, ACCESS)

    ops.rename(source, "\\source", "\\target", True)
    new_target = ops.open("\\target", 0, ACCESS)
    create_file(ops, "target/new.txt", b"new")

    old_names = {
        entry["file_name"] for entry in ops.read_directory(old_target, None)
    }
    new_names = {
        entry["file_name"] for entry in ops.read_directory(new_target, None)
    }
    assert "new.txt" not in old_names
    assert "new.txt" in new_names


def test_nonempty_directory_replacement_preserves_displaced_handles(tmp_path):
    ops, vault, _key = make_operations(tmp_path)
    source_dir = create_directory(ops, "source")
    source_file = create_file(ops, "source/keep.txt", b"source")
    create_directory(ops, "source/nested")
    source_nested = create_file(ops, "source/nested/move.txt", b"nested")

    old_target_dir = create_directory(ops, "target")
    old_file = create_file(ops, "target/old.txt", b"old")
    create_directory(ops, "target/nested")
    old_nested_file = create_file(
        ops, "target/nested/old.txt", b"old nested"
    )
    old_objects = {
        old_file.node.object_id: vault.objects_path / old_file.node.object_id,
        old_nested_file.node.object_id: (
            vault.objects_path / old_nested_file.node.object_id
        ),
    }
    old_file_peer = ops.open("\\target\\old.txt", 0, ACCESS)
    old_nested_peer = ops.open("\\target\\nested\\old.txt", 0, ACCESS)

    ops.rename(source_dir, "\\source", "\\target", True)

    assert str(source_dir.node.path) == "\\target"
    assert str(source_file.node.path) == "\\target\\keep.txt"
    assert read_all(ops, source_file) == b"source"
    assert read_all(ops, source_nested) == b"nested"
    assert not old_target_dir.node.attached
    assert not old_file.node.attached
    assert not old_nested_file.node.attached
    assert read_all(ops, old_file) == b"old"
    assert read_all(ops, old_nested_file) == b"old nested"

    # A stale handle may read its old generation, but cannot write through or
    # issue a delete that affects the replacement now at the same pathname.
    with pytest.raises(NTStatusAccessDenied):
        ops.write(old_file, b"stale write", 0, False, False)
    ops.cleanup(old_file, "\\target\\old.txt", 1)
    assert read_all(ops, ops.open("\\target\\keep.txt", 0, ACCESS)) == b"source"

    new_target = ops.open("\\target", 0, ACCESS)
    new_names = {
        entry["file_name"] for entry in ops.read_directory(new_target, None)
    }
    assert "keep.txt" in new_names
    assert "nested" in new_names
    assert "old.txt" not in new_names
    old_names = {
        entry["file_name"] for entry in ops.read_directory(old_target_dir, None)
    }
    assert "keep.txt" not in old_names
    assert "nested" not in old_names

    assert read_all(ops, old_file_peer) == b"old"
    assert read_all(ops, old_nested_peer) == b"old nested"
    assert all(path.exists() for path in old_objects.values())
    ops.close(old_file)
    assert old_objects[old_file.node.object_id].exists()
    ops.close(old_file_peer)
    assert not old_objects[old_file.node.object_id].exists()
    ops.close(old_nested_file)
    assert old_objects[old_nested_file.node.object_id].exists()
    ops.close(old_nested_peer)
    assert not old_objects[old_nested_file.node.object_id].exists()


def test_nonempty_directory_replacement_requires_explicit_flag(tmp_path):
    ops, _vault, _key = make_operations(tmp_path)
    source_dir = create_directory(ops, "source")
    source_file = create_file(ops, "source/child.txt", b"source")
    create_directory(ops, "target")
    old_file = create_file(ops, "target/old.txt", b"old")

    with pytest.raises(NTStatusObjectNameCollision):
        ops.rename(source_dir, "\\source", "\\target", False)

    assert source_dir.node.attached
    assert old_file.node.attached
    assert read_all(ops, source_file) == b"source"
    assert read_all(ops, old_file) == b"old"


def test_directory_to_file_replacement_is_rejected_without_detaching(tmp_path):
    ops, _vault, _key = make_operations(tmp_path)
    source_dir = create_directory(ops, "source")
    source_file = create_file(ops, "source/child.txt", b"source")
    target_file = create_file(ops, "target.txt", b"target")

    with pytest.raises(NTStatusAccessDenied):
        ops.rename(source_dir, "\\source", "\\target.txt", True)

    assert source_dir.node.attached
    assert target_file.node.attached
    assert read_all(ops, source_file) == b"source"
    assert read_all(ops, target_file) == b"target"


def test_replacement_preserves_old_handles_until_their_final_close(tmp_path):
    ops, _vault, _key = make_operations(tmp_path)
    source = create_file(ops, "source.txt", b"source")
    destination = create_file(ops, "target.txt", b"destination")
    old_destination = ops.open("\\target.txt", 0, ACCESS)
    old_object = destination.node.object_id
    old_identity = destination.node.identity
    source_identity = source.node.identity

    ops.rename(source, "\\source.txt", "\\target.txt", True)

    assert not destination.node.attached
    assert not old_destination.node.attached
    assert destination.node.identity == old_identity
    assert source.node.identity == source_identity
    assert str(source.node.path) == "\\target.txt"
    assert read_all(ops, destination) == b"destination"
    assert read_all(ops, old_destination) == b"destination"
    assert read_all(ops, source) == b"source"
    assert read_all(ops, ops.open("\\target.txt", 0, ACCESS)) == b"source"
    assert (tmp_path / "vault" / "objects" / old_object).exists()

    # A delete requested on an old handle must not delete the replacement at
    # the same pathname.
    ops.cleanup(destination, "\\target.txt", 1)
    assert read_all(ops, ops.open("\\target.txt", 0, ACCESS)) == b"source"

    ops.close(destination)
    assert (tmp_path / "vault" / "objects" / old_object).exists()
    ops.close(old_destination)
    assert not (tmp_path / "vault" / "objects" / old_object).exists()


def test_delete_keeps_old_object_until_final_handle_close(tmp_path):
    ops, _vault, _key = make_operations(tmp_path)
    first = create_file(ops, "delete.txt", b"contents")
    second = ops.open("\\delete.txt", 0, ACCESS)
    object_id = first.node.object_id
    object_path = tmp_path / "vault" / "objects" / object_id

    ops.cleanup(first, "\\delete.txt", 1)

    assert not first.node.attached
    assert read_all(ops, first) == b"contents"
    assert read_all(ops, second) == b"contents"
    assert object_path.exists()

    ops.close(first)
    assert object_path.exists()
    ops.close(second)
    assert not object_path.exists()
    with pytest.raises(NTStatusObjectNameNotFound):
        ops.open("\\delete.txt", 0, ACCESS)


def test_flush_retires_old_generation_without_breaking_other_handles(tmp_path):
    ops, _vault, _key = make_operations(tmp_path)
    first = create_file(ops, "flush.txt", b"one")
    second = ops.open("\\flush.txt", 0, ACCESS)
    old_object = first.node.object_id
    object_path = tmp_path / "vault" / "objects" / old_object

    ops.overwrite(first, 0, False, 0)
    ops.write(first, b"two", 0, False, False)
    ops.flush(first)

    assert read_all(ops, second) == b"two"
    assert object_path.exists()
    ops.close(first)
    assert object_path.exists()
    ops.close(second)
    assert not object_path.exists()


def test_retired_object_is_retried_on_a_later_close(tmp_path, monkeypatch):
    from pathlib import Path

    ops, vault, _key = make_operations(tmp_path)
    first = create_file(ops, "retry.txt", b"one")
    second = ops.open("\\retry.txt", 0, ACCESS)
    old_object = first.node.object_id
    object_path = vault.objects_path / old_object

    ops.overwrite(first, 0, False, 0)
    ops.write(first, b"two", 0, False, False)
    ops.flush(first)
    ops.close(first)
    assert object_path.exists()

    original_unlink = Path.unlink
    fail_deletion = True

    def fail_transiently(path, *args, **kwargs):
        if path == object_path and fail_deletion:
            raise PermissionError(32, "The process cannot access the file")
        return original_unlink(path, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", fail_transiently)
    ops.close(second)
    assert object_path.exists()
    assert old_object in ops._pending_object_deletions

    # A later handle close retries pending deletions after the transient
    # Windows-style failure has cleared.
    fail_deletion = False
    reopened = ops.open("\\retry.txt", 0, ACCESS)
    ops.close(reopened)
    assert not object_path.exists()
    assert old_object not in ops._pending_object_deletions


def test_single_creation_handle_releases_replaced_generation_on_close(tmp_path):
    ops, vault, _key = make_operations(tmp_path)
    context = ops.create(
        "\\source.txt", 0, ACCESS, ARCHIVE, None, 0
    )
    initial_object = context.node.object_id
    ops.write(context, b"source", 0, False, False)
    ops.flush(context)
    written_object = context.node.object_id

    ops.cleanup(context, "\\source.txt", 0)
    ops.close(context)

    remaining = {path.name for path in vault.objects_path.iterdir()}
    assert initial_object not in remaining
    assert written_object in remaining
    assert not context.write_state.contexts
    assert not ops._open_handles


def test_debug_trace_reports_close_lifecycle(tmp_path, capsys):
    from app.filesystem import _trace_winfsp_callbacks

    ops, _vault, _key = make_operations(tmp_path)
    _trace_winfsp_callbacks(ops)
    context = ops.create(
        "\\trace.txt", 0, ACCESS, ARCHIVE, None, 0
    )
    ops.write(context, b"contents", 0, False, False)
    ops.flush(context)
    ops.cleanup(context, "\\trace.txt", 1)
    ops.close(context)

    close_lines = [
        line
        for line in capsys.readouterr().err.splitlines()
        if line.startswith("ARX:close ")
    ]
    assert len(close_lines) == 2
    assert "closed=False" in close_lines[0]
    assert "contexts=1" in close_lines[0]
    assert "closed=True" in close_lines[1]
    assert "registered_id=None" in close_lines[1]
    assert "contexts=0" in close_lines[1]
    assert "open_state=0" in close_lines[1]


def test_debug_trace_reports_pending_object_unlink_error(
    tmp_path, monkeypatch, capsys
):
    from pathlib import Path

    from app.filesystem import _trace_winfsp_callbacks

    ops, vault, _key = make_operations(tmp_path)
    _trace_winfsp_callbacks(ops)
    context = ops.create(
        "\\source.txt", 0, ACCESS, ARCHIVE, None, 0
    )
    initial_object = context.node.object_id
    ops.write(context, b"source", 0, False, False)
    ops.flush(context)
    object_path = vault.objects_path / initial_object
    original_unlink = Path.unlink

    def fail_initial_unlink(path, *args, **kwargs):
        if path == object_path:
            error = PermissionError(13, "Access is denied")
            error.winerror = 32
            raise error
        return original_unlink(path, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", fail_initial_unlink)
    ops.cleanup(context, "\\source.txt", 0)
    ops.close(context)

    trace = capsys.readouterr().err
    assert f"ARX:object-delete object={initial_object} reason=pending" in trace
    assert (
        f"ARX:object-delete object={initial_object} reason=unlink-error"
        in trace
    )
    assert "winerror=32" in trace
    assert object_path.exists()
    assert initial_object in ops._pending_object_deletions


def test_pending_object_is_retained_while_name_is_listed(
    tmp_path, monkeypatch, capsys
):
    from pathlib import Path

    from app.filesystem import _trace_winfsp_callbacks

    ops, vault, _key = make_operations(tmp_path)
    _trace_winfsp_callbacks(ops)
    context = ops.create(
        "\\source.txt", 0, ACCESS, ARCHIVE, None, 0
    )
    initial_object = context.node.object_id
    ops.write(context, b"source", 0, False, False)
    ops.flush(context)
    object_path = vault.objects_path / initial_object

    # Model DeleteFile succeeding while Windows keeps a delete-pending name
    # visible until another handle closes.
    monkeypatch.setattr(Path, "unlink", lambda *args, **kwargs: None)
    ops.cleanup(context, "\\source.txt", 0)
    ops.close(context)

    trace = capsys.readouterr().err
    assert object_path.exists()
    assert initial_object in ops._pending_object_deletions
    assert (
        f"ARX:object-delete object={initial_object} reason=delete-pending"
        in trace
    )


def test_debug_interop_trace_preserves_open_identity(tmp_path, monkeypatch, capsys):
    from cffi import FFI

    from app.filesystem import _trace_run_id, _trace_winfsp_callbacks

    run_id = "0123456789abcdef0123456789abcdef"
    assert _trace_run_id(f"\\__STAGE3C_{run_id.upper()}\\TARGET.TXT") == run_id

    ops, _vault, _key = make_operations(tmp_path)
    ffi = FFI()
    monkeypatch.setattr(
        sys.modules["winfspy.plumbing"], "ffi", ffi, raising=False
    )
    ops._opened_objs = {}

    def ll_open(file_name, create_options, granted_access, p_context, _file_info):
        context = ops.open(file_name, create_options, granted_access)
        handle = ffi.new_handle(context)
        p_context[0] = handle
        ops._opened_objs[handle] = context
        return 0

    def ll_close(file_context):
        ops.close(ffi.from_handle(file_context))
        del ops._opened_objs[file_context]

    ops.ll_open = ll_open
    ops.ll_close = ll_close
    _trace_winfsp_callbacks(ops)

    context = create_file(ops, "trace.txt", b"contents")
    ops.close(context)
    p_context = [None]
    assert ops.ll_open("\\trace.txt", 0, ACCESS, p_context, object()) == 0
    open_id = ffi.from_handle(p_context[0])._arx_trace_open_id
    assert open_id != "unknown"
    assert ops.ll_close(p_context[0]) is None
    assert not ops._opened_objs

    trace = capsys.readouterr().err
    assert f"ll_open return result=0 file_context=" in trace
    assert f"open_id={open_id}" in trace
    assert "ll_close return" in trace
    assert "opened_objs=0" in trace


def test_peer_close_retries_a_deferred_delete(tmp_path):
    ops, vault, data_key = make_operations(tmp_path)
    first = create_file(ops, "shared.txt", b"contents")
    peer = ARXOperations(vault, data_key)
    peer_handle = peer.open("\\shared.txt", 0, ACCESS)
    object_path = tmp_path / "vault" / "objects" / first.node.object_id

    ops.cleanup(first, "\\shared.txt", 1)
    ops.close(first)
    assert object_path.exists()
    assert read_all(peer, peer_handle) == b"contents"

    peer.close(peer_handle)
    assert not object_path.exists()


def test_mount_enables_posix_before_creating_filesystem(tmp_path, monkeypatch):
    from app.filesystem import mount_vault
    from app.mount_lock import WritableMountError

    _ops, vault, data_key = make_operations(tmp_path)
    events = []

    class FakeFileSystem:
        def __init__(self, _mountpoint, _operations, **_volume_params):
            self._volume_params = object()
            self._apply_volume_params()
            self._create_file_system()

        def _apply_volume_params(self):
            events.append("volume-params")

        def _create_file_system(self):
            events.append("create")

        def start(self):
            events.append("start")

        def stop(self):
            events.append("stop")

    monkeypatch.setattr(
        sys.modules["winfspy"], "FileSystem", FakeFileSystem, raising=False
    )
    monkeypatch.setattr(
        "app.filesystem._check_posix_winfsp_support",
        lambda: events.append("version"),
    )
    monkeypatch.setattr(
        "app.filesystem._enable_posix_unlink_rename",
        lambda _params: events.append("posix"),
    )

    filesystem = mount_vault(vault, data_key, "V:")

    assert events == ["volume-params", "version", "posix", "create", "start"]
    with pytest.raises(WritableMountError, match="already has a writable mount"):
        mount_vault(vault, data_key, "W:")
    filesystem.stop()
    assert events[-1] == "stop"


def test_mount_start_failure_stops_native_filesystem(tmp_path, monkeypatch):
    from app.filesystem import mount_vault

    _ops, vault, data_key = make_operations(tmp_path)
    events = []

    class FakeFileSystem:
        def __init__(self, _mountpoint, _operations, **_volume_params):
            self._volume_params = object()
            self._apply_volume_params()
            self._create_file_system()

        def _apply_volume_params(self):
            pass

        def _create_file_system(self):
            pass

        def start(self):
            events.append("start")
            raise RuntimeError("start failed")

        def stop(self):
            events.append("stop")

    monkeypatch.setattr(
        sys.modules["winfspy"], "FileSystem", FakeFileSystem, raising=False
    )
    monkeypatch.setattr(
        "app.filesystem._check_posix_winfsp_support", lambda: None
    )
    monkeypatch.setattr(
        "app.filesystem._enable_posix_unlink_rename", lambda _params: None
    )

    with pytest.raises(RuntimeError, match="start failed"):
        mount_vault(vault, data_key, "V:")
    assert events == ["start", "stop"]

    # A successful cleanup stop releases the Stage 5 writable-mount lease.
    from app.mount_lock import acquire_writable_mount

    lease = acquire_writable_mount(vault)
    lease.release()


def test_mount_stop_failure_keeps_writable_lease(tmp_path, monkeypatch):
    from app.filesystem import mount_vault
    from app.mount_lock import WritableMountError, acquire_writable_mount

    _ops, vault, data_key = make_operations(tmp_path)

    class FakeFileSystem:
        def __init__(self, _mountpoint, _operations, **_volume_params):
            self.fail_stop = True

        def start(self):
            pass

        def stop(self):
            if self.fail_stop:
                raise RuntimeError("stop failed")

    monkeypatch.setattr(
        sys.modules["winfspy"], "FileSystem", FakeFileSystem, raising=False
    )
    monkeypatch.setattr(
        "app.filesystem._check_posix_winfsp_support", lambda: None
    )
    monkeypatch.setattr(
        "app.filesystem._enable_posix_unlink_rename", lambda _params: None
    )

    filesystem = mount_vault(vault, data_key, "V:")
    with pytest.raises(RuntimeError, match="stop failed"):
        filesystem.stop()
    with pytest.raises(WritableMountError, match="already has a writable mount"):
        acquire_writable_mount(vault)

    # A later successful stop releases the lease and permits a new mount.
    filesystem.fail_stop = False
    filesystem.stop()
    lease = acquire_writable_mount(vault)
    lease.release()


def test_posix_winfsp_version_check_rejects_old_driver(monkeypatch):
    from app.filesystem import _check_posix_winfsp_support

    class FakeFFI:
        requested_types = []

        @staticmethod
        def new(_type):
            FakeFFI.requested_types.append(_type)
            return [0]

    class FakeLib:
        @staticmethod
        def FspVersion(version):
            version[0] = 0x00010009  # WinFsp 1.9
            return 0

    monkeypatch.setattr(
        sys.modules["winfspy.plumbing"], "ffi", FakeFFI(), raising=False
    )
    monkeypatch.setattr(
        sys.modules["winfspy.plumbing"], "lib", FakeLib(), raising=False
    )
    monkeypatch.setattr(
        sys.modules["winfspy.plumbing"], "nt_success", lambda result: result == 0,
        raising=False,
    )

    with pytest.raises(RuntimeError, match="1.9"):
        _check_posix_winfsp_support()

    assert FakeFFI.requested_types == ["PUINT32"]


def test_posix_volume_flag_preserves_existing_flags(monkeypatch):
    from cffi import FFI

    from app.filesystem import (
        _POSIX_UNLINK_RENAME_FLAG,
        _enable_posix_unlink_rename,
    )

    ffi = FFI()
    ffi.cdef(
        """
        typedef unsigned int UINT32;
        typedef UINT32 *PUINT32;
        typedef struct {
            uint16_t Version;
            uint16_t SectorSize;
            uint16_t SectorsPerAllocationUnit;
            uint16_t MaxComponentLength;
            uint64_t VolumeCreationTime;
            uint32_t VolumeSerialNumber;
            uint32_t TransactTimeout;
            uint32_t IrpTimeout;
            uint32_t IrpCapacity;
            uint32_t FileInfoTimeout;
            uint32_t Flags;
            uint32_t Tail;
        } TestVolumeParams;
        """
    )
    monkeypatch.setattr(
        sys.modules["winfspy.plumbing"], "ffi", ffi, raising=False
    )
    params = ffi.new("TestVolumeParams *")
    params.Flags = 0x12345678
    params.Tail = 0xAABBCCDD

    _enable_posix_unlink_rename(params)
    _enable_posix_unlink_rename(params)

    assert params.Flags == 0x12345678 | _POSIX_UNLINK_RENAME_FLAG
    assert params.Tail == 0xAABBCCDD


def test_peer_mount_does_not_collect_an_open_handles_object(tmp_path):
    ops, vault, data_key = make_operations(tmp_path)
    source = create_file(ops, "source.txt", b"source")
    destination = create_file(ops, "target.txt", b"destination")
    old_object = destination.node.object_id
    object_path = tmp_path / "vault" / "objects" / old_object
    ops.rename(source, "\\source.txt", "\\target.txt", True)

    # A second adapter represents another mount of the same vault.  Its mount
    # fallback must not collect the object retained by the first mount.
    peer = ARXOperations(vault, data_key)
    assert object_path.exists()
    assert read_all(ops, destination) == b"destination"
    assert read_all(peer, peer.open("\\target.txt", 0, ACCESS)) == b"source"

    ops.close(destination)
    assert not object_path.exists()


def test_set_delete_waits_for_last_cleanup_and_retains_objects(tmp_path):
    ops, _vault, _key = make_operations(tmp_path)
    first = create_file(ops, "delete.txt", b"contents")
    second = ops.open("\\delete.txt", 0, ACCESS)
    object_path = tmp_path / "vault" / "objects" / first.node.object_id

    ops.set_delete(first, "\\delete.txt", True)
    assert first.node.delete_requested
    ops.cleanup(first, "\\delete.txt", 0)

    # SetDelete without FspCleanupDelete is completed by the last local
    # cleanup, not by the first handle that happens to clean up.
    assert first.node.attached
    assert read_all(ops, second) == b"contents"
    ops.cleanup(second, "\\delete.txt", 0)
    assert not first.node.attached
    assert read_all(ops, first) == b"contents"
    assert read_all(ops, second) == b"contents"
    assert object_path.exists()

    ops.close(first)
    assert object_path.exists()
    ops.close(second)
    assert not object_path.exists()
    with pytest.raises(NTStatusObjectNameNotFound):
        ops.open("\\delete.txt", 0, ACCESS)


def test_set_delete_false_cancels_a_pending_request(tmp_path):
    ops, _vault, _key = make_operations(tmp_path)
    context = create_file(ops, "keep.txt", b"contents")

    ops.set_delete(context, "\\keep.txt", True)
    with pytest.raises(NTStatusAccessDenied):
        ops.open("\\keep.txt", 0, ACCESS)
    ops.set_delete(context, "\\keep.txt", False)
    ops.cleanup(context, "\\keep.txt", 0)
    ops.cleanup(context, "\\keep.txt", 1)

    assert context.node.attached
    assert read_all(ops, ops.open("\\keep.txt", 0, ACCESS)) == b"contents"
    ops.close(context)


def test_create_delete_on_close_without_cleanup_delete_flag(tmp_path):
    ops, vault, _key = make_operations(tmp_path)
    context = ops.create(
        "\\temporary.txt", DELETE_ON_CLOSE, ACCESS, ARCHIVE, None, 0
    )
    ops.write(context, b"temporary", 0, False, False)

    # FILE_DELETE_ON_CLOSE must not depend on WinFsp adding FspCleanupDelete.
    ops.cleanup(context, "\\temporary.txt", 0)
    assert not context.node.attached
    assert any(vault.objects_path.iterdir())

    ops.close(context)
    assert not any(vault.objects_path.iterdir())
    with pytest.raises(NTStatusObjectNameNotFound):
        ops.open("\\temporary.txt", 0, ACCESS)


def test_open_delete_on_close_finishes_at_last_close(tmp_path):
    ops, _vault, _key = make_operations(tmp_path)
    first = create_file(ops, "shared.txt", b"contents")
    second = ops.open("\\shared.txt", 0, ACCESS)
    deleting = ops.open("\\shared.txt", DELETE_ON_CLOSE, ACCESS)
    object_path = tmp_path / "vault" / "objects" / first.node.object_id

    ops.cleanup(first, "\\shared.txt", 0)
    ops.cleanup(second, "\\shared.txt", 0)
    assert first.node.attached

    # The deleting handle may close without a delete flag reaching Cleanup.
    ops.close(deleting)
    assert not first.node.attached
    assert read_all(ops, first) == b"contents"
    assert read_all(ops, second) == b"contents"
    assert object_path.exists()

    ops.close(first)
    assert object_path.exists()
    ops.close(second)
    assert not object_path.exists()


def test_stale_delete_request_does_not_mark_replacement(tmp_path):
    ops, _vault, _key = make_operations(tmp_path)
    source = create_file(ops, "source.txt", b"source")
    destination = create_file(ops, "target.txt", b"destination")
    old_destination = ops.open("\\target.txt", 0, ACCESS)
    ops.rename(source, "\\source.txt", "\\target.txt", True)

    ops.set_delete(old_destination, "\\target.txt", True)
    ops.cleanup(old_destination, "\\target.txt", 1)

    assert source.node.attached
    assert read_all(ops, ops.open("\\target.txt", 0, ACCESS)) == b"source"
    ops.close(old_destination)


def test_delete_on_close_follows_rename(tmp_path):
    ops, vault, _key = make_operations(tmp_path)
    context = ops.create(
        "\\old.txt", DELETE_ON_CLOSE, ACCESS, ARCHIVE, None, 0
    )
    ops.write(context, b"contents", 0, False, False)
    ops.rename(context, "\\old.txt", "\\new.txt", False)

    assert context.node.delete_requested
    ops.cleanup(context, "\\new.txt", 0)
    assert not context.node.attached
    with pytest.raises(NTStatusObjectNameNotFound):
        ops.open("\\new.txt", 0, ACCESS)
    ops.close(context)
    assert not any(vault.objects_path.iterdir())


def test_empty_directory_delete_on_close(tmp_path):
    ops, vault, _key = make_operations(tmp_path)
    context = ops.create(
        "\\empty", 1 | DELETE_ON_CLOSE, ACCESS, 0x10, None, 0
    )

    ops.cleanup(context, "\\empty", 0)
    assert not context.node.attached
    ops.close(context)
    assert vault._load_metadata(_key)["directories"] == []


def test_set_delete_rejects_non_empty_directory(tmp_path):
    ops, _vault, _key = make_operations(tmp_path)
    directory = create_directory(ops, "folder")
    child = create_file(ops, "folder/child.txt", b"contents")

    with pytest.raises(NTStatusDirectoryNotEmpty):
        ops.set_delete(directory, "\\folder", True)
    assert not directory.node.delete_requested

    ops.close(child)
    ops.close(directory)


def test_peer_mounts_share_namespace_and_preserve_disjoint_writes(tmp_path):
    ops, vault, data_key = make_operations(tmp_path)
    create_file(ops, "shared.txt", b"abcdef")
    left = ops.open("\\shared.txt", 0, ACCESS)

    # Use a distinct Vault and adapter instance to represent a second mount.
    peer = ARXOperations(Vault(vault.path), data_key)
    right = peer.open("\\shared.txt", 0, ACCESS)
    assert left.node is right.node

    ops.write(left, b"AB", 0, False, False)
    peer.write(right, b"EF", 4, False, False)
    ops.flush(left)
    peer.flush(right)

    assert vault.read_file_bytes("shared.txt", data_key) == b"ABcdEF"


def test_peer_mount_overlapping_writes_use_last_write_order(tmp_path):
    ops, vault, data_key = make_operations(tmp_path)
    create_file(ops, "shared.txt", b"abcdef")
    left = ops.open("\\shared.txt", 0, ACCESS)
    peer = ARXOperations(Vault(vault.path), data_key)
    right = peer.open("\\shared.txt", 0, ACCESS)

    ops.write(left, b"LEFT", 1, False, False)
    # This is the last overlapping write.  Flushing the other handle afterwards
    # must not resurrect its stale independent buffer.
    peer.write(right, b"RIGHT", 1, False, False)
    # Flush the older left buffer last.  With independent buffers this would
    # resurrect LEFT; a shared buffer must retain the last write, RIGHT.
    peer.flush(right)
    ops.flush(left)

    assert vault.read_file_bytes("shared.txt", data_key) == b"aRIGHT"


def test_vault_instances_serialize_metadata_read_modify_write(
    tmp_path, monkeypatch
):
    _ops, vault, data_key = make_operations(tmp_path)
    first = Vault(vault.path)
    second = Vault(vault.path)
    assert vault_lock(first) is vault_lock(second)

    original_load = Vault._load_metadata
    guard = threading.Lock()
    start = threading.Barrier(2)
    active = 0
    maximum_active = 0

    def measured_load(self, key):
        nonlocal active, maximum_active
        with guard:
            active += 1
            maximum_active = max(maximum_active, active)
        try:
            # Make an unlocked read-modify-write race observable without
            # relying on thread scheduling luck.
            time.sleep(0.01)
            return original_load(self, key)
        finally:
            with guard:
                active -= 1

    monkeypatch.setattr(Vault, "_load_metadata", measured_load)

    def create(vault_instance, name):
        start.wait()
        vault_instance.create_file(name, data_key)

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [
            pool.submit(create, first, "first.txt"),
            pool.submit(create, second, "second.txt"),
        ]
        for future in futures:
            future.result(timeout=5)

    assert maximum_active == 1
    assert set(vault._load_metadata(data_key)["objects"]) == {
        "first.txt", "second.txt"
    }


def test_peer_replacement_preserves_old_handle_and_object_lifetime(tmp_path):
    ops, vault, data_key = make_operations(tmp_path)
    source = create_file(ops, "source.txt", b"source")
    old_handle = create_file(ops, "target.txt", b"destination")
    old_object = old_handle.node.object_id
    object_path = vault.objects_path / old_object
    peer = ARXOperations(Vault(vault.path), data_key)
    peer_old_handle = peer.open("\\target.txt", 0, ACCESS)

    ops.rename(source, "\\source.txt", "\\target.txt", True)

    assert not old_handle.node.attached
    assert read_all(peer, peer_old_handle) == b"destination"
    with pytest.raises(NTStatusAccessDenied):
        peer.write(peer_old_handle, b"stale", 0, False, False)
    ops.flush(old_handle)
    assert vault.read_file_bytes("target.txt", data_key) == b"source"

    ops.close(old_handle)
    assert object_path.exists()
    ops.close(peer_old_handle)
    assert not object_path.exists()


def test_peer_mounts_serialize_concurrent_namespace_changes(tmp_path):
    first, vault, data_key = make_operations(tmp_path)
    second = ARXOperations(Vault(vault.path), data_key)
    start = threading.Barrier(2)

    def create(ops, name):
        start.wait()
        return create_file(ops, name, name.encode("ascii"))

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [
            pool.submit(create, first, "first.txt"),
            pool.submit(create, second, "second.txt"),
        ]
        for future in futures:
            future.result(timeout=5)

    assert set(vault._load_metadata(data_key)["objects"]) == {
        "first.txt", "second.txt"
    }
    assert read_all(first, first.open("\\second.txt", 0, ACCESS)) == b"second.txt"
    assert read_all(second, second.open("\\first.txt", 0, ACCESS)) == b"first.txt"
