"""Headless Qt regression tests for the GUI foundation and registry dashboard."""
import os
import shutil
import threading
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

try:
    from PySide6.QtWidgets import QApplication, QLabel, QMessageBox, QPushButton
except ImportError as exc:  # pragma: no cover - depends on the host Qt runtime
    pytest.skip(f"Qt runtime is unavailable: {exc}", allow_module_level=True)

from gui.main import create_application
from app.state import StateError
from app.vault import Vault, VaultError
from gui.resources import load_stylesheet
from gui.services.security_settings import SecuritySettings, SecuritySettingsStore
from gui.services.vault_registry import VaultRegistry
from gui.windows.create_vault import CreateVaultPage, validate_password
from gui.windows.main_window import MainWindow


def make_vault(path: Path) -> Path:
    path.mkdir(parents=True)
    (path / "objects").mkdir()
    for name in ("vault.key", "vault.id", "metadata.enc"):
        (path / name).write_bytes(b"test-fixture")
    return path


@pytest.fixture(scope="module")
def application():
    app = QApplication.instance() or QApplication([])
    app.setStyleSheet(load_stylesheet())
    yield app
    app.processEvents()


@pytest.fixture(autouse=True)
def isolate_security_settings(monkeypatch, tmp_path):
    """Keep every GUI test away from the real user configuration directory."""
    monkeypatch.setattr(
        "gui.services.security_settings.default_security_settings_path",
        lambda: tmp_path / "security.json",
    )


def close_window(window) -> None:
    window.close()
    window.deleteLater()


def wait_for_creation(application, page) -> None:
    deadline = time.monotonic() + 5
    while page.is_creating() and time.monotonic() < deadline:
        application.processEvents()
        time.sleep(0.01)
    application.processEvents()
    assert not page.is_creating(), "Creation worker did not finish"


def wait_for_authentication(application, page) -> None:
    deadline = time.monotonic() + 5
    while page.is_authenticating() and time.monotonic() < deadline:
        application.processEvents()
        time.sleep(0.01)
    application.processEvents()
    assert not page.is_authenticating(), "Authentication worker did not finish"


def wait_for_mount_idle(application, window) -> None:
    deadline = time.monotonic() + 5
    while (
        window._mount_workers or window._unmount_workers
    ) and time.monotonic() < deadline:
        application.processEvents()
        time.sleep(0.01)
    application.processEvents()
    assert not window._mount_workers, "Mount worker did not finish"
    assert not window._unmount_workers, "Unmount worker did not finish"


def wait_for_file_idle(application, window) -> None:
    deadline = time.monotonic() + 5
    while window._file_workers and time.monotonic() < deadline:
        application.processEvents()
        time.sleep(0.01)
    application.processEvents()
    assert not window._file_workers, "File operation did not finish"


def test_application_bootstrap_loads_dark_theme(application):
    app = create_application(["lexzee-vault-test"])

    assert app is application
    assert app.applicationName() == "LEXZEE VAULT"
    assert app.styleSheet() == load_stylesheet()
    assert "#0b1220" in app.styleSheet()
    assert (Path(__file__).parents[1] / "gui/resources/icons/arx.svg").is_file()


def test_dashboard_starts_with_empty_state_and_sidebar(application, tmp_path):
    window = MainWindow(registry=VaultRegistry(tmp_path / "registry.json"))
    try:
        assert window.current_page_key == "dashboard"
        assert window.page_stack.currentWidget() is window.dashboard
        assert window.sidebar.count() == 6
        labels = [label.text() for label in window.dashboard.findChildren(QLabel)]
        assert "No vaults registered yet" in labels
        assert "0" in labels
        assert "WinFsp" in labels
        window_labels = [
            label.text() for label in window.findChildren(QLabel)
        ]
        assert "GUI FOUNDATION" not in window_labels
        assert "Core engine unchanged" not in window_labels
    finally:
        close_window(window)


def test_sidebar_and_dashboard_actions_navigate_without_vault_operations(
    application, tmp_path
):
    window = MainWindow(registry=VaultRegistry(tmp_path / "registry.json"))
    try:
        window.dashboard.create_button.click()
        application.processEvents()
        assert window.current_page_key == "create"
        assert window.sidebar.currentRow() == 1

        window.navigate_to("dashboard")
        window.dashboard.unlock_button.click()
        application.processEvents()
        assert window.current_page_key == "unlock"
        assert window.sidebar.currentRow() == 2

        window.navigate_to("settings")
        assert window.current_page_key == "settings"
        window.navigate_to("dashboard")
        assert window.current_page_key == "dashboard"
        window.sidebar.setCurrentRow(4)
        application.processEvents()
        assert window.current_page_key == "browser"
    finally:
        close_window(window)


def test_dashboard_displays_and_updates_registered_vault(application, tmp_path):
    vault = make_vault(tmp_path / "Personal Vault")
    registry = VaultRegistry(tmp_path / "registry.json")
    registry.add(vault)
    window = MainWindow(registry=registry)
    try:
        assert window.dashboard.vault_list.count() == 1
        assert window.dashboard.vault_count_value.text() == "1"
        labels = [
            label.text()
            for label in window.dashboard.findChildren(QLabel)
        ]
        assert "Personal Vault" in labels
        assert "Ready" in labels

        shutil.rmtree(vault)
        window.refresh_dashboard()
        labels = [
            label.text()
            for label in window.dashboard.findChildren(QLabel)
        ]
        assert "Missing" in labels

        registry.remove(vault)
        window.refresh_dashboard()
        assert window.dashboard.vault_list.count() == 0
        assert window.dashboard.vault_count_value.text() == "0"
    finally:
        close_window(window)


