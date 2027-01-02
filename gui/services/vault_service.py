"""In-memory unlocked vault sessions; no credentials are persisted."""
from pathlib import Path


class UnlockedVault:
    """Hold a vault and a mutable data key for the current unlocked session."""

    def __init__(self, vault, data_key):
        self.vault = vault
        # bytearray allows best-effort zeroization when the session is locked.
        self.data_key = (
            data_key if isinstance(data_key, bytearray) else bytearray(data_key)
        )

    @property
    def path(self) -> Path:
        return self.vault.path if self.vault is not None else None

    def clear(self) -> None:
        """Best-effort wipe of the key and release of the vault reference."""
        key = getattr(self, "data_key", None)
        if key is not None:
            key[:] = b"\0" * len(key)
            self.data_key = None
        self.vault = None

    def __del__(self):
        try:
            self.clear()
        except Exception:
            # Destructors can run during interpreter shutdown; clearing is a
            # best-effort security measure, not a persistence mechanism.
            pass
