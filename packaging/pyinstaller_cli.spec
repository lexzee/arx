# Build on Windows with packaging/build_windows.ps1.
import os
from pathlib import Path

from PyInstaller.utils.hooks import collect_submodules


repo_root = Path(os.environ.get("ARX_REPO_ROOT", str(Path.cwd()))).resolve()

a = Analysis(
    [str(repo_root / "packaging/cli_entry.py")],
    pathex=[str(repo_root)],
    binaries=[],
    datas=[],
    hiddenimports=["app.filesystem", *collect_submodules("winfspy")],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="arx-cli",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=True,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