def test_add_vault_button_registers_selected_folder(
    application, tmp_path, monkeypatch
):
    vault = make_vault(tmp_path / "Selected Vault")
    registry = VaultRegistry(tmp_path / "registry.json")
    window = MainWindow(registry=registry)
    monkeypatch.setattr(
        "gui.windows.main_window.QFileDialog.getExistingDirectory",
        lambda *args, **kwargs: str(vault),
    )
    try:
        window.dashboard.add_button.click()
        application.processEvents()
        assert len(registry.entries()) == 1
        assert window.dashboard.vault_list.count() == 1
    finally:
        close_window(window)


def test_remove_vault_button_unregisters_without_deleting_files(
    application, tmp_path, monkeypatch
):
    vault = make_vault(tmp_path / "Keep Files Vault")
    registry = VaultRegistry(tmp_path / "registry.json")
    registry.add(vault)
    window = MainWindow(registry=registry)
    monkeypatch.setattr(
        "gui.windows.main_window.QMessageBox.question",
        lambda *args, **kwargs: QMessageBox.StandardButton.Yes,
    )
    try:
        item = window.dashboard.vault_list.item(0)
        card = window.dashboard.vault_list.itemWidget(item)
        remove_button = card.findChild(QPushButton, "dangerButton")
        assert remove_button is not None
        remove_button.click()
        application.processEvents()
        assert registry.entries() == []
        assert vault.is_dir()
        assert (vault / "vault.key").is_file()
        assert window.dashboard.vault_list.count() == 0
    finally:
        close_window(window)


def test_password_validation_rules():
    assert any("12 characters" in error for error in validate_password("short", "short"))
    assert any(
        "letter and one number" in error
        for error in validate_password("longpassword", "longpassword")
    )
    assert "Passwords do not match." in validate_password(
        "Strongpass123", "Differentpass123"
    )
    assert validate_password("Strongpass123", "Strongpass123") == []


def test_create_form_rejects_invalid_input_without_starting_worker(
    application, tmp_path
):
    registry = VaultRegistry(tmp_path / "registry.json")
    page = CreateVaultPage(registry=registry)
    try:
        page.destination_input.setText(str(tmp_path / "new-vault"))
        page.password_input.setText("short")
        page.confirmation_input.setText("different")
        page.create_button.click()
        application.processEvents()
        assert not page.is_creating()
        assert not page.error_label.isHidden()
        assert "Password" in page.error_label.text()
        assert registry.entries() == []
    finally:
        close_window(page)


def test_create_worker_runs_in_background_and_registers_vault(
    application, tmp_path, monkeypatch
):
    vault_path = tmp_path / "Created Vault"
    registry = VaultRegistry(tmp_path / "registry.json")
    page = CreateVaultPage(registry=registry)
    created_threads = []

    def fake_create(cls, path, password):
        created_threads.append(threading.get_ident())
        path.mkdir(parents=True)
        (path / "objects").mkdir()
        for name in ("vault.key", "vault.id", "metadata.enc"):
            (path / name).write_bytes(b"test-fixture")
        return Vault(path)

    monkeypatch.setattr(Vault, "create", classmethod(fake_create))
    page.destination_input.setText(str(vault_path))
    page.password_input.setText("Strongpass123")
    page.confirmation_input.setText("Strongpass123")
    try:
        page.create_button.click()
        wait_for_creation(application, page)
        assert created_threads
        assert created_threads[0] != threading.get_ident()
        assert not page.success_panel.isHidden()
        assert page.password_input.text() == ""
        assert page.confirmation_input.text() == ""
        assert len(registry.entries()) == 1
        assert registry.entries()[0].status == "ready"
        assert "Strongpass123" not in (tmp_path / "registry.json").read_text()
    finally:
        close_window(page)


def test_create_worker_error_is_shown_and_allows_retry(
    application, tmp_path, monkeypatch
):
    registry = VaultRegistry(tmp_path / "registry.json")
    page = CreateVaultPage(registry=registry)

    def fake_create(cls, path, password):
        raise RuntimeError("creation failed")

    monkeypatch.setattr(Vault, "create", classmethod(fake_create))
    page.destination_input.setText(str(tmp_path / "failed-vault"))
    page.password_input.setText("Strongpass123")
    page.confirmation_input.setText("Strongpass123")
    try:
        page.create_button.click()
        wait_for_creation(application, page)
        assert "creation failed" in page.error_label.text()
        assert page.create_button.isEnabled()
        assert not page.is_creating()
        assert registry.entries() == []
    finally:
        close_window(page)


