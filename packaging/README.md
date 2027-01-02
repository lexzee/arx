# ARX release packaging

Version **0.1.0** is the current unsigned release-candidate version. The selected
artifacts are a Python wheel, a portable Windows ZIP, and an Inno Setup installer.
The desktop and CLI executables are named `arx-gui.exe` and `arx-cli.exe`.

## Build on Windows

Use 64-bit Windows with Python 3.11+, WinFsp 2022 (1.10) or newer, and Inno Setup
7 (Inno Setup 6 is also supported). From the repository root:

```powershell
powershell -ExecutionPolicy Bypass -File .\packaging\build_windows.ps1
```

The script creates an isolated build environment, builds both PyInstaller
executables, and writes:

- `dist/arx-0.1.0-py3-none-any.whl`
- `dist/arx-0.1.0-windows-x64-portable.zip`
- `dist/installer/arx-0.1.0-windows-x64-setup.exe`
- `dist/SHA256SUMS.txt`

Use `-SkipInstaller` to build only the wheel and portable ZIP, or `-SkipPortable`
to build only the wheel and installer. `-Python` selects another Python 3.11+
interpreter. Generated files, including all ZIP archives, are ignored by Git.

## Native requirements

The ZIP and installer contain `arx-gui.exe` and `arx-cli.exe`; they do **not**
contain or install the WinFsp kernel driver. Install WinFsp before testing
mounting. The installer displays a prerequisite warning when it cannot find the
WinFsp registry entry.

## Validation and signing

Run `tests/manual_windows_release.ps1` on the Windows target before calling the
artifacts final. It tests native mounting, plaintext editing, and an external
process holding an exclusive mounted-file handle. The existing Stage 3C–3F
harnesses remain necessary for low-level WinFsp callback coverage. Complete
validation must also cover WinFsp shutdown and asynchronous shutdown.

These artifacts are intentionally unsigned. Signing should be configured
separately on the release machine; no private key or credential belongs in the
repository or chat.
