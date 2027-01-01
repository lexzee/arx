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
        assert window.sidebar.count() == 5
        labels = [label.text() for label in window.dashboard.findChildren(QLabel)]
        assert "No vaults registered yet" in labels
        assert "0" in labels
        assert "WinFsp" in labels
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
