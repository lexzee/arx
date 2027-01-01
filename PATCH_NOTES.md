# Lexzee Vault writable-mount milestone 3F

This build preserves the stable open-handle identity, replacement handling,
delete-on-close lifecycle, and process-local concurrent-access coordination from
milestones 3D and 3E. Stage 3F adds Windows/WinFsp compatibility validation for
SetDelete, Cleanup, and Close ordering.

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
  idle remount rebuilds its namespace from current encrypted metadata. The
  process-local coordination is not a cross-process or distributed lock; separate
  Python processes must not concurrently modify the same vault.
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
  callback suite, and Stage 4 security hardening remains separate work.

## Supported operations

- Rename files and directories, including case-only renames and full subtrees.
- Replace an existing file when WinFsp requests replacement, or replace an
  existing empty directory with another empty directory.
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
- For a diagnostic rerun, mount with `arx mount ".\Vault" "V:" --debug`.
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

- Moving a file or directory onto a non-empty directory.
- Replacing a non-empty directory.
- Rename/delete of the vault root.
- Full Windows timestamp and attribute semantics.
- Cross-process concurrent modification of the same vault (the Stage 3E lock is
  process-local).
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
   delete-on-close, Stage 3E concurrency, and manual-harness regression tests.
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
   and the ON_CLOSE/Close fallback through the actual Windows driver.
6. Unmount and remount; confirm rename/delete results and logical identities
   persist. Use the extended-API harness for open-handle cases: legacy
   `MoveFile`/`File.Delete` calls can be rejected by Windows even when the
   adapter's callback-level tests pass.

The Python test suite and local callback smoke tests pass. Run
`tests/manual_stagef.ps1` on the target Windows machine to confirm WinFsp driver
integration and SetDelete/Cleanup/Close ordering. Stage 4 security hardening
remains separate work.
