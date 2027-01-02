# ARX writable-mount milestones

This build preserves the stable open-handle identity, replacement handling,
delete-on-close lifecycle, and concurrent-access coordination from milestones
3D through 3F. Stage 3F adds Windows/WinFsp compatibility validation for
SetDelete, Cleanup, and Close ordering. Stage 4 adds cross-process metadata
transaction locking while keeping mount-only state explicitly process-local.
Filesystem Stage 5 rejects a second writable mount of the same vault; full
cross-process writable namespaces remain a later-stage limitation. Filesystem
Stage 6 adds atomic directory-subtree replacement without merging contents.

## GUI Stage 1 — Foundation

- Add a separate PySide6 desktop bootstrap and `arx-gui` entry point while
  preserving the existing `arx` CLI entry point and adding the explicit `arx-cli`
  alias.
- Add the main window, sidebar navigation, dashboard layout, dark navy/cyan
  theme, application-icon placeholder, and explicit empty state for unregistered
  vaults. Create, unlock, manager, and settings destinations are navigation
  placeholders only; this stage does not perform vault operations.
- Launch with `arx-gui` after installation or `python -m gui.main` from the
  checkout. Heavy vault operations remain assigned to later GUI stages and must
  use Qt workers rather than the UI thread.
- `tests/test_gui_foundation.py` covers bootstrap, empty-state rendering, and
  navigation with Qt's minimal test platform. `tests/test_gui_packaging.py`
  checks the entry point and packaged resources without requiring Qt. On hosts
  without Qt native libraries, the Qt test module is skipped explicitly.

## GUI Stage 2 — Vault Registry and Dashboard

- Add an existing vault folder through the dashboard folder picker. The registry
  persists absolute paths in a versioned JSON file under the platform user
  configuration directory; it never stores passwords, data keys, or encrypted
  key material.
- Dashboard cards show each vault name, full path, and current filesystem
  status. `Ready`, `Missing`, `Inaccessible`, and `Invalid` states are refreshed
  from disk without decrypting metadata or reading vault contents.
- Registration validates the existing `vault.key`, `vault.id`, `metadata.enc`,
  and `objects` structure. Duplicate and invalid registrations are rejected.
- Removing a vault removes only its registry entry after confirmation; vault
  files are never deleted by the GUI registry.
- Creation, authentication, mounting, and settings remain later-stage
  placeholders. Registry tests cover persistence, validation, removal, missing
  and inaccessible paths, and dashboard status updates.

## GUI Stage 3 — Vault Creation

- Add a Create Vault screen with an editable destination, folder picker, masked
  password and confirmation fields, and inline validation errors.
- GUI password policy requires at least 12 characters with a letter and a
  number, plus matching confirmation. Passwords are never written to the vault
  registry or application settings; fields are cleared after successful creation
  or cancellation.
- `CreateVaultWorker` runs the existing `Vault.create()` directly in a `QThread`,
  keeping Argon2/key wrapping and filesystem creation off the UI thread. Busy
  controls prevent duplicate submissions, and engine errors are shown inline so
  the form can be retried.
- Successful creation registers the new vault path and offers dashboard
  navigation. It does not authenticate, unlock, or mount the vault; those remain
  later-stage operations. Closing the main window is blocked while creation is
  active to avoid abandoning the worker.
- Tests cover password rules, invalid input, background-thread execution,
  successful registration, password clearing, and worker error recovery.

## GUI Stage 4 — Authentication and Unlocking

- Add an Unlock Vault screen with registered-vault selection and a masked
  password field. Dashboard cards also provide direct Unlock and Lock actions.
- `AuthenticateVaultWorker` runs `Vault.authenticate()` in a `QThread`; the
  engine remains responsible for password verification, failed-attempt counts,
  remaining-attempt messages, and lockout/destruction behavior. Errors are shown
  without reflecting the password or unexpected internals.
- Successful authentication creates an `UnlockedVault` session containing a
  mutable data key. The main window tracks independent sessions by vault path;
  passwords and keys are never written to the registry or application settings.
- Locking zeroizes the mutable key and releases the vault reference. Dashboard
  lock actions and deliberate window-close handling clear sessions; mounting is
  implemented in GUI Stage 5 below.
