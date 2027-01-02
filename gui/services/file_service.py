"""File operations rooted at an active WinFsp mount.

The GUI uses the mounted drive rather than calling Vault metadata methods
directly.  This keeps the mounted ARX namespace and its open-handle lifecycle
in sync.  All caller-supplied paths are validated as relative vault names.
"""
from __future__ import annotations

import os
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from app.paths import (
    UnsafePathError,
    ensure_no_reparse_components,
    validate_vault_name,
)
from gui.services.mount_service import normalize_mountpoint


MAX_FILE_OPERATION_BYTES = 64 * 1024 * 1024


class FileServiceError(Exception):
    """A safe, user-visible mounted-file operation error."""


@dataclass(frozen=True)
class FileEntry:
    name: str
    path: str
    is_directory: bool
    size: int | None = None


@dataclass
class FileOperationRequest:
    vault_path: str
    operation: str
    path: str = ""
    new_path: str = ""
    content: bytearray = field(default_factory=bytearray)
    recursive: bool = False


def mounted_root(mountpoint: str) -> Path:
    """Return the root of a Windows drive-letter mount."""
    return Path(f"{normalize_mountpoint(mountpoint)}\\")


def join_vault_path(parent: str, name: str) -> str:
    parent = str(parent or "").strip("/")
    name = str(name or "").strip()
    return f"{parent}/{name}" if parent else name


def parent_vault_path(path: str) -> str:
    return str(path or "").rpartition("/")[0]


def _lexists(path: Path) -> bool:
    return os.path.lexists(path)


