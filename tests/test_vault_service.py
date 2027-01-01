"""Tests for in-memory unlocked vault session handling."""
from pathlib import Path

from gui.services.vault_service import UnlockedVault


class DummyVault:
    def __init__(self, path):
        self.path = Path(path)


def test_unlocked_session_zeroizes_key_and_releases_vault(tmp_path):
    session = UnlockedVault(DummyVault(tmp_path / "vault"), b"k" * 32)
    key = session.data_key

    assert bytes(key) == b"k" * 32
    session.clear()

    assert key == b"\0" * 32
    assert session.data_key is None
    assert session.vault is None
    # Clearing is idempotent for lock and shutdown paths.
    session.clear()