- Tests cover background authentication, engine error messages, password
  clearing, dashboard lock actions, and best-effort key zeroization.

## GUI Stage 5 — Drive-letter Mounting

- Replace the Vault Manager placeholder with a Windows-only drive-letter mount
  page. It lists unlocked sessions, accepts a mount point such as `V:`, and
  provides Mount and Unmount actions. The Unlock page links directly to this
  page; dashboard cards show mounted status and mount counts.
- `MountVaultWorker` and `UnmountVaultWorker` run the existing engine mount and
  `FileSystem.stop()` operations in `QThread` workers, keeping native WinFsp
  work off the UI thread. WinFsp is imported lazily, so non-Windows startup and
  tests do not require the Windows integration libraries.
- Mount records and drive assignments are held only in memory. Explicit
  unmount leaves the vault unlocked; duplicate GUI drive assignments and
  invalid drive-letter input are rejected. Failed mount startup makes a
  best-effort attempt to release the native filesystem handle.
- Locking a mounted vault and confirmed window shutdown request unmount first.
  The mutable session key is zeroized only after the unmount completes. If
  unmounting fails, the session and key remain intact and a close request is
  cancelled rather than risking an active mount.
- GUI tests use fake filesystem objects to cover background execution, drive
  validation, mount/unmount status, unmount-before-lock, shutdown cancellation,
  failed-unmount cleanup, and key zeroization. Actual drive-letter mounting and
  native WinFsp shutdown still require validation on the Windows target.

## GUI Stage 6 — Security Behavior Settings

- Replace the Settings placeholder with a security preferences page. The
  default inactivity auto-lock is 5 minutes; Off, 15-minute, and 30-minute
  choices are also available. Keyboard, mouse, and wheel activity resets the
  timer, and changing the timeout applies immediately after saving.
- Preferences are stored in a separate versioned `security.json` file under the
  platform user configuration directory. The store validates its contents and
  uses atomic replacement. It contains no passwords, data keys, vault paths, or
  unlocked-session state.
- Automatic locking can unmount mounted vaults before clearing their keys (the
  default), or skip mounted vaults and leave them unlocked. The unmount-first
  option uses the existing worker lifecycle: a key is zeroized only after
  `FileSystem.stop()` completes, and a failed unmount preserves the session and
  requires an explicit retry. Auto-lock also waits for in-flight authentication
  or mount operations rather than clearing keys underneath them.
- Tests cover preference persistence and validation, timer setup and activity
  reset, automatic locking, deferred mount handling, mounted-vault cleanup
  ordering, and failed-unmount safety. Native Windows mounting remains a separate
  integration validation requirement.

## GUI Stage 7 — Mounted File Browser

- Add a File Browser destination and a Vault Manager **Browse files** action for
  mounted vaults. The browser lists immediate files and folders, supports Up and
  double-click navigation, and provides Plain text and Hex editor modes. UTF-8,
  BOM-marked Unicode, and common Windows text encodings are preserved on save;
  binary data remains hex by default.
- Add **Open externally** for the OS default application and **Open with…** for
  a user-selected executable. Both use validated mounted paths and pass arguments
  without a shell. External applications may keep WinFsp handles open, so the
  browser tells the user to refresh after changes and close them before unmounting.
- File operations run in a `QThread` through the active mounted drive, rather
  than bypassing the ARX namespace through direct metadata calls. Create file,
  create folder, edit/save, rename, and delete are supported. Edits use a
  temporary file and atomic replacement; renames do not overwrite an existing
  destination. Delete requires confirmation, and folder deletion explicitly
  includes its contents. Symlink and reparse-point components are rejected.
- Browser reads and edits are bounded to 64 MiB. Only one file operation runs at
  a time. Locking, explicit unmounting, lock-all/auto-lock, mounting, and window
  close wait for or reject work while a file operation is active, preserving the
  Stage 5 unmount-before-key-clearing lifecycle.
