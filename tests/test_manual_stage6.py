"""Regression checks for the Windows-only Stage 6 manual harness."""
from pathlib import Path


def test_stage6_harness_separates_native_directory_and_file_handle_cases():
    script = Path(__file__).with_name("manual_stage6.ps1").read_text(
        encoding="utf-8"
    )

    assert "manual_stage3c.ps1" in script
    assert "Wait-ForWrittenObject" in script
    assert "$matchingNames.Count -eq 1" in script
    assert "$emptyGenerations.Count -eq 0" in script
    assert "[ArxWin32]::Rename($sourceHandle, $collisionTarget, $false)" in script
    assert "[ArxWin32]::Rename($replacementSourceHandle, $target, $true)" in script
    assert "[ArxWin32]::Rename($fileSourceHandle, $fileTarget, $true)" in script
    assert "[ArxWin32]::ReadAll($oldFileHandle1)" in script
    assert "open child handles" in script
    assert "All Stage 6 manual checks passed." in script
