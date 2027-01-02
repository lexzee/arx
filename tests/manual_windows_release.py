"""Native Windows release integration harness.

Run through tests/manual_windows_release.ps1 on a 64-bit Windows machine with
WinFsp 2022+ and the project dependencies installed.  This is a manual native
integration test, not part of the cross-platform pytest suite.
"""
from __future__ import annotations

import argparse
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path


READY_ENV = "ARX_TEST_READY"
RELEASE_ENV = "ARX_TEST_RELEASE"
DONE_ENV = "ARX_TEST_DONE"
ERROR_ENV = "ARX_TEST_ERROR"


def wait_for(
    app,
    predicate,
    description: str,
    timeout: float = 30,
    required: bool = True,
) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        app.processEvents()
        if predicate():
            return True
        time.sleep(0.05)
    app.processEvents()
    completed = predicate()
    if required and not completed:
        raise AssertionError(f"Timed out waiting for {description}")
    return completed


def wait_mount_idle(app, window) -> None:
    wait_for(
        app,
        lambda: not window._mount_workers and not window._unmount_workers,
        "mount/unmount worker completion",
    )


def wait_file_idle(app, window) -> None:
    wait_for(app, lambda: not window._file_workers, "file worker completion")


def select_file(page, name: str):
    from PySide6.QtCore import Qt

    for index in range(page.file_list.count()):
        item = page.file_list.item(index)
        entry = item.data(Qt.ItemDataRole.UserRole)
        if entry is not None and entry.name == name:
            return item
    raise AssertionError(f"Mounted file {name!r} was not listed")


def release_helper(app, release: Path, done: Path, error: Path) -> None:
    if not release.exists():
        release.write_text("release", encoding="utf-8")
    wait_for(
        app,
        lambda: done.exists() or error.exists(),
        "external helper shutdown",
        timeout=10,
    )


