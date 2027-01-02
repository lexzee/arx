"""Mounted-file service tests using a temporary mount root."""
import os

import pytest

from gui.services import file_service
from gui.services.file_service import (
    FileServiceError,
    MountedFileStore,
)


def make_store(tmp_path):
    root = tmp_path / "mounted"
    root.mkdir()
    return MountedFileStore("V:", root=root), root


def test_mounted_file_store_supports_browse_edit_rename_and_delete(tmp_path):
    store, root = make_store(tmp_path)
    assert store.list_directory() == []

    store.create_directory("docs")
    store.create_file("docs/note.txt", b"before")
    store.create_file("root.bin", b"\x00\xff")
    entries = store.list_directory()
    assert [entry.name for entry in entries] == ["docs", "root.bin"]
    assert entries[0].is_directory
    assert not entries[1].is_directory
    assert entries[1].size == 2
    assert [entry.path for entry in store.list_directory("docs")] == [
        "docs/note.txt"
    ]
    assert bytes(store.read_file("docs/note.txt")) == b"before"
    assert bytes(store.read_file("root.bin")) == b"\x00\xff"

    store.write_file("docs/note.txt", b"after")
    assert (root / "docs" / "note.txt").read_bytes() == b"after"
    assert not list(root.rglob(".arx-edit-*.tmp"))

    store.rename("docs/note.txt", "docs/renamed.txt")
    store.rename("docs", "archive")
    assert bytes(store.read_file("archive/renamed.txt")) == b"after"
    store.delete("archive/renamed.txt")
    store.delete("archive")
    store.delete("root.bin")
    assert store.list_directory() == []


def test_recursive_delete_requires_explicit_opt_in(tmp_path):
    store, root = make_store(tmp_path)
    store.create_directory("tree")
    store.create_directory("tree/child")
    store.create_file("tree/child/file.txt", b"contents")
    with pytest.raises(OSError):
        store.delete("tree")
    assert (root / "tree" / "child" / "file.txt").exists()

    store.delete("tree", recursive=True)
    assert not (root / "tree").exists()


@pytest.mark.parametrize(
    "bad_path",
    ["../escape", "/absolute", "folder/../escape", "C:\\escape", "folder//file"],
)
def test_mounted_file_store_rejects_unsafe_paths(tmp_path, bad_path):
    store, _root = make_store(tmp_path)
    with pytest.raises(FileServiceError):
        store.read_file(bad_path)
    assert not (tmp_path / "escape").exists()


def test_mounted_file_store_enforces_edit_size_limit(tmp_path, monkeypatch):
    store, _root = make_store(tmp_path)
    store.create_file("small.txt", b"12345")
    monkeypatch.setattr(file_service, "MAX_FILE_OPERATION_BYTES", 4)
    with pytest.raises(FileServiceError, match="64 MiB"):
        store.read_file("small.txt")
    with pytest.raises(FileServiceError, match="64 MiB"):
        store.write_file("small.txt", b"12345")


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlink fixture")
def test_mounted_file_store_rejects_symlink_components(tmp_path):
    store, root = make_store(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("secret", encoding="utf-8")
    (root / "link").symlink_to(outside, target_is_directory=True)
    with pytest.raises(FileServiceError):
        store.list_directory("link")
    with pytest.raises(FileServiceError):
        store.read_file("link/secret.txt")
    assert (outside / "secret.txt").read_text(encoding="utf-8") == "secret"


def test_rename_does_not_replace_an_existing_destination(tmp_path):
    store, root = make_store(tmp_path)
    store.create_file("source.txt", b"source")
    store.create_file("target.txt", b"target")
    with pytest.raises(FileServiceError, match="already exists"):
        store.rename("source.txt", "target.txt")
    assert (root / "source.txt").read_bytes() == b"source"
    assert (root / "target.txt").read_bytes() == b"target"


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlink fixture")
def test_recursive_delete_rejects_symlinks_without_touching_target(tmp_path):
    store, root = make_store(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep.txt").write_text("keep", encoding="utf-8")
    store.create_directory("tree")
    (root / "tree" / "link").symlink_to(outside, target_is_directory=True)
    with pytest.raises(FileServiceError):
        store.delete("tree", recursive=True)
    assert (outside / "keep.txt").read_text(encoding="utf-8") == "keep"
    assert (root / "tree" / "link").is_symlink()