- Tests cover mounted-root CRUD and navigation, unsafe paths, size limits,
  symlink rejection, background execution, text/hex mode conversion and encoding
  round-trips, external application requests, browser editing/rename/delete
  flows, and lock/unmount/close blocking. A Windows 11 harness reported native
  text editing and external-handle unmount behavior passing; final validation of
  the ARX-renamed release artifacts remains pending.

## GUI Stage 8 — Packaging and Release Preparation

- Set the release-candidate version to 0.1.0 and prepare unsigned Python wheel,
  portable Windows ZIP, and Inno Setup installer outputs. The Windows build uses
  PyInstaller for separate `arx-gui.exe` and `arx-cli.exe` executables and includes
  Qt resources and lazy WinFsp imports. Generated artifacts and checksums are
  written under `dist/` and are not committed; all ZIP files are ignored.
- Add `packaging/build_windows.ps1`, PyInstaller specs, and `packaging/windows/arx.iss`
  for reproducible Windows builds with Inno Setup 7 (or 6). WinFsp 2022 (1.10) or
  newer remains an external prerequisite; the application packages do not install
  its driver.
- Add `RELEASE_NOTES.md`, release documentation, and `tests/manual_windows_release.ps1`
  with a disposable vault and an external helper holding a real mounted-file
  handle. The harness checks plaintext editing and failed-unmount key preservation,
  then retries cleanup after the handle closes.
- A user-reported Windows run passed packaging with Inno Setup 7 and the native
  integration harness. The ARX-renamed artifacts still require a final rebuild
  and target-machine validation, including WinFsp shutdown/asynchronous shutdown
  and external-handle behavior; signing remains separate and unsigned.

## Rename, replacement, and handle identity

- A logical vault entry has an identity separate from its encrypted object ID.
  Writing or flushing a file creates a new encrypted object generation without
  changing the logical file identity.
- Renaming a file or directory updates the shared logical nodes seen by all
  existing handles. Handles for files inside a renamed directory therefore
  continue to read, write, query, rename, and delete the correct entry.
- File index numbers are derived from logical identity rather than pathname,
  so they remain stable across renames and remounts.
- Replacing a file detaches only the displaced destination node. Its existing
  handles retain the old node and encrypted object and can still read the old
  contents. Source handles follow the source file to the destination.
- A stale handle to a replaced or deleted node cannot rename, flush, change
  metadata, or delete a new occupant of its old pathname.
- Identities are stored as an optional `identity` field in the existing
  encrypted `file_info` records. Older vault metadata is accepted and is
  upgraded with identities when it is next written; object-index entries keep
  their existing string-or-dictionary representation.

## Encrypted-object lifetime

- Delete and replacement remove names from authenticated metadata immediately,
  but do not unlink an encrypted object while an existing handle can use it.
- Object references are released by `Close`, not by `Cleanup`; WinFsp permits
  further operations after cleanup.
- Retired object generations remain available until the final handle associated
  with their logical write state closes. The adapter then unlinks pending
  objects that are no longer referenced by the live namespace, an open state,
  or a peer mount in the same process. If a peer has retained objects,
  mount-time orphan collection is deferred rather than risking its handles.
- A successful Windows `unlink` is not treated as proof that the name is gone:
  delete-pending files can remain listed until their last handle closes. The
  adapter verifies the directory entry and retains the pending marker when it
  is still listed, allowing a later retry instead of forgetting the object.
- Debug mounts additionally emit `ARX:object-delete` records for pending
  generations. They distinguish open-handle, live-namespace, open-state, and
  peer-reference guards from the actual `unlink` result, including the Windows
  error code when deletion is denied and a `delete-pending` result when the
  name remains listed. These records are diagnostic only.
- Metadata writes continue to use the authenticated temporary-file + atomic
  replacement path. No plaintext staging files are created.

## Delete-on-close lifecycle (Stage 3D)

- `SetDelete(true)` and `SetDelete(false)` are handled by WinFsp instead of
  relying only on the `CanDelete` fallback. Delete requests belong to the
  logical node, so they follow renames and cannot mark a replacement that
  later occupies the same pathname.
- `FILE_DELETE_ON_CLOSE` is honored for both new and existing files and for
  empty directories. A request without `FspCleanupDelete` is completed after
  the last local cleanup, with `Close` providing a fallback when notifications
  are coalesced. Existing handles can still read the retired encrypted object
  until their own final close.
