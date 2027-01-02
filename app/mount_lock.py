"""Cross-process exclusion for writable ARX filesystems.

Stage 4 serializes encrypted-metadata transactions.  Stage 5 additionally
prevents two writable mount processes from using independent in-memory
namespaces and write buffers for the same vault.  The lock file is persistent:
removing it while another process is waiting could lock a different inode.
"""
from __future__ import annotations

import errno
import os
import threading
from pathlib import Path

from .vault import VaultError, vault_path_key


_CONFLICT_ERRNOS = {
    errno.EACCES,
    errno.EAGAIN,
    errno.EWOULDBLOCK,
}
if hasattr(errno, "EDEADLK"):
    _CONFLICT_ERRNOS.add(errno.EDEADLK)

_ACTIVE_LEASES = {}
_ACTIVE_LEASES_GUARD = threading.RLock()


def writable_mount_lock_path(vault) -> Path:
    """Return the stable sibling lock path for a vault's writable mount."""
    try:
        path = Path(vault.path).resolve()
    except (AttributeError, OSError):
        path = Path(vault.path).absolute()
    return path.parent / f".{path.name or 'vault'}.writable.arx.lock"


class WritableMountError(VaultError):
    """Raised when another writable mount already owns the vault lease."""


def _already_mounted() -> WritableMountError:
    return WritableMountError(
        "This vault already has a writable mount. Unmount it before "
        "mounting another writable copy."
    )


def _lock_fd(fd: int) -> None:
    """Acquire an exclusive lock without waiting for another mount."""
    if os.name == "nt":
        import msvcrt

        os.lseek(fd, 0, os.SEEK_SET)
        try:
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        except OSError as exc:
            if exc.errno in _CONFLICT_ERRNOS:
                raise _already_mounted() from exc
            raise
    else:
        import fcntl

        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            if exc.errno in _CONFLICT_ERRNOS:
                raise _already_mounted() from exc
            raise


def _unlock_fd(fd: int) -> None:
    if os.name == "nt":
        import msvcrt

        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
    else:
        import fcntl

        fcntl.flock(fd, fcntl.LOCK_UN)


class WritableMountLease:
    """An owned OS lock and its process-local registration."""

    def __init__(self, vault, key):
        self._path = writable_mount_lock_path(vault)
        self._key = key
        self._owner_pid = os.getpid()
        self._fd = None

    def _acquire(self) -> None:
        flags = (
            os.O_RDWR
            | os.O_CREAT
            | getattr(os, "O_BINARY", 0)
            | getattr(os, "O_CLOEXEC", 0)
        )
        fd = os.open(self._path, flags, 0o600)
        try:
            if os.name == "nt" and os.fstat(fd).st_size == 0:
                # msvcrt locks one byte, so initialize the persistent file
                # before attempting the non-blocking lock.
                os.lseek(fd, 0, os.SEEK_SET)
                os.write(fd, b"\0")
                os.fsync(fd)
            _lock_fd(fd)
        except Exception:
            os.close(fd)
            raise
        self._fd = fd

    def release(self) -> None:
        """Release the lease; repeated release calls are harmless."""
        fd, self._fd = self._fd, None
        if fd is None:
            return
        try:
            # A child that inherited a lease must not unlock the parent's
            # open file description.  The at-fork hook normally closes it;
            # this check is a second line of defense on other platforms.
            if os.getpid() == self._owner_pid:
                _unlock_fd(fd)
        finally:
            try:
                os.close(fd)
            finally:
                with _ACTIVE_LEASES_GUARD:
                    if _ACTIVE_LEASES.get(self._key) is self:
                        del _ACTIVE_LEASES[self._key]

    def _close_inherited(self) -> None:
        """Close a child's inherited descriptor without unlocking it."""
        fd, self._fd = self._fd, None
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        self.release()
        return False


def acquire_writable_mount(vault) -> WritableMountLease:
    """Acquire the vault's writable-mount lease or raise immediately."""
    key = (os.getpid(), vault_path_key(vault))
    with _ACTIVE_LEASES_GUARD:
        if key in _ACTIVE_LEASES:
            raise _already_mounted()
        lease = WritableMountLease(vault, key)
        lease._acquire()
        _ACTIVE_LEASES[key] = lease
        return lease


def _after_fork() -> None:
    """Do not let a child inherit or release its parent's mount lease."""
    global _ACTIVE_LEASES_GUARD
    _ACTIVE_LEASES_GUARD = threading.RLock()
    leases = list(_ACTIVE_LEASES.values())
    _ACTIVE_LEASES.clear()
    for lease in leases:
        lease._close_inherited()


if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_after_fork)
