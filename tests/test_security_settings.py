"""Persistence and validation tests for non-sensitive GUI security settings."""
import json

import pytest

from gui.services.security_settings import (
    SecuritySettings,
    SecuritySettingsError,
    SecuritySettingsStore,
)


def test_security_settings_default_and_round_trip(tmp_path):
    store = SecuritySettingsStore(tmp_path / "nested" / "security.json")
    assert store.load() == SecuritySettings()

    expected = SecuritySettings(
        auto_lock_minutes=30,
        unmount_mounted_on_auto_lock=False,
    )
    store.save(expected)
    assert store.load() == expected
    document = json.loads(store.storage_path.read_text(encoding="utf-8"))
    assert document == {
        "version": 1,
        "auto_lock_minutes": 30,
        "unmount_mounted_on_auto_lock": False,
    }


@pytest.mark.parametrize(
    "document",
    [
        {"version": 2, "auto_lock_minutes": 5, "unmount_mounted_on_auto_lock": True},
        {"version": 1, "auto_lock_minutes": 7, "unmount_mounted_on_auto_lock": True},
        {"version": 1, "auto_lock_minutes": True, "unmount_mounted_on_auto_lock": True},
        {"version": 1, "auto_lock_minutes": 5, "unmount_mounted_on_auto_lock": "yes"},
        {"version": 1, "auto_lock_minutes": 5},
    ],
)
def test_security_settings_reject_invalid_documents(tmp_path, document):
    path = tmp_path / "security.json"
    path.write_text(json.dumps(document), encoding="utf-8")
    with pytest.raises(SecuritySettingsError):
        SecuritySettingsStore(path).load()


def test_security_settings_reject_invalid_json(tmp_path):
    path = tmp_path / "security.json"
    path.write_text("not json", encoding="utf-8")
    with pytest.raises(SecuritySettingsError, match="valid JSON"):
        SecuritySettingsStore(path).load()
