"""Background vault creation using the existing vault engine directly."""
from pathlib import Path

from PySide6.QtCore import QThread

from app.vault import Vault


class CreateVaultWorker(QThread):
    """Run Vault.create off the UI thread and retain its result for the page."""

    def __init__(self, path: Path, password: str, parent=None):
        super().__init__(parent)
        self.path = Path(path)
        self.password = password
        self.vault = None
        self.error = None

    def run(self) -> None:
        try:
            self.vault = Vault.create(self.path, self.password)
        except Exception as exc:  # Deliver engine errors to the GUI thread.
            self.error = str(exc) or exc.__class__.__name__
        finally:
            # Python strings cannot be zeroized reliably; drop our reference as
            # soon as the engine operation has finished.
            self.password = ""
