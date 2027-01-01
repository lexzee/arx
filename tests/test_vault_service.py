"""Tests for in-memory unlocked vault session handling."""
from pathlib import Path

import pytest

from gui.services.mount_service import normalize_mountpoint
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


def test_drive_letter_mountpoint_validation():
    assert normalize_mountpoint(" v: ") == "V:"
    assert normalize_mountpoint("V:\\") == "V:"
    assert normalize_mountpoint("z:/") == "Z:"
    for invalid in ("", "V", "VV:", "C:\\Vault", None):
        with pytest.raises(ValueError, match="drive letter"):
            normalize_mountpoint(invalid)
