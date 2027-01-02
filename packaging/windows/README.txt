ARX 0.1.0 — unsigned Windows release candidate

Prerequisites
- 64-bit Windows 10 version 1607 or newer.
- WinFsp 2022 (1.10) or newer, including its developer files.
- The portable ZIP and installer contain the application executables, but they
  do not install the WinFsp kernel driver. Install WinFsp before mounting a vault.

Portable ZIP
1. Extract the ZIP to a folder you can write to.
2. Install WinFsp if it is not already installed.
3. Run arx-gui.exe for the desktop application or arx-cli.exe for the CLI.

Installer
Run arx-0.1.0-windows-x64-setup.exe. The installer uses a per-user
Program Files location and offers to launch the ARX desktop application afterward.
The release build supports Inno Setup 7, with Inno Setup 6 as a fallback.

Python wheel
For development or a Python-based installation, run:
  py -m pip install arx-0.1.0-py3-none-any.whl
  arx-gui
  arx-cli --help
The original arx command remains available as a CLI alias.

Validation status
This is an unsigned release candidate. Native Windows mounting, WinFsp shutdown
and asynchronous shutdown, and external-application handle behavior must be
validated on the Windows target before calling it a final release. See RELEASE_NOTES.md and the Windows harness
documentation in the source repository.