- An explicit POSIX `FspCleanupDelete` retains the Stage 3C behavior: the
  visible name is detached at Cleanup while other handles keep the old node
  readable. Object unlinking still waits for the final handle and peer
  references.
- `SetDelete(false)` cancels a pending request before Cleanup. A delete-pending
  pathname cannot be reopened or recreated until the old node is detached.
  Cleanup and Close on an already detached handle are safe no-ops for the live
  namespace.
- Delete validation rejects the vault root and non-empty directories. Stage
  3D adds callback-level regression coverage and `tests/manual_stage3d.ps1`;
  Stage 3F adds `tests/manual_stagef.ps1` for actual WinFsp SetDelete/Cleanup/
  Close ordering validation.

## Concurrent access and consistency (Stage 3E)

- All `Vault` metadata read-modify-write transactions for one vault path use a
  shared process-local reentrant lock. Separate `Vault` instances and mount
  adapters in the same Python process therefore cannot overwrite each other's
  metadata updates. Metadata is still written through the authenticated
  temporary-file + atomic replacement path.
- Mount adapters for the same vault share the logical namespace, open-handle
  references, pending object deletions, and file write states. A peer mount
  sees creates, renames, replacements, and deletes through the other mount;
  existing handles retain their Stage 3D identity and object-lifetime guards.
- File handles for one logical entry share their edit buffer. Disjoint writes
  are preserved, and overlapping writes use last-write-wins ordering. A flush
  persists the shared buffer rather than allowing an older independent buffer
  to overwrite a newer peer write.
- A mount created while peer handles are open joins that live shared state. An
  idle remount rebuilds its namespace from current encrypted metadata. This
  namespace and its open-handle/write-state coordination remain process-local;
  Stage 4 separately serializes metadata transactions across Python processes.
- The callback-level tests cover peer namespaces, disjoint and overlapping
  writes, and serialized metadata transactions. `tests/manual_stage3e.ps1`
  adds Windows checks for concurrent positioned writes, stale flush ordering,
  retired-object lifetime, and pending-delete retries. The manual harness runs
  against one mounted vault; it does not treat two separate CLI mount processes
  as shared-state peers. These checks do not replace the Stage 3F Windows/WinFsp
  validation in `tests/manual_stagef.ps1`.

## Windows compatibility validation (Stage 3F)

- `tests/manual_stagef.ps1` exercises node-level `SetDelete` without
  `FspCleanupDelete`, `SetDelete(false)` cancellation, explicit POSIX disposition
  deletion, `FILE_FLAG_DELETE_ON_CLOSE` creation/open, and empty-directory
  delete-on-close.
- WinFsp rejects `FILE_DISPOSITION_ON_CLOSE` with `STATUS_NOT_SUPPORTED`; the
  harness therefore tests an existing file's `FILE_FLAG_DELETE_ON_CLOSE` through
  the supported Windows Cleanup/Close path without that disposition API.  The
  callback regression separately forces the missing-Cleanup Close fallback;
  the Windows harness does not claim to suppress Cleanup on the driver's behalf.
- Object assertions use a persistent control-file read/close to retry pending
  Windows delete-pending unlinks after asynchronous Dispose/Cleanup/Close
  completion. Capture the mount with `--debug` when diagnosing callback order;
  harness success does not replace review of the `ARX:cleanup`, `ARX:close`, and
  `ARX:object-delete` traces.
- This is a manual Windows compatibility test. It is not executed by the Linux
  callback suite. The complete Stage 3F harness passed on the target Windows
  machine; Stage 4 cross-process metadata locking is separate work.

## Cross-process metadata locking (Stage 4)

- Vault metadata read-modify-write methods use a reentrant process mutex plus
  an operating-system file lock. Separate Python processes therefore cannot
  interleave authenticated metadata read-modify-write transactions, and nested
  Vault calls do not reacquire the operating-system lock recursively.
- The persistent lock file is a sibling named `.<vault-name>.arx.lock`. It is
  not replaced by encrypted-metadata replacement or removed by vault
  destruction, so waiters always lock the same inode. The operating system
  releases the lock when a process exits; a crashed writer does not leave a
  stale lock file that blocks later writers.