def test_unlock_authenticates_in_background_and_lock_clears_key(
    application, tmp_path, monkeypatch
):
    vault = make_vault(tmp_path / "Unlock Vault")
    registry = VaultRegistry(tmp_path / "registry.json")
    registry.add(vault)
    window = MainWindow(registry=registry)
    authenticated_threads = []

    def fake_authenticate(cls, password):
        authenticated_threads.append(threading.get_ident())
        assert password == "correct-password"
        return b"k" * 32

    monkeypatch.setattr(Vault, "authenticate", classmethod(fake_authenticate))
    try:
        window.navigate_to("unlock")
        page = window.unlock_vault_page
        assert page.vault_combo.count() == 1
        page.password_input.setText("correct-password")
        page.unlock_button.click()
        # Handoff clears the field synchronously, before the worker finishes.
        assert page.password_input.text() == ""
        wait_for_authentication(application, page)

        assert authenticated_threads
        assert authenticated_threads[0] != threading.get_ident()
        assert len(window.unlocked_sessions) == 1
        session = next(iter(window.unlocked_sessions.values()))
        key = session.data_key
        assert bytes(key) == b"k" * 32
        assert page.password_input.text() == ""
        labels = [
            label.text() for label in window.dashboard.findChildren(QLabel)
        ]
        assert "Unlocked" in labels

        item = window.dashboard.vault_list.item(0)
        card = window.dashboard.vault_list.itemWidget(item)
        card.lock_button.click()
        application.processEvents()
        assert key == b"\0" * 32
        assert not window.unlocked_sessions
    finally:
        if window.unlocked_sessions:
            window.lock_all_vaults()
        close_window(window)


def test_unlock_error_uses_engine_message_without_password(
    application, tmp_path, monkeypatch
):
    vault = make_vault(tmp_path / "Failed Unlock Vault")
    registry = VaultRegistry(tmp_path / "registry.json")
    registry.add(vault)
    window = MainWindow(registry=registry)

    def fake_authenticate(cls, password):
        raise VaultError("Authentication failed. 4 attempt(s) remaining.")

    monkeypatch.setattr(Vault, "authenticate", classmethod(fake_authenticate))
    try:
        window.navigate_to("unlock")
        page = window.unlock_vault_page
        page.password_input.setText("wrong-password")
        page.unlock_button.click()
        wait_for_authentication(application, page)
        assert "4 attempt(s) remaining" in page.error_label.text()
        assert "wrong-password" not in page.error_label.text()
        assert page.password_input.text() == ""
        assert not window.unlocked_sessions
        assert page.unlock_button.isEnabled()
    finally:
        close_window(window)


def test_unlock_handles_state_error_from_real_engine_authentication(
    application, tmp_path, monkeypatch
):
    vault = make_vault(tmp_path / "State Error Vault")
    registry = VaultRegistry(tmp_path / "registry.json")
    registry.add(vault)
    window = MainWindow(registry=registry)

    def fail_state_initialisation():
        raise StateError("DPAPI is unavailable")

    # Let the real Vault.authenticate() run; its secret initialisation can
    # raise StateError before the engine's counter-read error wrapper.
    monkeypatch.setattr(
        "app.vault.initialise_secret", fail_state_initialisation
    )
    try:
        window.navigate_to("unlock")
        page = window.unlock_vault_page
        page.password_input.setText("state-error-password")
        page.unlock_button.click()
        assert page.password_input.text() == ""
        wait_for_authentication(application, page)
        assert page.error_label.text() == "DPAPI is unavailable"
        assert "state-error-password" not in page.error_label.text()
        assert not window.unlocked_sessions
        assert page.unlock_button.isEnabled()
    finally:
        close_window(window)


def test_multiple_vault_sessions_can_be_viewed_and_locked_independently(
    application, tmp_path, monkeypatch
):
    first_vault = make_vault(tmp_path / "First Vault")
    second_vault = make_vault(tmp_path / "Second Vault")
    registry = VaultRegistry(tmp_path / "registry.json")
    registry.add(first_vault)
    registry.add(second_vault)
    window = MainWindow(registry=registry)

    def fake_authenticate(cls, password):
        return b"a" * 32 if password == "first-password" else b"b" * 32

    monkeypatch.setattr(Vault, "authenticate", classmethod(fake_authenticate))
    try:
        window.navigate_to("unlock")
        page = window.unlock_vault_page
        page.select_vault(first_vault)
        page.password_input.setText("first-password")
        page.unlock_button.click()
        wait_for_authentication(application, page)
        first_session = next(iter(window.unlocked_sessions.values()))
        first_key = first_session.data_key

        window.navigate_to("dashboard")
        second_item = window.dashboard.vault_list.item(1)
        second_card = window.dashboard.vault_list.itemWidget(second_item)
        second_card.unlock_button.click()
        application.processEvents()
        assert window.current_page_key == "unlock"
        assert page.vault_combo.currentData() == str(second_vault)
        page.password_input.setText("second-password")
        page.unlock_button.click()
        wait_for_authentication(application, page)
        assert len(window.unlocked_sessions) == 2
        second_session = next(
            session
            for session in window.unlocked_sessions.values()
            if session is not first_session
        )
        second_key = second_session.data_key

        assert page.select_vault(first_vault)
        application.processEvents()
        assert page.unlocked_session is first_session
        page.lock_button.click()
        application.processEvents()
        assert first_key == b"\0" * 32
        assert second_key == b"b" * 32
        assert len(window.unlocked_sessions) == 1
        assert next(iter(window.unlocked_sessions.values())) is second_session
    finally:
        window.lock_all_vaults()
        close_window(window)


def test_close_prompts_to_lock_all_unlocked_vaults(
    application, tmp_path, monkeypatch
):
    vault = make_vault(tmp_path / "Shutdown Vault")
    registry = VaultRegistry(tmp_path / "registry.json")
    registry.add(vault)
    window = MainWindow(registry=registry)
    monkeypatch.setattr(
        Vault, "authenticate", classmethod(lambda cls, password: b"s" * 32)
    )
    try:
        window.navigate_to("unlock")
        page = window.unlock_vault_page
        page.password_input.setText("shutdown-password")
        page.unlock_button.click()
        wait_for_authentication(application, page)
        session = next(iter(window.unlocked_sessions.values()))
        key = session.data_key

        monkeypatch.setattr(
            QMessageBox,
            "question",
            lambda *args, **kwargs: QMessageBox.StandardButton.Cancel,
        )
        window.close()
        application.processEvents()
        assert len(window.unlocked_sessions) == 1
        assert key == b"s" * 32

        monkeypatch.setattr(
            QMessageBox,
            "question",
            lambda *args, **kwargs: QMessageBox.StandardButton.Yes,
        )
        window.close()
        application.processEvents()
        assert not window.unlocked_sessions
        assert key == b"\0" * 32
    finally:
        window.lock_all_vaults()
        close_window(window)


