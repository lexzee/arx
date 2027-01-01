"""Regression checks for the Windows-only Stage 3F manual harness."""
from pathlib import Path


SCRIPT = Path(__file__).with_name("manual_stagef.ps1")


def read_script() -> str:
    return SCRIPT.read_text(encoding="utf-8")


def test_harness_separates_node_and_posix_dispositions():
    script = read_script()

    assert "private const uint DeleteAccess = 0x00010000;" in script
    assert "private const uint DeleteAccess = 0x00100000;" not in script
    assert "private const int FileDispositionInfoEx = 21;" in script
    assert "private const uint DispositionPosixSemantics = 0x00000002;" in script
    assert "public static void DeleteNode(SafeFileHandle handle)" in script
    assert "SetDispositionFlags(handle, DispositionDelete);" in script
    assert "[ArxWin32]::DeleteNode($first)" in script
    assert "[ArxWin32]::Delete($deleting)" in script
    # WinFsp rejects ON_CLOSE disposition; the harness must not require it.
    assert "DeleteOnCloseDisposition" not in script
    assert "private const uint DispositionOnClose" not in script
    assert (
        "DispositionDelete | DispositionPosixSemantics | DispositionOnClose"
        not in script
    )


def test_harness_covers_cancellation_and_delete_on_close_interfaces():
    script = read_script()

    assert "[ArxWin32]::CancelDelete($cancelHandle)" in script
    assert "private const uint FileFlagDeleteOnClose = 0x04000000;" in script
    assert "[ArxWin32]::Create($createPath, $true)" in script
    assert "Open-ArxHandle $openPath -DeleteOnClose" in script
    assert "Open-ArxHandle $directoryPath -Directory -DeleteOnClose" in script
    assert "[System.IO.File]::WriteAllText" not in script


def test_harness_checks_close_path_cleanup_and_stage3f_markers():
    script = read_script()

    assert "Open-ArxHandle $closePath -DeleteOnClose" in script
    assert "stagef-close-path-close" in script
    assert "Assert-PathMissing $closePath" in script
    assert "Assert-ObjectRemoved $closeObject" in script
    assert "-RetryPath $retryPath" in script
    assert "__stagef_" in script
    assert "all-stagef-checks-passed" in script
    assert "All Stage 3F manual checks passed." in script