- Mount initialization takes the same lock while taking its metadata snapshot
  and performing the mount-time orphan scan. Encrypted metadata still uses a
  unique temporary file, `fsync`, and atomic `os.replace`.
- `tests/test_vault_locking.py` verifies exclusion between spawned processes
  and preserves concurrent metadata creations. Run it on Windows as well as
  Linux; the lock uses `fcntl.flock` on POSIX and `msvcrt.locking` on Windows.
- `tests/manual_stage4.ps1` is a self-contained direct-`Vault` harness. It
  creates a disposable vault, checks nested reentrant exclusion between
  spawned Python processes, and verifies that concurrent creators preserve
  both metadata updates. It does not require a WinFsp mount; run it on Windows
  to exercise `msvcrt.locking`, and use `-KeepArtifacts` to retain the encrypted
  test vault for diagnosis. `-Mount` and `-VaultObjects` are accepted only for
  compatibility with earlier harness command lines; they do not select a target
  and produce a warning because Stage 4 always uses its disposable vault.
- This stage serializes metadata transactions on local vault storage. It does
  not provide a distributed lock, a shared cross-process namespace, a shared
  open-handle registry, or coordinated write buffers. Stage 5 enforces the
  single-writable-mount policy described below; full shared writable namespaces
  remain unsupported. Mount-time orphan collection and final-close unlinking
  remain process-local.

## Filesystem Stage 5 — Writable-mount exclusion

- `app/mount_lock.py` adds a persistent sibling lock file named
  `.<vault-name>.writable.arx.lock`. `mount_vault()` acquires a non-blocking
  exclusive lease before constructing the WinFsp adapter. A second writable
  mount of the same vault is rejected with a clear error instead of allowing
  independent namespaces and write buffers to diverge.
- The lease is released only after `FileSystem.stop()` succeeds. A failed native
  stop retains it, preserving the existing failed-unmount safety rule. Mount
  startup cleanup releases the lease after a successful cleanup stop; a failed
  cleanup stop remains conservative and requires explicit recovery.
- The lock uses `msvcrt.locking` on Windows and `fcntl.flock` on POSIX. The
  process-local registry also rejects duplicate mounts in one Python process,
  and the at-fork hook prevents children from inheriting the parent's lease.
  The lock file is intentionally not removed on release, avoiding inode races
  with waiters.
- `tests/test_writable_mount.py` covers same-process exclusion, spawned-process
  exclusion, persistent lock-file reuse, and reacquisition after release.
  `tests/test_filesystem_handles.py` covers the `mount_vault()` boundary,
  startup-failure cleanup, successful stop, and failed-stop lease retention.
- Full coherent concurrent writable mounts, shared open-handle registries,
  coordinated write buffers, and cross-process orphan/final-close coordination
  remain later-stage work. Direct `ARXOperations` callback tests are not native
  mounts and do not replace Windows integration validation.

### Manual Stage 5 confirmation on Windows

Use a disposable vault, not an existing vault. In one terminal, start a writable
mount and leave it running:

```powershell
arx-cli mount ".\Vault" "V:"
```

In a second terminal, attempt to mount the same vault at another drive letter:

```powershell
arx-cli mount ".\Vault" "W:"
```

The second command should fail with `This vault already has a writable mount`.
Press Ctrl+C in the first terminal to unmount it, then rerun the second command;
it should now mount successfully. Stop that mount with Ctrl+C as well. The
persistent lock file may remain beside the vault, but it must not block the next
mount after a successful unmount.

## Filesystem Stage 6 — Directory move and replacement

- `Vault.rename_path()` now supports atomic replacement of a directory subtree
  when `replace_existing=True`, including a non-empty destination directory.
  Replacement never merges directories: the source subtree replaces the entire
  destination subtree in one encrypted-metadata transaction.
- Without the replace flag, an existing destination remains a collision. File /
  directory type mismatches and overlapping source/destination subtrees are
  rejected before metadata is changed. Displaced object IDs are returned so
  open handles can retain the old encrypted generations.
