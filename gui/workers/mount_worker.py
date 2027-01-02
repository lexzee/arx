"""Background WinFsp mount and unmount operations for the desktop GUI."""
from pathlib import Path

from PySide6.QtCore import QThread

from app.state import StateError
from app.vault import VaultError
from gui.services.mount_service import mount_supported


def mount_vault(vault, data_key: bytes, mountpoint: str):
    """Import the Windows engine lazily so desktop startup works elsewhere."""
    from app.filesystem import mount_vault as engine_mount

    return engine_mount(vault, data_key, mountpoint)


class MountVaultWorker(QThread):
    """Start a mount without blocking the Qt UI thread."""

    def __init__(self, session, mountpoint: str, parent=None):
        super().__init__(parent)
        self.session = session
        self.path = Path(session.path)
        self.mountpoint = mountpoint
        self.filesystem = None
        self.error = None

    def run(self) -> None:
        data_key = None
        try:
            if not mount_supported():
                raise RuntimeError("Mounting is only available on Windows.")
            if (
                self.session is None
                or self.session.vault is None
                or self.session.data_key is None
            ):
                raise RuntimeError("The vault session is no longer unlocked.")
            data_key = bytes(self.session.data_key)
            self.filesystem = mount_vault(
                self.session.vault, data_key, self.mountpoint
            )
            if self.filesystem is None:
                raise RuntimeError("Mounting did not return a filesystem.")
        except (VaultError, StateError, RuntimeError, OSError) as exc:
            self.error = str(exc) or "Unable to mount the vault."
        except Exception:
            self.error = (
                "Mounting could not be completed. Check WinFsp and the drive "
                "letter."
            )
        finally:
            # The started filesystem owns the engine-side key reference.  The
            # unlocked session remains the owner of the mutable GUI key.
            data_key = None
            self.session = None


class UnmountVaultWorker(QThread):
    """Stop a started filesystem without blocking the Qt UI thread."""

    def __init__(self, filesystem, path, mountpoint: str, parent=None):
        super().__init__(parent)
        self.filesystem = filesystem
        self.path = Path(path)
        self.mountpoint = mountpoint
        self.error = None

    def run(self) -> None:
        try:
            if self.filesystem is None:
                raise RuntimeError("The mount is no longer available.")
            self.filesystem.stop()
        except (RuntimeError, OSError) as exc:
            self.error = str(exc) or "Unable to unmount the vault."
        except Exception:
            self.error = "Unable to unmount the vault. Try again."
