"""In-memory mount records and drive-letter validation for the GUI."""
from dataclasses import dataclass
from pathlib import Path
import re
import sys


@dataclass
class VaultMount:
    """A started WinFsp filesystem and its user-visible mount location.

    The unlocked session, rather than this record, owns the data key.  This
    keeps lock and unmount operations ordered without duplicating key material.
    """

    path: Path
    mountpoint: str
    filesystem: object


def mount_supported() -> bool:
    """Return whether the engine can create a WinFsp mount on this host."""
    return sys.platform == "win32"


def normalize_mountpoint(value) -> str:
    """Return an uppercase drive letter such as ``V:``.

    A trailing slash is accepted for convenience, but folder paths and other
    mount-point forms are deliberately rejected in this GUI stage.
    """
    value = str(value or "").strip().upper()
    if value.endswith(("\\", "/")):
        value = value[:-1]
    if re.fullmatch(r"[A-Z]:", value) is None:
        raise ValueError("Enter a drive letter, for example V:.")
    return value
