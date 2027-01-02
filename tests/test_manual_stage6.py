"""Regression checks for the Windows-only Stage 6 manual harness."""
from pathlib import Path


def test_stage6_harness_uses_native_replace_and_old_handle_reads():
    script = Path(__file__).with_name("manual_stage6.ps1").read_text(
        encoding="utf-8"
    )

    assert "manual_stage3c.ps1" in script
    assert "[ArxWin32]::Rename($sourceHandle, $target, $false)" in script
    assert "[ArxWin32]::Rename($sourceHandle, $target, $true)" in script
    assert "[ArxWin32]::ReadAll($oldFileHandle)" in script
    assert "All Stage 6 manual checks passed." in script