def _enable_fake_mounting(monkeypatch) -> None:
    monkeypatch.setattr(
        "gui.windows.main_window.mount_supported", lambda: True
    )
    monkeypatch.setattr(
        "gui.windows.vault_manager.mount_supported", lambda: True
    )
    monkeypatch.setattr(
        "gui.workers.mount_worker.mount_supported", lambda: True
    )


def _unlocked_window(
    application,
    tmp_path,
    monkeypatch,
    name="Mount Vault",
    file_store_factory=None,
):
    vault = make_vault(tmp_path / name)
    registry = VaultRegistry(tmp_path / "registry.json")
    registry.add(vault)
    window = MainWindow(
        registry=registry,
        file_store_factory=file_store_factory,
    )
    key = b"k" * 32
    monkeypatch.setattr(
        Vault, "authenticate", classmethod(lambda cls, password: key)
    )
    window.navigate_to("unlock")
    page = window.unlock_vault_page
    page.password_input.setText("mount-password")
    page.unlock_button.click()
    wait_for_authentication(application, page)
    session = next(iter(window.unlocked_sessions.values()))
    return window, vault, session, key


class _FakeFileSystem:
    def __init__(self):
        self.stop_calls = 0
        self.stopped = False
        self.stop_gate = None
        self.stop_error = None

    def stop(self):
        self.stop_calls += 1
        if self.stop_gate is not None:
            self.stop_gate.wait(5)
        if self.stop_error is not None:
            raise self.stop_error
        self.stopped = True


def _fake_mount(monkeypatch, filesystem, calls):
    def fake_mount(vault, data_key, mountpoint):
        calls.append((threading.get_ident(), data_key, mountpoint))
        return filesystem

    monkeypatch.setattr("gui.workers.mount_worker.mount_vault", fake_mount)


def test_mount_and_unmount_use_background_worker_and_keep_session(
    application, tmp_path, monkeypatch
):
    _enable_fake_mounting(monkeypatch)
    window, vault, session, key = _unlocked_window(
        application, tmp_path, monkeypatch
    )
    filesystem = _FakeFileSystem()
    calls = []
    _fake_mount(monkeypatch, filesystem, calls)
    try:
        window.navigate_to("manager")
        page = window.vault_manager_page
        page.mountpoint_input.setText("not-a-drive")
        page.mount_button.click()
        assert not window._mount_workers
        assert "drive letter" in page.error_label.text()

        page.mountpoint_input.setText("v:")
        page.mount_button.click()
        wait_for_mount_idle(application, window)
        assert len(calls) == 1
        thread_id, data_key, mountpoint = calls[0]
        assert thread_id != threading.get_ident()
        assert data_key == key
        assert mountpoint == "V:"
        assert len(window.mounted_vaults) == 1
        assert not filesystem.stopped
        assert bytes(session.data_key) == key
        labels = [
            label.text()
            for label in window.dashboard.findChildren(QLabel)
        ]
        assert "Mounted" in labels
        assert "1 mounted" in labels

        page.unmount_button.click()
        wait_for_mount_idle(application, window)
        assert filesystem.stopped
        assert not window.mounted_vaults
        assert window.unlocked_sessions
        assert bytes(session.data_key) == key
    finally:
        window.lock_all_vaults()
        close_window(window)


def test_lock_unmounts_before_zeroizing_key(
    application, tmp_path, monkeypatch
):
    _enable_fake_mounting(monkeypatch)
    window, vault, session, key = _unlocked_window(
        application, tmp_path, monkeypatch, "Lock Mounted Vault"
    )
    filesystem = _FakeFileSystem()
    calls = []
    _fake_mount(monkeypatch, filesystem, calls)
    stop_gate = threading.Event()
    filesystem.stop_gate = stop_gate
    try:
        assert window._mount_vault(str(vault), "V:")
        wait_for_mount_idle(application, window)
        assert window._lock_vault(str(vault))
        deadline = time.monotonic() + 5
        while filesystem.stop_calls == 0 and time.monotonic() < deadline:
            application.processEvents()
            time.sleep(0.01)
        assert filesystem.stop_calls == 1
        # The key must remain available until stop() has completed.
        assert bytes(session.data_key) == key
        assert window.unlocked_sessions
        stop_gate.set()
        wait_for_mount_idle(application, window)
        assert filesystem.stopped
        assert not window.mounted_vaults
        assert not window.unlocked_sessions
        assert session.data_key is None
    finally:
        stop_gate.set()
        window.lock_all_vaults()
        close_window(window)


