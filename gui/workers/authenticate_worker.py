"""Background authentication through the existing Vault engine."""
from pathlib import Path

from PySide6.QtCore import QThread

from app.state import StateError
from app.vault import Vault, VaultError
from gui.services.vault_service import UnlockedVault


class AuthenticateVaultWorker(QThread):
    """Authenticate a vault and return an in-memory unlocked session."""

    def __init__(self, path: Path, password: str, parent=None):
        super().__init__(parent)
        self.path = Path(path)
        self.password = password
        self.vault = Vault(self.path)
        self.session = None
        self.error = None

    def run(self) -> None:
        data_key = None
        try:
            # Vault.authenticate owns password verification and failed-attempt
            # accounting, including remaining-attempt and lockout errors.
            data_key = self.vault.authenticate(self.password)
            self.session = UnlockedVault(self.vault, bytearray(data_key))
        except (VaultError, StateError) as exc:
            message = str(exc)
            # Do not reflect a password if an engine error ever contains it.
            self.error = (
                "Authentication failed."
                if self.password and self.password in message
                else message or "Authentication failed."
            )
        except Exception:
            # Unexpected engine/platform errors should not expose internals or
            # sensitive values in the desktop interface.
            self.error = (
                "Authentication could not be completed. Check the vault and try again."
            )
        finally:
            data_key = None
            self.password = ""
            self.vault = None
