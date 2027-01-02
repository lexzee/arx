# Release packaging

Version **0.1.0** is the current unsigned release-candidate version. The selected
artifacts are a Python wheel, a portable Windows ZIP, and an Inno Setup installer.

## Build on Windows

Use 64-bit Windows with Python 3.11+, WinFsp 2022 (1.10) or newer, and Inno Setup
6. From the repository root:

```powershell
powershell -ExecutionPolicy Bypass -File .\packaging\build_windows.ps1
```

The script creates an isolated build environment, builds both PyInstaller
executables, and writes:

- `dist/arx-0.1.0-py3-none-any.whl`
- `dist/lexzee-vault-0.1.0-windows-x64-portable.zip`
- `dist/installer/lexzee-vault-0.1.0-windows-x64-setup.exe`
- `dist/SHA256SUMS.txt`

Use `-SkipInstaller` to build only the wheel and portable ZIP, or `-SkipPortable`
to build only the wheel and installer. `-Python` selects another Python 3.11+
interpreter. Generated files are ignored by Git.

## Native requirements

The ZIP and installer contain `lexzee-vault.exe` and `arx.exe`; they do **not**
contain or install the WinFsp kernel driver. Install WinFsp before testing
mounting. The installer displays a prerequisite warning when it cannot find the
WinFsp registry entry.

## Validation and signing

Run `tests/manual_windows_release.ps1` on the Windows target before calling the
artifacts final. It tests native mounting, plaintext editing, and an external
process holding an exclusive mounted-file handle. The existing Stage 3C–3F
harnesses remain necessary for low-level WinFsp callback coverage.

These artifacts are intentionally unsigned. Signing should be configured
separately on the release machine; no private key or credential belongs in the
repository or chat.