def test_shutdown_cancel_preserves_mount_and_yes_unmounts_first(
    application, tmp_path, monkeypatch
):
    _enable_fake_mounting(monkeypatch)
    window, vault, session, key = _unlocked_window(
        application, tmp_path, monkeypatch, "Shutdown Mounted Vault"
    )
    filesystem = _FakeFileSystem()
    calls = []
    _fake_mount(monkeypatch, filesystem, calls)
    stop_gate = threading.Event()
    filesystem.stop_gate = stop_gate
    try:
        assert window._mount_vault(str(vault), "V:")
        wait_for_mount_idle(application, window)
        mounted_key = session.data_key

        monkeypatch.setattr(
            QMessageBox,
            "question",
            lambda *args, **kwargs: QMessageBox.StandardButton.Cancel,
        )
        window.close()
        application.processEvents()
        assert not filesystem.stopped
        assert window.mounted_vaults
        assert bytes(mounted_key) == key

        monkeypatch.setattr(
            QMessageBox,
            "question",
            lambda *args, **kwargs: QMessageBox.StandardButton.Yes,
        )
        window.close()
        deadline = time.monotonic() + 5
        while filesystem.stop_calls == 0 and time.monotonic() < deadline:
            application.processEvents()
            time.sleep(0.01)
        assert filesystem.stop_calls == 1
        assert bytes(mounted_key) == key
        stop_gate.set()
        wait_for_mount_idle(application, window)
        application.processEvents()
        assert filesystem.stopped
        assert not window.mounted_vaults
        assert not window.unlocked_sessions
        assert mounted_key == b"\0" * 32
    finally:
        stop_gate.set()
        window.lock_all_vaults()
        close_window(window)


def test_unmount_failure_preserves_session_and_allows_retry(
    application, tmp_path, monkeypatch
):
    _enable_fake_mounting(monkeypatch)
    window, vault, session, key = _unlocked_window(
        application, tmp_path, monkeypatch, "Failed Unmount Vault"
    )
    filesystem = _FakeFileSystem()
    filesystem.stop_error = RuntimeError("stop failed")
    calls = []
    _fake_mount(monkeypatch, filesystem, calls)
    try:
        assert window._mount_vault(str(vault), "V:")
        wait_for_mount_idle(application, window)
        assert window._lock_vault(str(vault))
        wait_for_mount_idle(application, window)
        assert "stop failed" in window.vault_manager_page.error_label.text()
        assert window.mounted_vaults
        assert window.unlocked_sessions
        assert bytes(session.data_key) == key

        filesystem.stop_error = None
        assert window._lock_vault(str(vault))
        wait_for_mount_idle(application, window)
        assert filesystem.stopped
        assert not window.mounted_vaults
        assert not window.unlocked_sessions
        assert session.data_key is None
    finally:
        window.lock_all_vaults()
        close_window(window)


def test_multiple_mounts_have_independent_drive_assignments(
    application, tmp_path, monkeypatch
):
    _enable_fake_mounting(monkeypatch)
    window, first_vault, first_session, _key = _unlocked_window(
        application, tmp_path, monkeypatch, "First Mount"
    )
    from gui.services.vault_registry import vault_path_key
    from gui.services.vault_service import UnlockedVault

    second_vault = make_vault(tmp_path / "Second Mount")
    window.registry.add(second_vault)
    second_session = UnlockedVault(Vault(second_vault), b"w" * 32)
    second_key = second_session.data_key
    window.unlocked_sessions[vault_path_key(second_vault)] = second_session
    window._refresh_mount_state()
    filesystems = []

    def fake_mount(_vault, _data_key, _mountpoint):
        filesystem = _FakeFileSystem()
        filesystems.append(filesystem)
        return filesystem

    monkeypatch.setattr("gui.workers.mount_worker.mount_vault", fake_mount)
    try:
        assert window._mount_vault(str(first_vault), "V:")
        wait_for_mount_idle(application, window)
        assert not window._mount_vault(str(second_vault), "V:")
        assert len(window.mounted_vaults) == 1
        assert window._mount_vault(str(second_vault), "W:")
        wait_for_mount_idle(application, window)
        assert len(window.mounted_vaults) == 2
        assert len(filesystems) == 2

        assert window.lock_all_vaults()
        wait_for_mount_idle(application, window)
        assert all(filesystem.stopped for filesystem in filesystems)
        assert not window.mounted_vaults
        assert not window.unlocked_sessions
        assert first_session.data_key is None
        assert second_key == b"\0" * 32
    finally:
        window.lock_all_vaults()
        wait_for_mount_idle(application, window)
        close_window(window)


def test_mount_worker_rejects_non_windows_without_loading_engine(
    application, tmp_path, monkeypatch
):
    from gui.services.vault_service import UnlockedVault
    from gui.workers.mount_worker import MountVaultWorker

    vault = make_vault(tmp_path / "Unsupported Mount")
    session = UnlockedVault(Vault(vault), b"k" * 32)
    monkeypatch.setattr(
        "gui.workers.mount_worker.mount_supported", lambda: False
    )
    worker = MountVaultWorker(session, "V:")
    worker.run()
    assert worker.error == "Mounting is only available on Windows."
    assert worker.filesystem is None
    assert bytes(session.data_key) == b"k" * 32
    session.clear()