- `ARXOperations.rename()` detaches only displaced destination nodes. New
  lookups see the source subtree, while old file handles continue reading their
  displaced contents until their final close. Failed replacement attempts leave
  both source and destination attached and unchanged.
- `tests/test_vault_namespace.py` covers non-empty subtree replacement,
  displaced IDs, identity/file-info movement, no-replace rollback, type
  mismatches, and overlapping paths. `tests/test_filesystem_handles.py` covers
  callback behavior, explicit replace requirements, old-handle reads, and final
  handle object reclamation.
- `tests/manual_stage6.ps1` provides a native Windows check using the existing
  Stage 3C POSIX `RenameInfoEx` helper. Mount a disposable vault, then run:
  ```powershell
  powershell -ExecutionPolicy Bypass -File .\tests\manual_stage6.ps1 -Mount "V:"
  ```
  The harness checks no-replace rejection, non-empty subtree replacement with
  closed destination children, and native file replacement with open
  destination handles. Add `-VaultObjects` if the vault is not `.\Vault`, and
  `-KeepArtifacts` to retain its test directory for diagnosis. WinFsp 1.10
  rejects native directory replacement with open child handles before the ARX
  callback; displaced directory-subtree handles are covered by the callback
  tests in `tests/test_filesystem_handles.py`.

## Supported operations

- Rename files and directories, including case-only renames and full subtrees.
- Replace an existing file or directory subtree when WinFsp requests replacement,
  including non-empty directories. Replacement is atomic and does not merge
  directory contents.
- Delete files and empty directories, including `FILE_DELETE_ON_CLOSE`;
  non-empty directory deletion is rejected.
- Delete or rename an empty directory that exists only as an implicit parent in
  older vault metadata.
- Keep old encrypted objects available to already-open handles after unlink or
  replacement.

## Windows POSIX rename requirement

- The mount enables WinFsp's `SupportsPosixUnlinkRename` mode before creating
  the filesystem. WinFsp 2022 (1.10) or newer and Windows 10 1607 or newer are
  required for the extended POSIX unlink/rename APIs.
- Legacy `MoveFile`/`File.Delete` calls can still be rejected while another
  handle is open. POSIX-aware clients must use `FileRenameInfoEx` with
  `FILE_RENAME_POSIX_SEMANTICS` (and `FILE_RENAME_REPLACE_IF_EXISTS` for
  replacement), or `FileDispositionInfoEx` with
  `FILE_DISPOSITION_POSIX_SEMANTICS` for delete.
  All handles must permit `FILE_SHARE_DELETE` and the source handle must request
  `DELETE` (`0x00010000`); `SYNCHRONIZE` (`0x00100000`) does not authorize
  rename or delete operations. For POSIX disposition deletion, close the handle
  that issued the disposition to remove the visible pathname; other open handles
  remain valid until they are closed.
- `tests/manual_stage3c.ps1` exercises these extended APIs, including a nested
  file handle across a directory rename and final-handle-close object
  reclamation. Its object assertions wait for a stable snapshot and the expected
  written-generation size because file creation and handle disposal can return
  before WinFsp finishes Cleanup/Close. Restart an existing mount after updating
  the source so the new volume flags take effect.
- For a diagnostic rerun, mount with `arx-cli mount ".\Vault" "V:" --debug`.
  This sends WinFsp's debug log and `ARX:` callback entries/failures to the
  mount console. The manual harness also prints the volume's POSIX support
  flag before the first extended rename.
- Capture the mount and harness output separately, and run only one Stage 3C
  harness against the mount at a time. `ARX-HARNESS:` records carry the run ID,
  PowerShell PID, raw handle value, assertion result, and explicit
  `dispose-begin`/`dispose-end` markers. In debug mounts, `ARX:interop` records
  correlate WinFsp's CFFI descriptor with the adapter's monotonic `open_id`;
  `ARX:` callback records also include that ID and the Stage 3C run marker.
  These IDs are diagnostic only and do not change handle lifetime behavior.

## Still intentionally unsupported

