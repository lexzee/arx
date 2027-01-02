from copy import deepcopy
from pathlib import Path

import pytest

from app.vault import Vault, VaultError


def make_vault(tmp_path, monkeypatch, metadata):
    vault = Vault.__new__(Vault)
    vault.path = tmp_path
    vault.objects_path = tmp_path / "objects"
    vault.objects_path.mkdir()
    state = {"metadata": deepcopy(metadata)}

    monkeypatch.setattr(vault, "_load_metadata", lambda _key: deepcopy(state["metadata"]))
    monkeypatch.setattr(vault, "_save_metadata", lambda value, _key: state.update(metadata=deepcopy(value)))
    return vault, state


def object_id(char):
    return char * 32


def test_rename_directory_moves_entire_subtree_and_explicit_dirs(tmp_path, monkeypatch):
    first, second = object_id("a"), object_id("b")
    metadata = {
        "format": 1,
        "objects": {"docs/a.txt": first, "docs/sub/b.txt": second},
        "directories": ["docs", "docs/empty", "docs/sub"],
    }
    vault, state = make_vault(tmp_path, monkeypatch, metadata)

    vault.rename_path("docs", "archive", b"key")

    assert state["metadata"]["objects"] == {
        "archive/a.txt": first,
        "archive/sub/b.txt": second,
    }
    assert set(state["metadata"]["directories"]) == {
        "archive", "archive/empty", "archive/sub"
    }


def test_rename_file_and_case_only_rename(tmp_path, monkeypatch):
    file_id = object_id("c")
    vault, state = make_vault(tmp_path, monkeypatch, {
        "format": 1, "objects": {"Report.txt": file_id}, "directories": []
    })

    vault.rename_path("Report.txt", "report-final.txt", b"key")
    assert state["metadata"]["objects"] == {"report-final.txt": file_id}

    vault.rename_path("report-final.txt", "REPORT-FINAL.txt", b"key")
    assert state["metadata"]["objects"] == {"REPORT-FINAL.txt": file_id}


def test_rename_replacement_returns_displaced_object_id(tmp_path, monkeypatch):
    source, target = object_id("d"), object_id("e")
    vault, state = make_vault(tmp_path, monkeypatch, {
        "format": 1,
        "objects": {"source.txt": source, "target.txt": target},
        "directories": [],
    })

    displaced = vault.rename_path("source.txt", "target.txt", b"key", True)

    assert displaced == [target]
    assert state["metadata"]["objects"] == {"target.txt": source}


def test_delete_requires_empty_directory_and_collects_orphan(tmp_path, monkeypatch):
    file_id = object_id("f")
    vault, state = make_vault(tmp_path, monkeypatch, {
        "format": 1,
        "objects": {"folder/file.txt": file_id},
        "directories": ["folder", "empty"],
    })
    encrypted_object = vault.objects_path / file_id
    encrypted_object.write_bytes(b"encrypted")

    with pytest.raises(VaultError, match="not empty"):
        vault.delete_path("folder", b"key")

    removed = vault.delete_path("folder/file.txt", b"key")
    assert removed == file_id
    assert encrypted_object.exists()  # keep old open handles safe

    vault.delete_path("folder", b"key")
    vault.delete_path("empty", b"key")
    assert state["metadata"]["objects"] == {}
    assert state["metadata"]["directories"] == []

    assert vault.collect_orphan_objects(b"key") == 1
    assert not encrypted_object.exists()


def test_implicit_empty_directory_can_be_renamed_and_deleted(tmp_path, monkeypatch):
    vault, state = make_vault(tmp_path, monkeypatch, {
        "format": 1, "objects": {}, "directories": []
    })

    vault.rename_path("legacy-empty", "renamed-empty", b"key", allow_implicit_directory=True)
    assert state["metadata"]["directories"] == ["renamed-empty"]

    vault.delete_path("renamed-empty", b"key")
    assert state["metadata"]["directories"] == []

    # A live implicit directory can also disappear without a metadata entry.
    vault.delete_path("implicit", b"key", allow_implicit_directory=True)
    assert state["metadata"]["directories"] == []