def test_security_preferences_are_saved_and_reloaded(
    application, tmp_path
):
    registry = VaultRegistry(tmp_path / "registry.json")
    store = SecuritySettingsStore(tmp_path / "security.json")
    window = MainWindow(registry=registry, settings_store=store)
    reloaded = None
    try:
        assert window.security_settings == SecuritySettings()
        window.navigate_to("settings")
        page = window.settings_page
        assert page.auto_lock_combo.currentData() == 5
        assert page.unmount_mounted_checkbox.isChecked()
        page.auto_lock_combo.setCurrentIndex(
            page.auto_lock_combo.findData(15)
        )
        page.unmount_mounted_checkbox.setChecked(False)
        page.save_button.click()
        application.processEvents()

        expected = SecuritySettings(
            auto_lock_minutes=15,
            unmount_mounted_on_auto_lock=False,
        )
        assert store.load() == expected
        assert page.status_label.text() == "Security preferences saved."
        raw = store.storage_path.read_text(encoding="utf-8")
        assert "auto_lock_minutes" in raw
        assert "password" not in raw.lower()
        assert "data_key" not in raw.lower()

        reloaded = MainWindow(registry=registry, settings_store=store)
        assert reloaded.security_settings == expected
        assert reloaded.settings_page.auto_lock_combo.currentData() == 15
        assert not reloaded.settings_page.unmount_mounted_checkbox.isChecked()
    finally:
        if reloaded is not None:
            close_window(reloaded)
        close_window(window)


def test_auto_lock_timer_clears_unmounted_sessions(
    application, tmp_path, monkeypatch
):
    window, _vault, session, key = _unlocked_window(
        application, tmp_path, monkeypatch, "Auto Lock Vault"
    )
    key = session.data_key
    try:
        assert window.auto_lock_timer.isActive()
        assert window.auto_lock_timer.interval() == 5 * 60 * 1000
        window.note_user_activity()
        assert window.auto_lock_timer.isActive()

        window.auto_lock_timer.timeout.emit()
        application.processEvents()
        assert not window.unlocked_sessions
        assert key == b"\0" * 32
        assert session.data_key is None
        assert not window.auto_lock_timer.isActive()
    finally:
        window.lock_all_vaults()
        close_window(window)


def test_auto_lock_unmounts_before_zeroizing_key(
    application, tmp_path, monkeypatch
):
    _enable_fake_mounting(monkeypatch)
    window, vault, session, key = _unlocked_window(
        application, tmp_path, monkeypatch, "Auto Lock Mounted Vault"
    )
    key = session.data_key
    filesystem = _FakeFileSystem()
    calls = []
    _fake_mount(monkeypatch, filesystem, calls)
    stop_gate = threading.Event()
    filesystem.stop_gate = stop_gate
    try:
        assert window._mount_vault(str(vault), "V:")
        wait_for_mount_idle(application, window)
        assert window.mounted_vaults

        window.auto_lock_timer.timeout.emit()
        deadline = time.monotonic() + 5
        while filesystem.stop_calls == 0 and time.monotonic() < deadline:
            application.processEvents()
            time.sleep(0.01)
        assert filesystem.stop_calls == 1
        assert bytes(session.data_key) == key
        assert window.unlocked_sessions
        assert window.mounted_vaults

        stop_gate.set()
        wait_for_mount_idle(application, window)
        application.processEvents()
        assert filesystem.stopped
        assert not window.mounted_vaults
        assert not window.unlocked_sessions
        assert key == b"\0" * 32
    finally:
        stop_gate.set()
        window.lock_all_vaults()
        wait_for_mount_idle(application, window)
        close_window(window)


def test_auto_lock_can_leave_mounted_vaults_unlocked(
    application, tmp_path, monkeypatch
):
    _enable_fake_mounting(monkeypatch)
    window, vault, session, key = _unlocked_window(
        application, tmp_path, monkeypatch, "Skip Mounted Auto Lock"
    )
    window.security_settings = SecuritySettings(
        auto_lock_minutes=5,
        unmount_mounted_on_auto_lock=False,
    )
    filesystem = _FakeFileSystem()
    calls = []
    _fake_mount(monkeypatch, filesystem, calls)
    try:
        assert window._mount_vault(str(vault), "V:")
        wait_for_mount_idle(application, window)
        window.auto_lock_timer.timeout.emit()
        application.processEvents()
        assert window.mounted_vaults
        assert window.unlocked_sessions
        assert bytes(session.data_key) == key
        assert not filesystem.stopped
    finally:
        window.security_settings = SecuritySettings()
        window.lock_all_vaults()
        wait_for_mount_idle(application, window)
        close_window(window)


def test_auto_lock_waits_for_inflight_mount(
    application, tmp_path, monkeypatch
):
    _enable_fake_mounting(monkeypatch)
    window, vault, session, key = _unlocked_window(
        application, tmp_path, monkeypatch, "Deferred Auto Lock"
    )
    key = session.data_key
    filesystem = _FakeFileSystem()
    mount_started = threading.Event()
    mount_gate = threading.Event()

    def blocked_mount(_vault, _data_key, _mountpoint):
        mount_started.set()
        assert mount_gate.wait(5)
        return filesystem

    monkeypatch.setattr("gui.workers.mount_worker.mount_vault", blocked_mount)
    try:
        assert window._mount_vault(str(vault), "V:")
        deadline = time.monotonic() + 5
        while not mount_started.is_set() and time.monotonic() < deadline:
            application.processEvents()
            time.sleep(0.01)
        assert mount_started.is_set()
        window.auto_lock_timer.timeout.emit()
        application.processEvents()
        assert window._auto_lock_pending
        assert bytes(session.data_key) == key

        mount_gate.set()
        wait_for_mount_idle(application, window)
        application.processEvents()
        assert filesystem.stopped
        assert not window.mounted_vaults
        assert not window.unlocked_sessions
        assert key == b"\0" * 32
    finally:
        mount_gate.set()
        window.lock_all_vaults()
        wait_for_mount_idle(application, window)
        close_window(window)


