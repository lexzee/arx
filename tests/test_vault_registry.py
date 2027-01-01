"""Tests for the credential-free GUI vault registry."""
import json
import shutil
from pathlib import Path
from unittest.mock import patch

import pytest

from gui.services.vault_registry import (
    INACCESSIBLE,
    INVALID,
    MISSING,
    READY,
    VaultRegistry,
    VaultRegistryError,
    inspect_vault,
)


def make_vault(path: Path) -> Path:
    path.mkdir(parents=True)
    (path / "objects").mkdir()
    for name in ("vault.key", "vault.id", "metadata.enc"):
        (path / name).write_bytes(b"test-fixture")
    return path


def test_registry_persists_only_paths_and_reloads(tmp_path):
    vault = make_vault(tmp_path / "Personal Vault")
    storage = tmp_path / "config" / "vaults.json"
    registry = VaultRegistry(storage)

    entry = registry.add(vault)
    assert entry.status == READY
    document = json.loads(storage.read_text(encoding="utf-8"))
    assert set(document) == {"version", "vaults"}
    assert document["vaults"] == [str(vault.absolute())]
    assert all(isinstance(value, str) for value in document["vaults"])

    loaded = VaultRegistry(storage)
    entries = loaded.load()
    assert len(entries) == 1
    assert entries[0].path == vault.absolute()
    assert entries[0].status == READY


def test_registry_rejects_duplicates_invalid_folders_and_supports_remove(tmp_path):
    vault = make_vault(tmp_path / "vault")
    registry = VaultRegistry(tmp_path / "registry.json")
    registry.add(vault)

    with pytest.raises(VaultRegistryError, match="already registered"):
        registry.add(vault)
    not_a_vault = tmp_path / "not-a-vault"
    not_a_vault.mkdir()
    with pytest.raises(VaultRegistryError, match="Missing required item"):
        registry.add(not_a_vault)
    assert inspect_vault(not_a_vault).status == INVALID

    registry.remove(vault)
    assert registry.entries() == []
    assert json.loads((tmp_path / "registry.json").read_text())["vaults"] == []
    with pytest.raises(VaultRegistryError, match="not registered"):
        registry.remove(vault)


def test_registry_reports_missing_and_inaccessible_locations(tmp_path):
    vault = make_vault(tmp_path / "vault")
    registry = VaultRegistry(tmp_path / "registry.json")
    registry.add(vault)
    shutil.rmtree(vault)
    assert registry.entries()[0].status == MISSING

    other = make_vault(tmp_path / "other")
    other_registry = VaultRegistry(tmp_path / "other-registry.json")
    other_registry.add(other)
    with patch(
        "gui.services.vault_registry.os.scandir",
        side_effect=PermissionError(13, "Permission denied"),
    ):
        assert other_registry.entries()[0].status == INACCESSIBLE


def test_registry_rejects_corrupt_persistence(tmp_path):
    storage = tmp_path / "registry.json"
    storage.write_text("not json", encoding="utf-8")
    with pytest.raises(VaultRegistryError, match="not valid JSON"):
        VaultRegistry(storage).load()
