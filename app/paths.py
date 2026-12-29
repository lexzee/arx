
import ntpath
import os
import re
import stat
import unicodedata

from pathlib import Path, PurePosixPath


OBJECT_ID_PATTERN = re.compile(r"^[0-9a-f]{32}$")

WINDOWS_RESERVED_NAMES = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}


class UnsafePathError(ValueError):
    pass


def validate_vault_name(name: str) -> str:
    """
    Return a canonical, portable relative vault path.

    Vault paths always use forward slashes, regardless of host OS.
    """
    if not isinstance(name, str) or not name:
        raise UnsafePathError("Filename cannot be empty")

    if "\x00" in name:
        raise UnsafePathError("Filename contains a null character")

    name = unicodedata.normalize("NFC", name)

    # Reject Windows drive paths, UNC paths and rooted paths.
    drive, _ = ntpath.splitdrive(name)

    if drive or name.startswith(("/", "\\")):
        raise UnsafePathError("Absolute paths are not allowed")

    # Accept Windows separators as input, but store canonical POSIX paths.
    name = name.replace("\\", "/")

    parts = name.split("/")

    if any(part in ("", ".", "..") for part in parts):
        raise UnsafePathError("Invalid path component")

    for part in parts:
        if any(ord(char) < 32 for char in part):
            raise UnsafePathError("Control characters are not allowed")

        if any(char in '<>:"|?*' for char in part):
            raise UnsafePathError("Filename contains an invalid character")

        if part.endswith((" ", ".")):
            raise UnsafePathError(
                "Windows filenames cannot end in a space or dot"
            )

        device_name = part.split(".", 1)[0].upper()

        if device_name in WINDOWS_RESERVED_NAMES:
            raise UnsafePathError(
                f"Reserved Windows filename: {part}"
            )

    return "/".join(parts)


def vault_name_collision_key(name: str) -> str:
    """
    Conservative collision key for Windows-compatible vault names.
    """
    canonical = validate_vault_name(name)
    return unicodedata.normalize("NFC", canonical).casefold()


def validate_object_id(object_id: str) -> str:
    if not isinstance(object_id, str):
        raise UnsafePathError("Invalid object identifier")

    if not OBJECT_ID_PATTERN.fullmatch(object_id):
        raise UnsafePathError("Invalid object identifier")

    return object_id


def _is_reparse_point(path: Path) -> bool:
    """
    Detect symlinks and Windows reparse points, including junctions.
    """
    if path.is_symlink():
        return True

    if os.name == "nt":
        try:
            attributes = path.stat(follow_symlinks=False).st_file_attributes
            return bool(attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT)
        except (OSError, AttributeError):
            return False

    return False


def ensure_no_reparse_components(path: Path) -> None:
    """
    Reject existing symlink/junction components in an absolute path.
    """
    absolute = Path(os.path.abspath(path))
    current = Path(absolute.anchor)

    for component in absolute.parts[1:]:
        current = current / component

        if current.exists() and _is_reparse_point(current):
            raise UnsafePathError(
                f"Symlink or junction is not allowed: {current}"
            )


def validate_extraction_destination(
    destination: Path,
    vault_root: Path,
) -> Path:
    """
    Validate an explicit extraction destination.

    The parent directory must already exist.
    Existing files are never overwritten.
    """
    destination = Path(os.path.abspath(destination))
    vault_root = vault_root.resolve(strict=True)

    ensure_no_reparse_components(destination.parent)

    if not destination.parent.is_dir():
        raise UnsafePathError("Destination parent must be a directory")

    resolved_parent = destination.parent.resolve(strict=True)
    resolved_destination = resolved_parent / destination.name

    try:
        resolved_destination.relative_to(vault_root)
    except ValueError:
        pass
    else:
        raise UnsafePathError(
            "Cannot extract a file inside the vault directory"
        )

    if resolved_destination.exists() or resolved_destination.is_symlink():
        raise UnsafePathError(
            "Destination already exists; refusing to overwrite"
        )

    return resolved_destination