def test_disabling_auto_lock_cancels_pending_timeout(
    application, tmp_path, monkeypatch
):
    window, _vault, _session, _key = _unlocked_window(
        application, tmp_path, monkeypatch, "Disabled Auto Lock"
    )
    try:
        window._auto_lock_pending = True
        window.auto_lock_timer.start(1000)
        window.navigate_to("settings")
        page = window.settings_page
        page.auto_lock_combo.setCurrentIndex(
            page.auto_lock_combo.findData(0)
        )
        page.save_button.click()
        application.processEvents()
        assert window.security_settings.auto_lock_minutes == 0
        assert not window._auto_lock_pending
        assert not window.auto_lock_timer.isActive()
        window.auto_lock_timer.timeout.emit()
        assert window.unlocked_sessions
    finally:
        window.lock_all_vaults()
        close_window(window)


def test_failed_auto_lock_unmount_preserves_session_without_retry(
    application, tmp_path, monkeypatch
):
    _enable_fake_mounting(monkeypatch)
    window, vault, session, key = _unlocked_window(
        application, tmp_path, monkeypatch, "Failed Auto Lock"
    )
    key = session.data_key
    filesystem = _FakeFileSystem()
    filesystem.stop_error = RuntimeError("auto unmount failed")
    calls = []
    _fake_mount(monkeypatch, filesystem, calls)
    try:
        assert window._mount_vault(str(vault), "V:")
        wait_for_mount_idle(application, window)
        window.auto_lock_timer.timeout.emit()
        wait_for_mount_idle(application, window)
        application.processEvents()
        assert filesystem.stop_calls == 1
        assert window.mounted_vaults
        assert window.unlocked_sessions
        assert bytes(session.data_key) == key
        assert not window._auto_lock_pending
    finally:
        filesystem.stop_error = None
        window.lock_all_vaults()
        wait_for_mount_idle(application, window)
        close_window(window)


def test_file_browser_supports_browse_edit_rename_and_delete(
    application, tmp_path, monkeypatch
):
    from PySide6.QtCore import Qt

    from gui.services.file_service import MountedFileStore

    _enable_fake_mounting(monkeypatch)
    mounted_root = tmp_path / "mounted-files"
    (mounted_root / "docs").mkdir(parents=True)
    (mounted_root / "docs" / "note.txt").write_text("before", encoding="utf-8")
    (mounted_root / "root.bin").write_bytes(b"\x00\xff")
    list_threads = []

    class RecordingStore(MountedFileStore):
        def list_directory(self, path=""):
            list_threads.append(threading.get_ident())
            return super().list_directory(path)

    factory = lambda mount: RecordingStore(mount.mountpoint, root=mounted_root)
    window, vault, _session, _key = _unlocked_window(
        application,
        tmp_path,
        monkeypatch,
        "File Browser Vault",
        file_store_factory=factory,
    )
    filesystem = _FakeFileSystem()
    calls = []
    _fake_mount(monkeypatch, filesystem, calls)
    try:
        assert window._mount_vault(str(vault), "V:")
        wait_for_mount_idle(application, window)
        window._open_file_browser_page(str(vault))
        wait_for_file_idle(application, window)
        page = window.file_browser_page
        assert window.current_page_key == "browser"
        assert page.file_list.count() == 2
        assert list_threads
        assert list_threads[0] != threading.get_ident()

        binary_item = next(
            page.file_list.item(index)
            for index in range(page.file_list.count())
            if page.file_list.item(index).data(Qt.ItemDataRole.UserRole).name
            == "root.bin"
        )
        page.file_list.setCurrentItem(binary_item)
        wait_for_file_idle(application, window)
        assert page._editor_mode == "hex"
        page.editor.setPlainText("01 02")
        page.save_button.click()
        wait_for_file_idle(application, window)
        assert (mounted_root / "root.bin").read_bytes() == b"\x01\x02"
        page.editor_format.setCurrentText("Plain text")
        assert page._editor_mode == "hex"
        assert "not valid plain text" in page.error_label.text()
        page.clear_error()

        docs_item = next(
            page.file_list.item(index)
            for index in range(page.file_list.count())
            if page.file_list.item(index).data(Qt.ItemDataRole.UserRole).name
            == "docs"
        )
        page._entry_double_clicked(docs_item)
        wait_for_file_idle(application, window)
        assert page.current_path == "docs"
        note_item = next(
            page.file_list.item(index)
            for index in range(page.file_list.count())
            if page.file_list.item(index).data(Qt.ItemDataRole.UserRole).name
            == "note.txt"
        )
        page.file_list.setCurrentItem(note_item)
        wait_for_file_idle(application, window)
        assert page.editor.toPlainText() == "before"
        assert page._editor_mode == "text"
        assert page.editor_format.currentText() == "Plain text"
        page.editor_format.setCurrentText("Hex")
        assert page._editor_mode == "hex"
        page.editor_format.setCurrentText("Plain text")
        assert page.editor.toPlainText() == "before"

        opened_urls = []
        monkeypatch.setattr(
            "gui.windows.main_window.QDesktopServices.openUrl",
            lambda url: opened_urls.append(url) or True,
        )
        page.open_external_button.click()
        assert len(opened_urls) == 1
        assert opened_urls[0].isLocalFile()
        assert opened_urls[0].toLocalFile().endswith("note.txt")

        launches = []
        monkeypatch.setattr(
            "gui.windows.file_browser.QFileDialog.getOpenFileName",
            lambda *args, **kwargs: ("notepad.exe", ""),
        )
        monkeypatch.setattr(
            "gui.windows.main_window.QProcess.startDetached",
            lambda program, args: launches.append((program, args))
            or (True, 123),
        )
        page.open_with_button.click()
        assert len(launches) == 1
        assert launches[0][0] == "notepad.exe"
        assert launches[0][1][0].endswith("note.txt")

        page.editor.setPlainText("after")
        page.open_external_button.click()
        assert "Save your changes" in page.error_label.text()
        assert len(opened_urls) == 1
        page.clear_error()
        page.save_button.click()
        wait_for_file_idle(application, window)
        assert (mounted_root / "docs" / "note.txt").read_text(
            encoding="utf-8"
        ) == "after"
        assert page.status_label.text() == "File saved."

        monkeypatch.setattr(
            "gui.windows.file_browser.QInputDialog.getText",
            lambda *args, **kwargs: ("renamed.txt", True),
        )
        page.rename_button.click()
        wait_for_file_idle(application, window)
        assert not (mounted_root / "docs" / "note.txt").exists()
        assert (mounted_root / "docs" / "renamed.txt").read_text(
            encoding="utf-8"
        ) == "after"

        renamed_item = next(
            page.file_list.item(index)
            for index in range(page.file_list.count())
            if page.file_list.item(index).data(Qt.ItemDataRole.UserRole).name
            == "renamed.txt"
        )
        page.file_list.setCurrentItem(renamed_item)
        wait_for_file_idle(application, window)
        monkeypatch.setattr(
            QMessageBox,
            "question",
            lambda *args, **kwargs: QMessageBox.StandardButton.Yes,
        )
        page.delete_button.click()
        wait_for_file_idle(application, window)
        assert not (mounted_root / "docs" / "renamed.txt").exists()
    finally:
        window.lock_all_vaults()
        wait_for_file_idle(application, window)
        wait_for_mount_idle(application, window)
        close_window(window)