def run(args) -> None:
    if sys.platform != "win32":
        raise RuntimeError("This harness must run on Windows with WinFsp.")

    import app.state as state
    from app.vault import Vault
    from gui.main import create_application
    from gui.services.file_service import MountedFileStore
    from gui.services.security_settings import (
        SecuritySettings,
        SecuritySettingsStore,
    )
    from gui.services.vault_registry import VaultRegistry, vault_path_key
    from gui.services.vault_service import UnlockedVault
    from gui.windows.main_window import MainWindow

    temporary = Path(tempfile.mkdtemp(prefix="arx-windows-release-"))
    state_directory = temporary / "state"
    state_directory.mkdir()
    old_state_directory = state.state_directory
    state.state_directory = lambda: state_directory
    app = None
    window = None
    session = None
    helper_started = False
    helper_paths = {}
    old_environment = {}

    try:
        vault_path = temporary / "disposable-vault"
        password = "Windows-release-test-123"
        vault = Vault.create(vault_path, password)
        key = vault.authenticate(password)
        source = temporary / "source.txt"
        source.write_text("before", encoding="utf-8")
        vault.add_file(source, "note.txt", key)
        session = UnlockedVault(vault, key)

        registry = VaultRegistry(temporary / "registry.json")
        registry.add(vault_path)
        settings = SecuritySettingsStore(temporary / "security.json")
        app = create_application(["lexzee-vault-windows-release-test"])
        window = MainWindow(registry=registry, settings_store=settings)
        window.security_settings = SecuritySettings(auto_lock_minutes=0)
        window._sync_auto_lock_timer()
        window._on_vault_unlocked(session)
        window.show()
        app.processEvents()

        if not window._mount_vault(str(vault_path), args.mount):
            raise AssertionError(
                window.vault_manager_page.error_label.text()
                or "Native mount did not start"
            )
        wait_mount_idle(app, window)
        vault_key = vault_path_key(vault_path)
        if vault_key not in window.mounted_vaults:
            raise AssertionError(
                window.vault_manager_page.error_label.text()
                or "Native mount did not become active"
            )

        store = MountedFileStore(args.mount)
        assert bytes(store.read_file("note.txt")) == b"before"

        window._open_file_browser_page(str(vault_path))
        wait_file_idle(app, window)
        page = window.file_browser_page
        if not page._loaded:
            page.open_selected_vault(force=True)
            wait_file_idle(app, window)
        item = select_file(page, "note.txt")
        page.file_list.setCurrentItem(item)
        wait_file_idle(app, window)
        assert page._editor_mode == "text"
        assert page.editor.toPlainText() == "before"

        page.editor.setPlainText("after")
        page.save_button.click()
        wait_file_idle(app, window)
        assert bytes(store.read_file("note.txt")) == b"after"
        assert not page._editor_dirty
        print("Native mounted text read/edit/save: passed")

        if args.handle_helper:
            ready = temporary / "helper.ready"
            release = temporary / "helper.release"
            done = temporary / "helper.done"
            error = temporary / "helper.error"
            helper_paths = {
                READY_ENV: ready,
                RELEASE_ENV: release,
                DONE_ENV: done,
                ERROR_ENV: error,
            }
            for name, path in helper_paths.items():
                old_environment[name] = os.environ.get(name)
                os.environ[name] = str(path)
            helper = str(args.handle_helper.resolve())
            if not window._open_file_externally(
                str(vault_path), "note.txt", helper
            ):
                raise AssertionError(
                    page.error_label.text() or "External helper did not start"
                )
            helper_started = True
            wait_for(
                app,
                lambda: ready.exists() or error.exists(),
                "external helper to open the mounted file",
                timeout=20,
            )
            if error.exists():
                raise AssertionError(error.read_text(encoding="utf-8"))
            if not ready.exists():
                raise AssertionError("External helper did not signal readiness")

            original_key = bytes(session.data_key)
            window._unmount_vault(str(vault_path))
            completed = wait_for(
                app,
                lambda: not window._mount_workers
                and not window._unmount_workers,
                "native unmount attempt",
                timeout=5,
                required=False,
            )
            helper_released = False
            if not completed:
                # Some WinFsp stop paths wait for open handles instead of
                # returning an error.  Release the helper so the harness can
                # inspect the resulting native behavior without hanging.
                print("Native unmount is waiting for the external handle")
                release_helper(app, release, done, error)
                helper_released = True
                wait_mount_idle(app, window)
            if vault_key in window.mounted_vaults:
                assert session.data_key is not None
                assert bytes(session.data_key) == original_key
                print(
                    "External handle kept the mount active; failed-unmount "
                    "key preservation: passed"
                )
                if not helper_released:
                    release_helper(app, release, done, error)
                window._unmount_vault(str(vault_path))
                wait_mount_idle(app, window)
                if vault_key in window.mounted_vaults:
                    raise AssertionError(
                        "Unmount did not succeed after the external handle closed"
                    )
            else:
                # Explicit unmount leaves the vault unlocked.  WinFsp may allow
                # this operation with a handle; the key-clearing invariant is
                # still that no key is cleared while the mount record exists.
                assert session.data_key is not None
                print(
                    "WinFsp unmounted with the external handle; explicit "
                    "unmount preserved the unlocked session"
                )
                if not helper_released:
                    release_helper(app, release, done, error)
            helper_started = False
        else:
            print("External-handle test skipped: no --handle-helper supplied")

        if not window.lock_all_vaults():
            raise AssertionError("Could not lock the disposable vault")
        wait_mount_idle(app, window)
        wait_file_idle(app, window)
        assert session.data_key is None
        print("WINDOWS RELEASE INTEGRATION PASSED")
    finally:
        if helper_started and helper_paths:
            try:
                release_helper(
                    app,
                    helper_paths[RELEASE_ENV],
                    helper_paths[DONE_ENV],
                    helper_paths[ERROR_ENV],
                )
            except Exception as cleanup_error:
                print(f"Helper cleanup warning: {cleanup_error}", file=sys.stderr)
        for name, value in old_environment.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value
        if window is not None:
            window.auto_lock_timer.stop()
            try:
                window.lock_all_vaults()
                wait_mount_idle(app, window)
                wait_file_idle(app, window)
            except Exception as cleanup_error:
                print(f"Vault cleanup warning: {cleanup_error}", file=sys.stderr)
            if (
                not window.mounted_vaults
                and not window.unlocked_sessions
                and not window._mount_workers
                and not window._unmount_workers
                and not window._file_workers
            ):
                window.close()
            else:
                print(
                    f"Cleanup incomplete; inspect {temporary} before removing it",
                    file=sys.stderr,
                )
            window.deleteLater()
            if app is not None:
                app.processEvents()
        state.state_directory = old_state_directory
        if not args.keep_artifacts and (
            window is None
            or (not window.mounted_vaults and not window.unlocked_sessions)
        ):
            shutil.rmtree(temporary, ignore_errors=True)
        else:
            print(f"Artifacts retained at {temporary}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mount", default="V:", help="Unused drive letter")
    parser.add_argument(
        "--handle-helper",
        type=Path,
        help="Compiled tests/handle_helper.cs executable",
    )
    parser.add_argument("--keep-artifacts", action="store_true")
    args = parser.parse_args()
    try:
        run(args)
    except Exception as exc:
        print(f"WINDOWS RELEASE INTEGRATION FAILED: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
