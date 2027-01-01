"""PySide6 application entry point, separate from the existing CLI."""
import sys

from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication

from gui.resources import load_stylesheet, resource_path
from gui.windows.main_window import MainWindow


def create_application(argv=None) -> QApplication:
    """Create or configure the Qt application without starting its event loop."""
    app = QApplication.instance()
    if app is None:
        app = QApplication(list(argv) if argv is not None else sys.argv)
    app.setApplicationName("LEXZEE VAULT")
    app.setOrganizationName("Lexzee")
    app.setApplicationVersion("0.1.0")
    app.setStyle("Fusion")
    app.setStyleSheet(load_stylesheet())
    app.setWindowIcon(QIcon(resource_path("icons/arx.svg")))
    return app


def main() -> int:
    app = create_application()
    window = MainWindow()
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
