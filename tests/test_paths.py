
import pytest

from pathlib import Path

from app.paths import (
    UnsafePathError,
    validate_vault_name,
    vault_name_collision_key,
    validate_object_id,
    validate_extraction_destination,
)


@pytest.mark.parametrize("name", [
    "../secret.txt",
    "../../Windows/System32/file.txt",
    "/etc/passwd",
    r"C:\Windows\system.ini",
    r"\\server\share\file.txt",
    "folder/../secret.txt",
    "folder//file.txt",
    "folder/./file.txt",
    "CON",
    "NUL.txt",
    "report.txt:secret",
    "file?.txt",
    "trailing.",
    "trailing ",
])
def test_reject_unsafe_names(name):
    with pytest.raises(UnsafePathError):
        validate_vault_name(name)


def test_accept_nested_relative_name():
    assert validate_vault_name(
        r"Documents\Reports\annual.pdf"
    ) == "Documents/Reports/annual.pdf"


def test_case_insensitive_collision():
    assert (
        vault_name_collision_key("Report.pdf")
        == vault_name_collision_key("report.pdf")
    )


def test_unicode_normalization_collision():
    composed = "caf\u00e9.txt"
    decomposed = "cafe\u0301.txt"

    assert (
        vault_name_collision_key(composed)
        == vault_name_collision_key(decomposed)
    )


def test_object_id_validation():
    assert validate_object_id("a" * 32) == "a" * 32

    with pytest.raises(UnsafePathError):
        validate_object_id("../secret")


def test_extraction_refuses_existing_file(tmp_path):
    vault = tmp_path / "vault"
    output = tmp_path / "output"

    vault.mkdir()
    output.mkdir()

    existing = output / "report.txt"
    existing.write_text("Do not overwrite")

    with pytest.raises(UnsafePathError):
        validate_extraction_destination(existing, vault)

    assert existing.read_text() == "Do not overwrite"


def test_extraction_refuses_vault_directory(tmp_path):
    vault = tmp_path / "vault"
    vault.mkdir()

    target = vault / "stolen.txt"

    with pytest.raises(UnsafePathError):
        validate_extraction_destination(target, vault)
