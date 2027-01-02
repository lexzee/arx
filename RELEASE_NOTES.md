# LEXZEE Vault 0.1.0 release notes

**Date:** 2027-01-01

**Status:** Unsigned release candidate; Windows validation is still required.

## Included

- Encrypted vault creation, authentication, locking, and in-memory key handling.
- Windows drive-letter mounting through WinFsp with unmount-before-key-clearing
  lifecycle safeguards.
- Dashboard, vault registry, creation, unlock, manager, security settings, and
  mounted file browser destinations.
- Mounted file browsing, text and hex preview/editing, file and folder creation,
  rename, confirmed delete, and external application opening.
- Automatic inactivity locking with configurable timeout and unmount-first
  cleanup behavior.
- Python wheel and Windows packaging tooling for both a portable ZIP and an
  Inno Setup installer.

## Windows artifacts

Run the following from a 64-bit Windows developer machine with Python 3.11+,
WinFsp 2022 (1.10) or newer, PyInstaller, and Inno Setup 6:

```powershell
powershell -ExecutionPolicy Bypass -File .\packaging\build_windows.ps1
```

The script writes to `dist/`:

- `arx-0.1.0-py3-none-any.whl`
- `lexzee-vault-0.1.0-windows-x64-portable.zip`
- `installer/lexzee-vault-0.1.0-windows-x64-setup.exe`
- `SHA256SUMS.txt`

The executable artifacts require WinFsp; they do not bundle or install its
kernel driver. These artifacts are unsigned. No signing certificate or private
key is included in the repository.

## Validation status

- The cross-platform Python and headless GUI regression suites pass in the
  development environment.
- Native Windows mounting, native WinFsp shutdown, asynchronous shutdown, and
  external-application handle behavior must be exercised on the Windows target.
- `tests/manual_windows_release.ps1` prepares a disposable vault and a helper
  process which holds a real mounted-file handle. Run it before declaring the
  release final.
- Installer and portable ZIP executables cannot be built by the Linux development
  sandbox; the Windows build script is the reproducible build path.

## Known limitations

- Files larger than 64 MiB cannot be opened for modification in the browser.
- External applications can retain WinFsp handles; close them before unmounting
  and use Refresh after external edits.
- Independent writable mount processes are not a coherent shared namespace;
  use one writable mount process at a time.
- Full Windows timestamp and attribute semantics remain unsupported.