class MountedFileStore:
    """Perform file operations through one mounted filesystem root."""

    def __init__(self, mountpoint: str, root=None):
        self.mountpoint = normalize_mountpoint(mountpoint)
        self.root = Path(root) if root is not None else mounted_root(mountpoint)

    @staticmethod
    def _validate(relative: str, allow_root: bool = False) -> str:
        if allow_root and (relative is None or relative == ""):
            return ""
        try:
            return validate_vault_name(relative)
        except (UnsafePathError, TypeError, ValueError) as exc:
            raise FileServiceError(str(exc)) from exc

    @staticmethod
    def _check_reparse(path: Path) -> None:
        try:
            ensure_no_reparse_components(path)
        except (UnsafePathError, OSError) as exc:
            raise FileServiceError(str(exc)) from exc

    def _path(self, relative: str, allow_root: bool = False) -> tuple[Path, str]:
        canonical = self._validate(relative, allow_root=allow_root)
        path = (
            self.root
            if not canonical
            else self.root.joinpath(*canonical.split("/"))
        )
        self._check_reparse(path)
        return path, canonical

    def native_path(self, relative: str, allow_root: bool = False) -> Path:
        """Resolve a validated path for an OS-level external application.

        This does not bypass the mounted-file validation used by reads and
        writes.  Callers must still check that the result is the intended file
        before launching an application.
        """
        path, _canonical = self._path(relative, allow_root=allow_root)
        return path

    @staticmethod
    def _require_directory(path: Path) -> None:
        if not path.is_dir():
            raise FileServiceError("The folder does not exist or is not a directory.")

    @staticmethod
    def _check_content(content) -> None:
        if len(content) > MAX_FILE_OPERATION_BYTES:
            raise FileServiceError(
                "Files larger than 64 MiB cannot be edited in the browser."
            )

    def list_directory(self, relative: str = "") -> list[FileEntry]:
        directory, canonical = self._path(relative, allow_root=True)
        self._require_directory(directory)
        entries = []
        with os.scandir(directory) as scanner:
            for item in scanner:
                child_relative = join_vault_path(canonical, item.name)
                child, child_relative = self._path(child_relative)
                self._check_reparse(child)
                is_directory = item.is_dir(follow_symlinks=False)
                size = None
                if not is_directory:
                    try:
                        size = item.stat(follow_symlinks=False).st_size
                    except OSError:
                        pass
                entries.append(
                    FileEntry(item.name, child_relative, is_directory, size)
                )
        entries.sort(
            key=lambda entry: (
                not entry.is_directory,
                entry.name.casefold(),
                entry.name,
            )
        )
        return entries

    def read_file(self, relative: str) -> bytearray:
        path, _canonical = self._path(relative)
        if path.is_dir():
            raise FileServiceError("Select a file, not a folder.")
        if not path.is_file():
            raise FileServiceError("The file does not exist.")
        with path.open("rb") as file:
            data = file.read(MAX_FILE_OPERATION_BYTES + 1)
        if len(data) > MAX_FILE_OPERATION_BYTES:
            raise FileServiceError(
                "Files larger than 64 MiB cannot be opened in the browser."
            )
        return bytearray(data)

    def create_file(self, relative: str, content=b"") -> str:
        self._check_content(content)
        path, canonical = self._path(relative)
        self._require_directory(path.parent)
        if _lexists(path):
            raise FileServiceError("A file or folder already exists at this path.")
        created = False
        try:
            with path.open("xb") as file:
                created = True
                file.write(content)
                file.flush()
                os.fsync(file.fileno())
        except Exception:
            if created:
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    pass
            raise
        return canonical

    def create_directory(self, relative: str) -> str:
        path, canonical = self._path(relative)
        self._require_directory(path.parent)
        if _lexists(path):
            raise FileServiceError("A file or folder already exists at this path.")
        path.mkdir()
        return canonical

    def write_file(self, relative: str, content) -> str:
        self._check_content(content)
        path, canonical = self._path(relative)
        self._require_directory(path.parent)
        if not _lexists(path) or not path.is_file():
            raise FileServiceError("The file does not exist; create it first.")
        temporary_name = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="wb",
                dir=path.parent,
                prefix=".arx-edit-",
                suffix=".tmp",
                delete=False,
            ) as temporary:
                temporary_name = temporary.name
                temporary.write(content)
                temporary.flush()
                os.fsync(temporary.fileno())
            os.replace(temporary_name, path)
            temporary_name = None
        finally:
            if temporary_name is not None:
                try:
                    Path(temporary_name).unlink(missing_ok=True)
                except OSError:
                    pass
        return canonical

    def rename(self, old_relative: str, new_relative: str) -> str:
        old_path, old_canonical = self._path(old_relative)
        new_path, new_canonical = self._path(new_relative)
        if old_canonical == new_canonical:
            return old_canonical
        if not _lexists(old_path):
            raise FileServiceError("The source path does not exist.")
        self._require_directory(new_path.parent)
        if old_path.is_dir() and new_canonical.casefold().startswith(
            old_canonical.casefold() + "/"
        ):
            raise FileServiceError("A folder cannot be moved into itself.")
        if _lexists(new_path):
            case_only = (
                old_canonical.casefold() == new_canonical.casefold()
                and old_path.parent == new_path.parent
            )
            same_file = False
            if case_only:
                try:
                    same_file = os.path.samefile(old_path, new_path)
                except OSError:
                    pass
            if not same_file:
                raise FileServiceError("The destination already exists.")
        os.rename(old_path, new_path)
        return new_canonical

    def _assert_tree_safe(self, directory: Path) -> None:
        self._check_reparse(directory)
        with os.scandir(directory) as scanner:
            for item in scanner:
                child = Path(item.path)
                self._check_reparse(child)
                if item.is_dir(follow_symlinks=False):
                    self._assert_tree_safe(child)

    def _delete_tree(self, directory: Path) -> None:
        with os.scandir(directory) as scanner:
            children = [Path(item.path) for item in scanner]
        for child in children:
            if child.is_dir() and not child.is_symlink():
                self._delete_tree(child)
            else:
                child.unlink()
        directory.rmdir()

    def delete(self, relative: str, recursive: bool = False) -> str:
        path, canonical = self._path(relative)
        if not _lexists(path):
            raise FileServiceError("The path does not exist.")
        self._check_reparse(path)
        if path.is_dir():
            if recursive:
                self._assert_tree_safe(path)
                self._delete_tree(path)
            else:
                path.rmdir()
        else:
            path.unlink()
        return canonical
