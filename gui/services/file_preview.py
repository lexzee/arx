"""Safe plain-text detection for the mounted file browser.

Binary files remain in the hex editor unless a caller explicitly asks for a
text representation.  The decoder preserves the source encoding and BOM so a
save does not silently rewrite the file's character encoding.
"""
from __future__ import annotations

import codecs
import unicodedata
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class TextDocument:
    """Decoded text and the encoding needed to write it back."""

    text: str
    encoding: str
    bom: bytes = b""


# These suffixes permit a legacy Windows encoding fallback.  Unknown suffixes
# only use strict UTF-8 initially, avoiding treating arbitrary binary as text.
_TEXT_SUFFIXES = frozenset(
    {
        ".bat",
        ".cfg",
        ".cmd",
        ".conf",
        ".cpp",
        ".css",
        ".csv",
        ".c",
        ".h",
        ".html",
        ".ini",
        ".java",
        ".js",
        ".json",
        ".log",
        ".md",
        ".py",
        ".ps1",
        ".psd1",
        ".psm1",
        ".rst",
        ".sh",
        ".sql",
        ".toml",
        ".ts",
        ".txt",
        ".xml",
        ".yaml",
        ".yml",
    }
)
_ALLOWED_CONTROLS = frozenset("\t\n\r\f\b")
# UTF-32 must be checked before UTF-16 because their little-endian BOMs share
# the first two bytes.
_BOMS = (
    (codecs.BOM_UTF32_LE, "utf-32-le"),
    (codecs.BOM_UTF32_BE, "utf-32-be"),
    (codecs.BOM_UTF8, "utf-8"),
    (codecs.BOM_UTF16_LE, "utf-16-le"),
    (codecs.BOM_UTF16_BE, "utf-16-be"),
)


def _is_plain_text(text: str) -> bool:
    """Reject NULs and other control characters used by binary formats."""
    return all(
        character in _ALLOWED_CONTROLS
        or unicodedata.category(character) != "Cc"
        for character in text
    )


def _decode_with_bom(raw: bytes) -> TextDocument | None:
    for bom, encoding in _BOMS:
        if not raw.startswith(bom):
            continue
        try:
            text = raw[len(bom) :].decode(encoding)
        except UnicodeDecodeError:
            return None
        if _is_plain_text(text):
            return TextDocument(text, encoding, bom)
        return None
    return None


def decode_text(
    data: bytes,
    filename: str = "",
    preferred_encoding: str | None = None,
) -> TextDocument | None:
    """Return a text document when *data* is safely decodable as text.

    UTF-8 is the normal format.  BOM-marked UTF-16/UTF-32 and common Windows
    text files are also supported.  A preferred encoding is used when switching
    an already loaded file between hex and plain-text views.
    """
    raw = bytes(data)
    if not raw:
        return TextDocument("", "utf-8")

    document = _decode_with_bom(raw)
    if document is not None:
        return document
    if any(raw.startswith(bom) for bom, _encoding in _BOMS):
        return None

    if preferred_encoding:
        try:
            text = raw.decode(preferred_encoding)
        except (LookupError, UnicodeDecodeError):
            pass
        else:
            if _is_plain_text(text):
                return TextDocument(text, preferred_encoding)

    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        text = None
    if text is not None and _is_plain_text(text):
        return TextDocument(text, "utf-8")

    # cp1252/latin-1 can decode almost any byte sequence.  Only use them for
    # recognizable text suffixes or an explicit view-mode request, and reject
    # control characters so binary data is not silently exposed as text.
    if preferred_encoding or Path(filename).suffix.lower() in _TEXT_SUFFIXES:
        for encoding in ("cp1252", "latin-1"):
            try:
                text = raw.decode(encoding)
            except UnicodeDecodeError:
                continue
            if _is_plain_text(text):
                return TextDocument(text, encoding)
    return None


def encode_text(document: TextDocument) -> bytes:
    """Encode a document without dropping its original byte-order mark."""
    return document.bom + document.text.encode(document.encoding)
