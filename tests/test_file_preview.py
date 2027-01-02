"""Plain-text detection and encoding round-trip tests."""
import codecs

import pytest

from gui.services.file_preview import decode_text, encode_text


def test_utf8_text_is_plaintext_and_round_trips():
    raw = "Hello, vault!\n".encode("utf-8")
    document = decode_text(raw, "note.txt")
    assert document is not None
    assert document.text == "Hello, vault!\n"
    assert document.encoding == "utf-8"
    assert encode_text(document) == raw


@pytest.mark.parametrize(
    "raw, encoding",
    [
        ("café".encode("cp1252"), "cp1252"),
        (
            codecs.BOM_UTF16_LE + "Unicode text".encode("utf-16-le"),
            "utf-16-le",
        ),
        (
            codecs.BOM_UTF8 + "BOM text".encode("utf-8"),
            "utf-8",
        ),
    ],
)
def test_text_encodings_and_boms_are_preserved(raw, encoding):
    document = decode_text(raw, "note.txt")
    assert document is not None
    assert document.encoding == encoding
    assert encode_text(document) == raw


def test_binary_signature_stays_in_hex_mode():
    raw = b"PK\x03\x04\x00\xff\x01"
    assert decode_text(raw, "archive.zip") is None


def test_explicit_text_view_can_use_windows_encoding_for_unknown_suffix():
    raw = b"caf\xe9"
    document = decode_text(raw, "data.bin", "utf-8")
    assert document is not None
    assert document.text == "café"
    assert document.encoding == "cp1252"
    assert encode_text(document) == raw
