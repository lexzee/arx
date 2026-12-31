"""Regression checks for the Windows-only Stage 3C harness."""
from pathlib import Path


def test_harness_requests_delete_access_for_rename_and_delete():
    script = Path(__file__).with_name("manual_stage3c.ps1").read_text(
        encoding="utf-8"
    )

    # DELETE is 0x00010000.  0x00100000 is SYNCHRONIZE and does not
    # authorize SetFileInformationByHandle rename/disposition operations.
    assert "private const uint DeleteAccess = 0x00010000;" in script
    assert "private const uint DeleteAccess = 0x00100000;" not in script


def test_harness_disposes_an_explicit_file_creation_handle():
    script = Path(__file__).with_name("manual_stage3c.ps1").read_text(
        encoding="utf-8"
    )

    # The creation context must be disposed before object-generation assertions.
    assert "public static SafeFileHandle Create(string path)" in script
    assert "[ArxWin32]::Create($Path)" in script
    assert "$handle.Dispose()" in script
    assert "[System.IO.File]::WriteAllText" not in script
