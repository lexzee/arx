[CmdletBinding()]
param(
    [string]$Mount = "V:",
    [string]$VaultObjects = ".\Vault\objects",
    [string]$Python = "python",
    [switch]$KeepArtifacts
)

$ErrorActionPreference = "Stop"

# Accept the earlier harnesses' parameters so shared command lines do not fail
# parameter binding.  They do not select a target for this direct-Vault test.
if ($PSBoundParameters.ContainsKey("Mount") -or $PSBoundParameters.ContainsKey("VaultObjects")) {
    Write-Warning "Stage 4 uses a disposable direct-Vault fixture. -Mount and -VaultObjects are accepted for compatibility with earlier harnesses and are not used."
}

# Stage 4 tests direct Vault callers in independent Python processes.  This
# harness does not mount a filesystem or claim shared cross-process mount
# state.  Run on Windows to exercise msvcrt.locking; the same harness uses
# flock on POSIX.
# A disposable vault is created automatically.  Pass -KeepArtifacts to retain
# its encrypted files and lock file for diagnosis.

Write-Host ("Stage 4 environment: PowerShell {0}; 64-bit process: {1}" -f
    $PSVersionTable.PSVersion, [Environment]::Is64BitProcess)
$repoRoot = Split-Path -Parent $PSScriptRoot
try {
    $checkoutHead = & git -C $repoRoot rev-parse HEAD
    if ($LASTEXITCODE -eq 0) {
        Write-Host "Harness checkout HEAD: $checkoutHead"
    }
}
catch {
    Write-Host "Harness checkout HEAD unavailable: $($_.Exception.Message)"
}

$helperRoot = Join-Path ([System.IO.Path]::GetTempPath()) (
    "arx-stage4-harness-" + [System.Guid]::NewGuid().ToString("N")
)
[System.IO.Directory]::CreateDirectory($helperRoot) | Out-Null
$helperPath = Join-Path $helperRoot "stage4_harness.py"

# The Python source is kept in this file so the manual harness is a single
# deliverable.  Spawned children import this same source and current checkout.
$pythonSource = @'
import inspect
import multiprocessing as mp
import os
import shutil
import sys
import tempfile
import traceback
import uuid
from pathlib import Path

_REPO_ROOT = Path(
    os.environ.get("ARX_STAGE4_REPO")
    or (sys.argv[1] if len(sys.argv) > 1 else str(Path.cwd()))
).resolve()
os.environ["ARX_STAGE4_REPO"] = str(_REPO_ROOT)
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from app.crypto import encrypt_metadata, generate_data_key
from app.vault import Vault, vault_lock


def make_vault(path):
    # Use the same direct encrypted-metadata fixture as the automated tests.
    # Authentication and platform-specific secure-state setup are not Stage 4
    # behavior and are deliberately outside this harness.
    path.mkdir(parents=True)
    (path / "objects").mkdir()
    vault_id = uuid.uuid4().hex
    (path / "vault.id").write_text(vault_id, encoding="utf-8")
    data_key = generate_data_key()
    (path / "metadata.enc").write_bytes(
        encrypt_metadata(
            {"format": 1, "objects": {}, "directories": []},
            data_key,
            vault_id,
        )
    )
    return Vault(path), data_key


def acquire_lock_worker(path, ready, acquired):
    vault = Vault(Path(path))
    # Ready is set before the blocking acquisition, so the parent can prove
    # that the child reached the lock rather than merely having started.
    ready.set()
    with vault_lock(vault):
        # A second Vault instance in this process must reuse the reentrant
        # lock instead of recursively acquiring the OS lock.
        with vault_lock(Vault(Path(path))):
            pass
        acquired.set()


def create_file_worker(path, data_key, name, barrier):
    vault = Vault(Path(path))
    barrier.wait(timeout=20)
    vault.create_file(name, data_key)


def stop_process(process):
    # Join before terminating.  Terminating a live child immediately after an
    # event can produce a misleading negative exit status and hide the result.
    process.join(5)
    if process.is_alive():
        process.terminate()
        process.join(5)


