"""Release metadata and Windows packaging source checks."""
import tomllib
from pathlib import Path


ROOT = Path(__file__).parents[1]


def test_release_version_and_artifact_declarations_are_consistent():
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    version = project["project"]["version"]
    gui_main = (ROOT / "gui/main.py").read_text(encoding="utf-8")
    installer = (ROOT / "packaging/windows/arx.iss").read_text(
        encoding="utf-8"
    )
    notes = (ROOT / "RELEASE_NOTES.md").read_text(encoding="utf-8")

    assert version == "0.1.0"
    assert f'app.setApplicationVersion("{version}")' in gui_main
    assert f'#define MyAppVersion "{version}"' in installer
    assert version in notes
    assert "arx-gui.exe" in installer
    assert "arx-cli.exe" in installer
    assert 'name="arx-gui"' in (
        ROOT / "packaging/pyinstaller_gui.spec"
    ).read_text(encoding="utf-8")
    assert 'name="arx-cli"' in (
        ROOT / "packaging/pyinstaller_cli.spec"
    ).read_text(encoding="utf-8")
    assert "unsigned" in notes.lower()


def test_windows_build_sources_and_ignore_rules_are_present():
    build = (ROOT / "packaging/build_windows.ps1").read_text(encoding="utf-8")
    ignore = (ROOT / ".gitignore").read_text(encoding="utf-8")
    harness = (ROOT / "tests/manual_windows_release.ps1").read_text(
        encoding="utf-8"
    )

    assert "pyinstaller_gui.spec" in build
    assert "pyinstaller_cli.spec" in build
    assert "--specpath" not in build
    assert "arx-gui.exe" in build
    assert "arx-cli.exe" in build
    assert "Inno Setup 7" in build
    assert "CreateFromDirectory" in build
    assert "ISCC.exe" in build
    assert "SHA256SUMS.txt" in build
    assert "handle_helper.cs" in harness
    assert "manual_windows_release.py" in harness
    assert "dist/" in ignore
    assert "build/" in ignore
    assert "*.zip" in ignore


def test_release_python_sources_are_syntactically_valid():
    sources = [
        "packaging/gui_entry.py",
        "packaging/cli_entry.py",
        "packaging/pyinstaller_gui.spec",
        "packaging/pyinstaller_cli.spec",
        "tests/manual_windows_release.py",
    ]
    for name in sources:
        path = ROOT / name
        compile(path.read_text(encoding="utf-8"), str(path), "exec")

    helper = (ROOT / "tests/handle_helper.cs").read_text(encoding="utf-8")
    assert "FileShare.None" in helper
    assert "ARX_TEST_READY" in helper
    assert "ARX_TEST_RELEASE" in helper
