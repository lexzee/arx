"""Persistent registry of vault locations, without credentials or keys."""
from __future__ import annotations

import json
import os
import stat
import tempfile
from dataclasses import dataclass
from pathlib import Path

from platformdirs import user_config_path


READY = "ready"
MISSING = "missing"
INACCESSIBLE = "inaccessible"
INVALID = "invalid"

_STATUS_LABELS = {
    READY: "Ready",
    MISSING: "Missing",
    INACCESSIBLE: "Inaccessible",
    INVALID: "Invalid",
}
_REQUIRED_FILES = ("vault.key", "vault.id", "metadata.enc")


class VaultRegistryError(Exception):
    """A registry persistence or vault-location validation error."""


@dataclass(frozen=True)
class VaultEntry:
    """A registered path and its current, non-persisted filesystem status."""

    path: Path
    status: str
    detail: str

    @property
    def name(self) -> str:
        return self.path.name or str(self.path)

    @property
    def status_label(self) -> str:
        return _STATUS_LABELS.get(self.status, self.status.title())


def _error_status(path: Path, exc: OSError) -> VaultEntry:
    if isinstance(exc, FileNotFoundError):
        return VaultEntry(path, MISSING, "Vault folder is missing")
    if isinstance(exc, PermissionError):
        return VaultEntry(path, INACCESSIBLE, "Vault folder is inaccessible")
    detail = exc.strerror or str(exc) or "Unable to inspect vault folder"
    return VaultEntry(path, INACCESSIBLE, f"Cannot inspect vault: {detail}")


def inspect_vault(path: Path) -> VaultEntry:
    """Inspect vault structure and readability without reading encrypted data."""
    path = Path(path)
    try:
        root_status = path.stat()
    except OSError as exc:
        return _error_status(path, exc)
    if not stat.S_ISDIR(root_status.st_mode):
        return VaultEntry(path, INVALID, "Vault location is not a directory")

    try:
        with os.scandir(path) as scanner:
            names = {entry.name for entry in scanner}
    except OSError as exc:
        return _error_status(path, exc)

    required = (*_REQUIRED_FILES, "objects")
    missing = [name for name in required if name not in names]
    if missing:
        return VaultEntry(
            path, INVALID, "Missing required item: " + ", ".join(missing)
        )

    try:
        for name in _REQUIRED_FILES:
            mode = (path / name).stat().st_mode
            if not stat.S_ISREG(mode):
                return VaultEntry(
                    path, INVALID, f"Required item is not a file: {name}"
                )
        if not stat.S_ISDIR((path / "objects").stat().st_mode):
            return VaultEntry(path, INVALID, "Objects path is not a directory")
        # Opening without reading verifies access without exposing plaintext or
        # decrypting any vault content.
        for name in _REQUIRED_FILES:
            with (path / name).open("rb"):
                pass
        with os.scandir(path / "objects") as scanner:
            for _ in scanner:
                pass
    except IsADirectoryError:
        return VaultEntry(path, INVALID, "A required vault item has the wrong type")
    except OSError as exc:
        return _error_status(path, exc)

    return VaultEntry(path, READY, "Ready to unlock")


def _normalize_path(path) -> Path:
    # abspath normalizes relative paths and '..' without requiring the vault to
    # exist, so missing and inaccessible registrations can still be displayed.
    return Path(os.path.abspath(os.fspath(Path(path).expanduser())))


def _path_key(path: Path) -> str:
    return os.path.normcase(str(path))


def vault_path_key(path) -> str:
    """Return the registry's normalized key for a vault path."""
    return _path_key(_normalize_path(path))


def default_registry_path() -> Path:
    # Keep existing vault registrations available after the ARX rebrand.
    return Path(user_config_path("LEXZEE VAULT", "Lexzee")) / "vaults.json"


class VaultRegistry:
    """Store registered paths in an atomically replaced JSON document."""

    def __init__(self, storage_path=None):
        self.storage_path = (
            Path(storage_path) if storage_path is not None else default_registry_path()
        )
        self._paths: list[Path] = []

    def load(self) -> list[VaultEntry]:
        """Load paths from disk; filesystem status is deliberately not stored."""
        try:
            raw = self.storage_path.read_text(encoding="utf-8")
        except FileNotFoundError:
            self._paths = []
            return []
        except OSError as exc:
            raise VaultRegistryError(f"Unable to read vault registry: {exc}") from exc

        try:
            document = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise VaultRegistryError("Vault registry is not valid JSON") from exc
        if not isinstance(document, dict) or document.get("version") != 1:
            raise VaultRegistryError("Vault registry has an unsupported format")
        values = document.get("vaults")
        if not isinstance(values, list) or any(
            not isinstance(value, str) or not value for value in values
        ):
            raise VaultRegistryError("Vault registry contains an invalid path entry")

        paths = []
        keys = set()
        for value in values:
            path = _normalize_path(value)
            key = _path_key(path)
            if key not in keys:
                paths.append(path)
                keys.add(key)
        self._paths = paths
        return self.entries()

    def entries(self) -> list[VaultEntry]:
        return [inspect_vault(path) for path in self._paths]

    def add(self, path) -> VaultEntry:
        path = _normalize_path(path)
        key = _path_key(path)
        if any(_path_key(existing) == key for existing in self._paths):
            raise VaultRegistryError("This vault is already registered")
        entry = inspect_vault(path)
        if entry.status != READY:
            raise VaultRegistryError(entry.detail)

        self._paths.append(path)
        try:
            self._save()
        except VaultRegistryError:
            self._paths.pop()
            raise
        return entry

    def remove(self, path) -> None:
        path = _normalize_path(path)
        key = _path_key(path)
        remaining = [
            existing for existing in self._paths if _path_key(existing) != key
        ]
        if len(remaining) == len(self._paths):
            raise VaultRegistryError("This vault is not registered")
        previous = self._paths
        self._paths = remaining
        try:
            self._save()
        except VaultRegistryError:
            self._paths = previous
            raise

    def _save(self) -> None:
        document = {
            "version": 1,
            "vaults": [str(path) for path in self._paths],
        }
        temporary_name = None
        try:
            self.storage_path.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=self.storage_path.parent,
                prefix=self.storage_path.name + ".",
                suffix=".tmp",
                delete=False,
            ) as temporary:
                temporary_name = temporary.name
                json.dump(document, temporary, indent=2)
                temporary.write("\n")
                temporary.flush()
                os.fsync(temporary.fileno())
            os.replace(temporary_name, self.storage_path)
            temporary_name = None
        except OSError as exc:
            raise VaultRegistryError(f"Unable to save vault registry: {exc}") from exc
        finally:
            if temporary_name is not None:
                try:
                    Path(temporary_name).unlink(missing_ok=True)
                except OSError:
                    pass