def check_lock_exclusion(vault, context):
    ready = context.Event()
    acquired = context.Event()
    process = context.Process(
        target=acquire_lock_worker,
        args=(str(vault.path), ready, acquired),
    )
    process_started = False
    try:
        with vault_lock(vault):
            # Exercise the same nested acquisition in the parent as in the
            # child before starting the competing process.
            with vault_lock(Vault(vault.path)):
                pass
            process.start()
            process_started = True
            if not ready.wait(10):
                raise AssertionError("Lock child did not reach its lock attempt")
            if acquired.wait(0.5):
                raise AssertionError(
                    "A second process entered the vault lock while it was held"
                )
        if not acquired.wait(15):
            raise AssertionError("Lock child did not acquire the released lock")
        process.join(15)
        if process.is_alive():
            raise AssertionError("Lock child did not exit")
        if process.exitcode != 0:
            raise AssertionError(
                "Lock child failed with exit code {0}".format(process.exitcode)
            )
    finally:
        if process_started:
            stop_process(process)


def check_concurrent_writes(vault, data_key, context):
    names = ("first.txt", "second.txt")
    barrier = context.Barrier(len(names))
    processes = [
        context.Process(
            target=create_file_worker,
            args=(str(vault.path), data_key, name, barrier),
        )
        for name in names
    ]
    started = []
    try:
        for process in processes:
            process.start()
            started.append(process)
        for process in started:
            process.join(30)
            if process.is_alive():
                raise AssertionError("Concurrent metadata writer did not exit")
            if process.exitcode != 0:
                raise AssertionError(
                    "Concurrent metadata writer failed with exit code {0}".format(
                        process.exitcode
                    )
                )
    finally:
        for process in started:
            stop_process(process)

    metadata = vault._load_metadata(data_key)
    expected = set(names)
    actual = set(metadata["objects"])
    if actual != expected:
        raise AssertionError(
            "Concurrent metadata updates were lost: expected {0}, got {1}".format(
                sorted(expected), sorted(actual)
            )
        )
    for name in names:
        if vault.read_file_bytes(name, data_key) != b"":
            raise AssertionError("Created file has unexpected contents: " + name)


def main():
    keep_artifacts = "--keep-artifacts" in sys.argv[2:]
    run_root = Path(tempfile.mkdtemp(prefix="arx-stage4-"))
    succeeded = False
    try:
        vault_path = run_root / "vault"
        vault, data_key = make_vault(vault_path)
        print("Vault module: " + inspect.getfile(Vault))
        print("Disposable vault: " + str(vault_path))
        print("Lock backend: {0} (os.name={1})".format(
            "Windows msvcrt" if os.name == "nt" else "POSIX flock", os.name
        ))

        context = mp.get_context("spawn")
        check_lock_exclusion(vault, context)
        print("PASS: nested lock is reentrant and excludes another process")

        check_concurrent_writes(vault, data_key, context)
        print("PASS: concurrent processes preserved both metadata updates")

        succeeded = True
        print("ARX-STAGE4: all-stage4-checks-passed")
    finally:
        if succeeded and not keep_artifacts:
            shutil.rmtree(run_root, ignore_errors=True)
            print("Stage 4 temporary vault removed.")
        else:
            print("Stage 4 artifacts retained under: " + str(run_root))


if __name__ == "__main__":
    try:
        main()
    except Exception:
        traceback.print_exc()
        sys.exit(1)
'@

try {
    [System.IO.File]::WriteAllText(
        $helperPath, $pythonSource, [System.Text.Encoding]::ASCII
    )
    $arguments = @($helperPath, $repoRoot)
    if ($KeepArtifacts.IsPresent) {
        $arguments += "--keep-artifacts"
    }
    & $Python @arguments
    if ($LASTEXITCODE -ne 0) {
        throw "Stage 4 Python harness failed with exit code $LASTEXITCODE."
    }
    Write-Host "`nAll Stage 4 manual checks passed."
}
finally {
    Remove-Item -LiteralPath $helperRoot -Recurse -Force `
        -ErrorAction SilentlyContinue
}
