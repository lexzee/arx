"""Regression checks for the Windows-only Stage 3D manual harness."""
from pathlib import Path


SCRIPT = Path(__file__).with_name("manual_stage3d.ps1")


def read_script() -> str:
    return SCRIPT.read_text(encoding="utf-8")


def test_harness_uses_delete_access_and_extended_disposition_apis():
    script = read_script()

    # DELETE is 0x00010000; SYNCHRONIZE (0x00100000) does not authorize
    # SetFileInformationByHandle disposition operations.
    assert "private const uint DeleteAccess = 0x00010000;" in script
    assert "private const uint DeleteAccess = 0x00100000;" not in script
    assert "private const int FileDispositionInfoEx = 21;" in script
    assert "private const uint DispositionPosixSemantics = 0x00000002;" in script
    assert "public static void CancelDelete(SafeFileHandle handle)" in script


def test_harness_exercises_win32_delete_on_close_for_create_and_open():
    script = read_script()

    # Win32 FILE_FLAG_DELETE_ON_CLOSE is 0x04000000.  The NT create option
    # 0x00001000 is used by the adapter, but is not the Win32 CreateFile flag.
    assert "private const uint FileFlagDeleteOnClose = 0x04000000;" in script
    assert "[ArxWin32]::Create($createPath, $true)" in script
    assert "Open-ArxHandle $openPath -DeleteOnClose" in script
    assert "[System.IO.File]::WriteAllText" not in script


def test_harness_checks_cancellation_rename_and_object_reclamation():
    script = read_script()

    assert "[ArxWin32]::Delete($cancelHandle)" in script
    assert "[ArxWin32]::CancelDelete($cancelHandle)" in script
    assert "[ArxWin32]::Rename($renameHandle, $newPath, $false)" in script
    assert "Assert-NoNewObjects $beforeCreate" in script
    assert "Assert-ObjectRemoved $openObject" in script
    assert "Assert-PathMissing $directoryPath" in script
    assert "$Handle.Dispose()" in script
