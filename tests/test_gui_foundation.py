"""Headless Qt regression tests for the GUI foundation and registry dashboard."""
import os
import shutil
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

try:
    from PySide6.QtWidgets import QApplication, QLabel, QMessageBox, QPushButton
except ImportError as exc:  # pragma: no cover - depends on the host Qt runtime
    pytest.skip(f"Qt runtime is unavailable: {exc}", allow_module_level=True)

from gui.main import create_application
from gui.resources import load_stylesheet
from gui.services.vault_registry import VaultRegistry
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
