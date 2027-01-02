# ARX 0.1.0 release notes

**Date:** 2027-01-01

**Status:** Unsigned release candidate; final validation of the ARX-renamed artifacts is still required.

## Included

- Encrypted vault creation, authentication, locking, and in-memory key handling.
- Windows drive-letter mounting through WinFsp with unmount-before-key-clearing
  lifecycle safeguards.
- ARX dashboard, vault registry, creation, unlock, manager, security settings,
  and mounted file browser destinations.
- Mounted file browsing, text and hex preview/editing, file and folder creation,
  rename, confirmed delete, and external application opening.
- Atomic directory-subtree replacement, including non-empty destinations when
  replacement is explicitly requested; directory contents are never merged.
- Automatic inactivity locking with configurable timeout and unmount-first
  cleanup behavior.
- Python wheel and Windows packaging tooling for both a portable ZIP and an
  Inno Setup installer. The desktop and CLI executables are `arx-gui.exe` and
  `arx-cli.exe`; the original `arx` CLI alias is preserved.

## Windows artifacts

Run the following from a 64-bit Windows developer machine with Python 3.11+,
WinFsp 2022 (1.10) or newer, PyInstaller, and Inno Setup 7 (or 6):

```powershell
powershell -ExecutionPolicy Bypass -File .\packaging\build_windows.ps1
```

The script writes to `dist/`:

- `arx-0.1.0-py3-none-any.whl`
- `arx-0.1.0-windows-x64-portable.zip`
- `installer/arx-0.1.0-windows-x64-setup.exe`
- `SHA256SUMS.txt`

The executable artifacts require WinFsp; they do not bundle or install its
kernel driver. These artifacts are unsigned. No signing certificate or private
key is included in the repository. Generated ZIP files are ignored by Git.

## Validation status

- The cross-platform Python and headless GUI regression suites pass in the
  development environment.
- A user-reported Windows run passed the native integration harness and built
  both packaging formats with Inno Setup 7. In that run, the external handle did
  not prevent unmount; explicit unmount preserved the unlocked session. This was
  not independently verified in the Linux development sandbox.
- Before calling the release final, rebuild the ARX-renamed artifacts and run
  `tests/manual_windows_release.ps1` plus the existing Stage 3C–3F and Stage 6
  native harnesses on Windows. Complete validation must cover mounting, WinFsp
  shutdown and asynchronous shutdown, and external-application handle behavior.
  The failed-unmount safety path remains covered by regression tests; final
  target-machine validation and signing approval remain pending.
- The Linux development sandbox cannot build the Windows executable artifacts;
  `packaging/build_windows.ps1` is the reproducible Windows build path. The
  Stage 6 native harness has not been run in this sandbox and requires Windows
  confirmation.

## Known limitations

- Files larger than 64 MiB cannot be opened for modification in the browser.
- External applications can retain WinFsp handles; close them before unmounting
  and use Refresh after external edits.
- Stage 5 rejects a second writable mount of the same vault. Independent
  writable mounts are not a coherent shared namespace and remain unsupported.
- WinFsp 1.10 rejects native directory replacement with open descendant handles
  before the ARX callback (Win32 error 5). The automated callback tests cover
  displaced directory-subtree handles; the native Stage 6 harness separately
  covers closed directory children and open file handles.
- Full Windows timestamp and attribute semantics remain unsupported.