- Moving a file onto a directory or replacing across file/directory types.
- Merging directory contents during a rename or replacement.
- Rename/delete of the vault root.
- Full Windows timestamp and attribute semantics.
- Fully coherent concurrent writable mounts in separate processes. Stage 5
  rejects a second writable mount of the same vault; shared namespaces, open
  handles, write buffers, and final-close coordination remain process-local.
- Native WinFsp 1.10 directory replacement with open descendant handles is
  rejected by the FSD before the ARX rename callback (Win32 error 5). The
  callback-level displaced-handle behavior remains covered by automated tests;
  the native Stage 6 harness tests closed destination children and separately
  tests open file handles.
- Files larger than 64 MiB when opened for modification (existing RAM-buffer
  limit).

## Upgrade and test

1. Unmount the vault and back up the project and vault.
2. Replace the project source with this build; do not replace or recreate the
   vault directory.
3. On Windows, install WinFsp 2022 (1.10) or newer (including its developer
   files) before running `pip install -e .` if needed. The `winfspy` and
   `pywin32` dependencies are Windows-only.
4. Run `python -m pytest -q` for the metadata, crypto/path, handle-lifetime,
   delete-on-close, Stage 3E concurrency, Stage 4 cross-process locking,
   Stage 5 writable-mount exclusion, Stage 6 directory replacement, and
   manual-harness regression tests. On Windows, also run
   `python -m pytest -q tests/test_vault_locking.py tests/test_writable_mount.py`
   to exercise the Windows file-lock backends.
5. On Windows, run the extended-API Stage 3C, Stage 3D, Stage 3E, and Stage 3F
   manual harnesses against a disposable vault, one harness at a time:
   ```powershell
   powershell -ExecutionPolicy Bypass -File .\tests\manual_stage3c.ps1 `
     -Mount "V:" -VaultObjects ".\Vault\objects"
   powershell -ExecutionPolicy Bypass -File .\tests\manual_stage3d.ps1 `
     -Mount "V:" -VaultObjects ".\Vault\objects"
   powershell -ExecutionPolicy Bypass -File .\tests\manual_stage3e.ps1 `
     -Mount "V:" -VaultObjects ".\Vault\objects"
   powershell -ExecutionPolicy Bypass -File .\tests\manual_stagef.ps1 `
     -Mount "V:" -VaultObjects ".\Vault\objects"
   ```
   The Stage 3D harness covers create/open with `FILE_FLAG_DELETE_ON_CLOSE`,
   delete cancellation, rename-before-close, empty-directory deletion, and
   final-handle object reclamation. The Stage 3E harness covers concurrent
   disjoint writes, overlapping writes with stale flush ordering, retired
   object retention until the final handle closes, and subsequent cleanup
   retries for Windows delete-pending objects. The Stage 3F harness validates
   node-level SetDelete, cancellation, explicit POSIX deletion, delete-on-close,
   and existing-file Cleanup/Close behavior through the actual Windows driver.
   Run the Stage 4 direct-process harness separately; it does not need a mount:
   ```powershell
   powershell -ExecutionPolicy Bypass -File .\tests\manual_stage4.ps1
   ```
   Add `-KeepArtifacts` to retain its disposable encrypted vault for diagnosis.
   If reusing the earlier `-Mount`/`-VaultObjects` arguments, the harness warns
   that they are compatibility-only; omit them for the direct-process test.
   For the Stage 6 directory replacement check, run the native harness against
   the same disposable mount:
   ```powershell
   powershell -ExecutionPolicy Bypass -File .\tests\manual_stage6.ps1 -Mount "V:"
   ```
6. Unmount and remount; confirm rename/delete results and logical identities
   persist. Use the extended-API harness for open-handle cases: legacy
   `MoveFile`/`File.Delete` calls can be rejected by Windows even when the
   adapter's callback-level tests pass.

The Python test suite and local callback smoke tests pass, and the complete
Stage 3F Windows manual harness passed on the target machine. Stage 4 adds
cross-process metadata locking; Filesystem Stage 5 adds writable-mount
exclusion, and Filesystem Stage 6 adds atomic directory-subtree replacement.
Full independent-mount namespace and write-buffer coordination remain later-stage
limitations. Native WinFsp directory replacement with open descendant handles
is a driver-level limitation; Stage 6 does not claim to bypass that check.