def test_file_operation_blocks_lock_unmount_and_close(
    application, tmp_path, monkeypatch
):
    _enable_fake_mounting(monkeypatch)
    started = threading.Event()
    release = threading.Event()

    class BlockingStore:
        def list_directory(self, _path):
            started.set()
            assert release.wait(5)
            return []

    window, vault, session, key = _unlocked_window(
        application,
        tmp_path,
        monkeypatch,
        "Blocked File Operation",
        file_store_factory=lambda _mount: BlockingStore(),
    )
    key = session.data_key
    filesystem = _FakeFileSystem()
    calls = []
    _fake_mount(monkeypatch, filesystem, calls)
    try:
        assert window._mount_vault(str(vault), "V:")
        wait_for_mount_idle(application, window)
        window._open_file_browser_page(str(vault))
        deadline = time.monotonic() + 5
        while not started.is_set() and time.monotonic() < deadline:
            application.processEvents()
            time.sleep(0.01)
        assert started.is_set()
        assert window._file_workers
        assert not window._open_file_externally(str(vault), "blocked.txt")

        assert not window._unmount_vault(str(vault))
        assert not window._lock_vault(str(vault))
        assert not window.lock_all_vaults()
        monkeypatch.setattr(QMessageBox, "information", lambda *args: None)
        window.close()
        application.processEvents()
        assert filesystem.stop_calls == 0
        assert bytes(session.data_key) == key
        assert not window._close_when_ready

        release.set()
        wait_for_file_idle(application, window)
        assert window.lock_all_vaults()
        wait_for_mount_idle(application, window)
        assert filesystem.stopped
        assert not window.unlocked_sessions
        assert key == b"\0" * 32
    finally:
        release.set()
        window.lock_all_vaults()
        wait_for_file_idle(application, window)
        wait_for_mount_idle(application, window)
        close_window(window)


def test_failed_file_read_cannot_save_previous_files_contents(
    application, tmp_path
):
    from gui.services.file_service import MountedFileStore
    from gui.services.mount_service import VaultMount
    from gui.services.vault_registry import vault_path_key
    from gui.services.vault_service import UnlockedVault
    from gui.windows.file_browser import FileBrowserPage

    root = tmp_path / "mounted"
    root.mkdir()
    (root / "a.txt").write_text("A", encoding="utf-8")
    (root / "b.txt").write_text("B", encoding="utf-8")
    vault_path = make_vault(tmp_path / "Browser Safety")
    session = UnlockedVault(Vault(vault_path), b"k" * 32)
    key = vault_path_key(vault_path)
    mounts = {key: VaultMount(vault_path, "V:", object())}
    sessions = {key: session}
    store = MountedFileStore("V:", root=root)
    page = FileBrowserPage(sessions=sessions, mounts=mounts)

    def handle_request(request):
        if request.operation == "list":
            page.complete_operation(
                request, store.list_directory(request.path)
            )
        elif request.operation == "read":
            if request.path == "b.txt":
                page.complete_operation(request, None, "read failed")
            else:
                page.complete_operation(
                    request, store.read_file(request.path)
                )

    page.operation_requested.connect(handle_request)
    try:
        page.open_selected_vault(force=True)
        first = page.file_list.item(0)
        page.file_list.setCurrentItem(first)
        assert page.editor.toPlainText() == "A"
        second = page.file_list.item(1)
        page.file_list.setCurrentItem(second)
        assert page.editor.toPlainText() == ""
        assert not page.save_button.isEnabled()
        page.editor.setPlainText("must not be written")
        page._save_file()
        assert (root / "b.txt").read_text(encoding="utf-8") == "B"
    finally:
        session.clear()
        page.deleteLater()
        application.processEvents()
