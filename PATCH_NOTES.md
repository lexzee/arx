# Lexzee Vault writable-mount milestone 2

This build adds rename and delete support on top of writable milestone 1.

## Supported operations

- Rename files, including case-only renames.
- Rename directories, including their full subtree and explicit empty directories.
- Replace an existing file when WinFsp requests replacement.
- Replace an existing empty directory with another empty directory.
- Delete files.
- Delete empty directories; non-empty directory deletion is rejected.
- Delete or rename an empty directory that exists only as an implicit parent in older vault metadata.
- Keep old encrypted objects available to already-open handles after unlink or replacement.

## Encrypted-storage behaviour

- Names and directory structure remain inside authenticated encrypted metadata.
- Rename is a metadata-only atomic update. File contents are not decrypted or re-encrypted.
- Delete removes the name from encrypted metadata. Its encrypted object is retained as an orphan until the next mount, when the mount process collects objects no longer referenced by metadata. This avoids breaking handles that were already open when a file was deleted or replaced.
- Metadata writes use the existing encrypted temporary-file + atomic replacement path.
- No plaintext staging files are created.

## Still intentionally unsupported

- Moving a file or directory onto a non-empty directory.
- Replacing a non-empty directory.
- Rename/delete of the vault root.
- Full Windows timestamp and attribute semantics.
- Concurrent independent write handles to the same file.
- Files larger than 64 MiB when opened for modification (existing RAM-buffer limit).

## Upgrade and test

1. Unmount the vault.
2. Back up the project and vault.
3. Replace the project source with this build; do not replace or recreate the vault directory.
4. Run `pip install -e .` if needed.
5. Test on a disposable vault first:
   - Create `V:\docs\a.txt` and write content.
   - Rename it to `V:\docs\b.txt`.
   - Rename `V:\docs` to `V:\archive`.
   - Delete `V:\archive\b.txt`.
   - Confirm deleting a non-empty directory is refused.
   - Unmount and remount; confirm the rename/delete results persist.

The Python test suite and local callback smoke tests pass. The actual WinFsp driver integration still needs confirmation on the target Windows machine.
