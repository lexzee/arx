"""Headless Qt regression tests for GUI Stage 1 foundation."""
import os
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

try:
    from PySide6.QtWidgets import QApplication, QLabel
except ImportError as exc:  # pragma: no cover - depends on the host Qt runtime
    pytest.skip(f"Qt runtime is unavailable: {exc}", allow_module_level=True)

from gui.main import create_application
from gui.resources import load_stylesheet
from gui.windows.main_window import MainWindow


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


def test_dashboard_starts_with_empty_state_and_sidebar(application):
    window = MainWindow()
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


def test_sidebar_and_dashboard_actions_navigate_without_vault_operations(application):
    window = MainWindow()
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
