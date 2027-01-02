# Build on Windows with packaging/build_windows.ps1.
import os
from pathlib import Path

from PyInstaller.utils.hooks import collect_submodules


repo_root = Path(os.environ.get("ARX_REPO_ROOT", str(Path.cwd()))).resolve()
datas = [
    (str(repo_root / "gui/resources/styles/*.qss"), "gui/resources/styles"),
    (str(repo_root / "gui/resources/icons/*.svg"), "gui/resources/icons"),
]

a = Analysis(
    [str(repo_root / "packaging/gui_entry.py")],
    pathex=[str(repo_root)],
    binaries=[],
    datas=datas,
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
    name="lexzee-vault",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