def test_rename_moves_implicit_file_info_and_preserves_identity(tmp_path, monkeypatch):
    vault, state = make_vault(tmp_path, monkeypatch, {
        "format": 1,
        "objects": {"Docs/Sub/a.txt": object_id("1"), "Docs/root.txt": object_id("2")},
        "directories": [],
        "file_info": {
            "Docs/Sub": {"identity": object_id("3")},
            "Docs/Sub/a.txt": {"identity": object_id("4")},
            "Docs/root.txt": {"identity": object_id("5")},
        },
    })

    vault.rename_path("docs", "ARCHIVE", b"key")

    assert state["metadata"]["objects"] == {
        "ARCHIVE/Sub/a.txt": object_id("1"),
        "ARCHIVE/root.txt": object_id("2"),
    }
    assert state["metadata"]["file_info"]["ARCHIVE/Sub"]["identity"] == object_id("3")
    assert state["metadata"]["file_info"]["ARCHIVE/Sub/a.txt"]["identity"] == object_id("4")
    assert "Docs/Sub" not in state["metadata"]["file_info"]

    vault.rename_path("archive", "ArChIvE", b"key")
    assert state["metadata"]["file_info"]["ArChIvE/Sub"]["identity"] == object_id("3")


def test_case_insensitive_replacement_moves_source_info(tmp_path, monkeypatch):
    vault, state = make_vault(tmp_path, monkeypatch, {
        "format": 1,
        "objects": {"Source.txt": object_id("6"), "Target.txt": object_id("7")},
        "directories": [],
        "file_info": {
            "Source.txt": {"identity": object_id("8")},
            "Target.txt": {"identity": object_id("9")},
        },
    })

    displaced = vault.rename_path("source.txt", "TARGET.TXT", b"key", True)

    assert displaced == [object_id("7")]
    assert state["metadata"]["objects"] == {"TARGET.TXT": object_id("6")}
    assert state["metadata"]["file_info"] == {
        "TARGET.TXT": {"identity": object_id("8")}
    }


def test_rename_directory_replaces_nonempty_subtree_atomically(tmp_path, monkeypatch):
    source = object_id("a")
    source_nested = object_id("b")
    target_old = object_id("c")
    target_nested_old = object_id("d")
    outside = object_id("e")
    vault, state = make_vault(tmp_path, monkeypatch, {
        "format": 1,
        "objects": {
            "source/keep.txt": source,
            "source/nested/move.txt": source_nested,
            "target/old.txt": target_old,
            "target/nested/old.txt": target_nested_old,
            "outside.txt": outside,
        },
        "directories": [
            "source", "source/nested", "target", "target/nested"
        ],
        "file_info": {
            "source": {"identity": object_id("1")},
            "source/nested": {"identity": object_id("2")},
            "source/keep.txt": {"identity": object_id("3")},
            "target": {"identity": object_id("4")},
            "target/old.txt": {"identity": object_id("5")},
            "target/nested": {"identity": object_id("6")},
            "target/nested/old.txt": {"identity": object_id("7")},
        },
    })

    displaced = vault.rename_path("source", "target", b"key", True)

    assert set(displaced) == {target_old, target_nested_old}
    assert state["metadata"]["objects"] == {
        "outside.txt": outside,
        "target/keep.txt": source,
        "target/nested/move.txt": source_nested,
    }
    assert set(state["metadata"]["directories"]) == {
        "target", "target/nested"
    }
    assert state["metadata"]["file_info"] == {
        "target": {"identity": object_id("1")},
        "target/nested": {"identity": object_id("2")},
        "target/keep.txt": {"identity": object_id("3")},
    }


def test_rename_nonempty_directory_without_replace_is_unchanged(
    tmp_path, monkeypatch
):
    vault, state = make_vault(tmp_path, monkeypatch, {
        "format": 1,
        "objects": {
            "source/child.txt": object_id("a"),
            "target/old.txt": object_id("b"),
        },
        "directories": ["source", "target"],
    })
    before = deepcopy(state["metadata"])

    with pytest.raises(VaultError, match="Destination already exists"):
        vault.rename_path("source", "target", b"key", False)

    assert state["metadata"] == before


def test_rename_rejects_file_directory_type_mismatch(tmp_path, monkeypatch):
    vault, state = make_vault(tmp_path, monkeypatch, {
        "format": 1,
        "objects": {
            "source.txt": object_id("a"),
            "target/old.txt": object_id("b"),
        },
        "directories": ["target"],
    })
    before = deepcopy(state["metadata"])

    with pytest.raises(VaultError, match="file can only replace"):
        vault.rename_path("source.txt", "target", b"key", True)

    assert state["metadata"] == before


def test_rename_rejects_overlapping_directory_subtrees(tmp_path, monkeypatch):
    vault, state = make_vault(tmp_path, monkeypatch, {
        "format": 1,
        "objects": {"source/child.txt": object_id("a")},
        "directories": ["source"],
    })
    before = deepcopy(state["metadata"])

    with pytest.raises(VaultError, match="itself|overlap|ancestor"):
        vault.rename_path("source/child.txt", "source", b"key", True)

    assert state["metadata"] == before
