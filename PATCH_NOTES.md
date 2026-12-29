# Lexzee Vault writable-mount milestone 3C

This build adds stable open-handle identity on top of the writable rename and
delete support from milestone 2.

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
- Metadata writes continue to use the authenticated temporary-file + atomic
  replacement path. No plaintext staging files are created.

## Supported operations

- Rename files and directories, including case-only renames and full subtrees.
- Replace an existing file when WinFsp requests replacement, or replace an
  existing empty directory with another empty directory.
- Delete files and empty directories; non-empty directory deletion is rejected.
- Delete or rename an empty directory that exists only as an implicit parent in
  older vault metadata.
- Keep old encrypted objects available to already-open handles after unlink or
  replacement.

## Still intentionally unsupported

- Moving a file or directory onto a non-empty directory.
- Replacing a non-empty directory.
- Rename/delete of the vault root.
- Full Windows timestamp and attribute semantics.
- Concurrent independent write handles to the same file.
- Files larger than 64 MiB when opened for modification (existing RAM-buffer
  limit).

## Upgrade and test

1. Unmount the vault and back up the project and vault.
2. Replace the project source with this build; do not replace or recreate the
   vault directory.
3. Run `pip install -e .` if needed.
4. Run `python -m pytest -q` for the metadata, crypto/path, and callback-level
   handle-lifetime tests.
5. Test on a disposable vault first:
   - Create `V:\docs\a.txt` and write content.
   - Open it and rename `V:\docs` to `V:\archive` through another handle.
   - Confirm the original handle still reads and writes `archive\a.txt`.
   - Replace a file while its destination is open and confirm the old handle
     still reads the old contents.
   - Delete a file with multiple handles open and confirm its encrypted object
     remains until the final handle closes.
   - Unmount and remount; confirm rename/delete results and logical identities
     persist.

The Python test suite and local callback smoke tests pass. Actual WinFsp driver
integration still needs confirmation on the target Windows machine.
