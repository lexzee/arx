"""Regression checks for the manual Stage 4 cross-process harness."""
from pathlib import Path


SCRIPT = Path(__file__).with_name("manual_stage4.ps1")


def read_script() -> str:
    return SCRIPT.read_text(encoding="utf-8")


def python_source() -> str:
    script = read_script()
    marker = "$pythonSource = @'\n"
    assert marker in script
    return script.split(marker, 1)[1].split("\n'@", 1)[0]


def test_harness_uses_spawned_writers_and_checks_metadata_preservation():
    script = read_script()
    source = python_source()

    assert 'context = mp.get_context("spawn")' in source
    assert "barrier.wait(timeout=20)" in source
    assert "vault.create_file(name, data_key)" in source
    assert "metadata = vault._load_metadata(data_key)" in source
    assert "actual != expected" in source
    assert "vault.read_file_bytes(name, data_key)" in source
    assert "ARX-STAGE4: all-stage4-checks-passed" in script
    assert "All Stage 4 manual checks passed." in script
    assert "does not mount a filesystem" in script


def test_harness_checks_exclusion_nested_lock_and_safe_process_cleanup():
    source = python_source()

    assert "ready.set()\n    with vault_lock(vault):" in source
    assert "if acquired.wait(0.5):" in source
    assert "if not acquired.wait(15):" in source
    assert "with vault_lock(Vault(vault.path)):" in source
    assert source.index("process.join(5)") < source.index("process.terminate()")


def test_embedded_python_compiles_and_wrapper_has_artifact_cleanup():
    script = read_script()
    compile(python_source(), str(SCRIPT), "exec")

    assert "[switch]$KeepArtifacts" in script
    assert "[System.IO.File]::WriteAllText(" in script
    assert "Remove-Item -LiteralPath $helperRoot" in script
    assert "--keep-artifacts" in script


def test_harness_accepts_common_mount_parameters_with_explicit_scope():
    script = read_script()

    assert '[string]$Mount = "V:"' in script
    assert r'[string]$VaultObjects = ".\Vault\objects"' in script
    assert '$PSBoundParameters.ContainsKey("Mount")' in script
    assert '$PSBoundParameters.ContainsKey("VaultObjects")' in script
    assert "Write-Warning" in script
    assert "are not used" in script
