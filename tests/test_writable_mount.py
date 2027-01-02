"""Stage 5 writable-mount lease regression tests."""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from app.mount_lock import (
    WritableMountError,
    acquire_writable_mount,
    writable_mount_lock_path,
)
from app.vault import Vault


ROOT = Path(__file__).parents[1]
_WORKER = """
import sys
from pathlib import Path
from app.mount_lock import WritableMountError, acquire_writable_mount
from app.vault import Vault

try:
    lease = acquire_writable_mount(Vault(Path(sys.argv[1])))
except WritableMountError:
    raise SystemExit(2)
lease.release()
"""


def _vault_path(tmp_path: Path) -> Path:
    path = tmp_path / "vault"
    path.mkdir()
    return path


def _run_worker(path: Path) -> subprocess.CompletedProcess:
    env = os.environ.copy()
    existing = env.get("PYTHONPATH")
    env["PYTHONPATH"] = (
        str(ROOT) if not existing else str(ROOT) + os.pathsep + existing
    )
    return subprocess.run(
        [sys.executable, "-c", _WORKER, str(path)],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=20,
    )


def test_lease_excludes_same_process_and_can_be_reacquired(tmp_path):
    path = _vault_path(tmp_path)
    vault = Vault(path)
    first = acquire_writable_mount(vault)
    try:
        with pytest.raises(WritableMountError, match="already has a writable mount"):
            acquire_writable_mount(Vault(path))
    finally:
        first.release()

    # The persistent lock file remains in place; releasing the lease, rather
    # than deleting its inode, allows a subsequent mount to acquire it.
    assert writable_mount_lock_path(vault).is_file()
    second = acquire_writable_mount(Vault(path))
    second.release()


def test_lease_excludes_another_process_and_releases_on_stop(tmp_path):
    path = _vault_path(tmp_path)
    first = acquire_writable_mount(Vault(path))
    try:
        rejected = _run_worker(path)
        assert rejected.returncode == 2, rejected.stderr
    finally:
        first.release()

    accepted = _run_worker(path)
    assert accepted.returncode == 0, accepted.stderr
