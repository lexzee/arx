"""Regression checks for the Windows-only Stage 3E manual harness."""
from pathlib import Path


SCRIPT = Path(__file__).with_name("manual_stage3e.ps1")


def read_script() -> str:
    return SCRIPT.read_text(encoding="utf-8")


def test_harness_uses_positioned_concurrent_writes_and_explicit_flushes():
    script = read_script()

    assert "public static void WriteAt(SafeFileHandle handle, long offset, string text)" in script
    assert "public static void WriteDisjointConcurrently(" in script
    assert "Task firstTask = Task.Run" in script
    assert "Task secondTask = Task.Run" in script
    assert "Task.WaitAll(firstTask, secondTask);" in script
    assert "[ArxWin32]::WriteDisjointConcurrently($left, $right)" in script
    assert "[ArxWin32]::Flush($left)" in script
    assert "[ArxWin32]::Flush($right)" in script
    assert "[System.IO.File]::WriteAllText" not in script

    positioned_write = script.split(
        "public static void WriteAt", 1
    )[1].split("public static void WriteDisjointConcurrently", 1)[0]
    # WriteAt must not hide the test's deliberate flush ordering with an
    # implicit FlushFileBuffers call.
    assert "FlushFileBuffers" not in positioned_write


def test_harness_checks_last_write_order_and_retired_object_lifetime():
    script = read_script()

    assert '[ArxWin32]::WriteAt($left, 1, "LEFT")' in script
    assert '[ArxWin32]::WriteAt($right, 1, "RIGHT")' in script
    assert "[ArxWin32]::Flush($right)\n    [ArxWin32]::Flush($left)" in script
    assert 'Assert-Equal (Read-ArxFile $overlapPath) "aRIGHT"' in script
    assert "Assert-ObjectPresent $oldObject" in script
    assert "Assert-ObjectRemoved $oldObject" in script
    assert "-RetryPath $lifetimePath" in script
    assert (
        "Close-ArxHandle $right -Reason \"stage3e-lifetime-final-close\""
        in script
    )
    content_assertion = 'Assert-Equal (Read-ArxFile $lifetimePath) "after"'
    assert script.index(content_assertion) < script.index(
        "Assert-ObjectRemoved $oldObject"
    )


def test_harness_has_stage3e_scope_and_completion_marker():
    script = read_script()

    assert '__stage3e_' in script
    assert "all-stage3e-checks-passed" in script
    assert "All Stage 3E manual checks passed." in script
    assert "process-local" in script
    assert "two separate CLI mount processes" in script
