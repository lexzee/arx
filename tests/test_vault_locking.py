"""Cross-process tests for Vault metadata coordination."""
from __future__ import annotations

import multiprocessing as mp
from pathlib import Path

from app.crypto import encrypt_metadata, generate_data_key
from app.vault import Vault, vault_lock


def make_vault(path: Path):
    objects = path / "objects"
    objects.mkdir(parents=True)
    vault_id = "0" * 32
    (path / "vault.id").write_text(vault_id, encoding="utf-8")
    vault = Vault(path)
    data_key = generate_data_key()
    (path / "metadata.enc").write_bytes(
        encrypt_metadata(
            {"format": 1, "objects": {}, "directories": []},
            data_key,
            vault_id,
        )
    )
    return vault, data_key


def acquire_lock_worker(path: str, acquired) -> None:
    vault = Vault(Path(path))
    with vault_lock(vault):
        acquired.set()


def create_file_worker(path: str, data_key: bytes, name: str, barrier) -> None:
    vault = Vault(Path(path))
    barrier.wait(timeout=10)
    vault.create_file(name, data_key)


def test_lock_excludes_another_process(tmp_path):
    vault, _data_key = make_vault(tmp_path / "vault")
    context = mp.get_context("spawn")
    acquired = context.Event()
    process = context.Process(
        target=acquire_lock_worker,
        args=(str(vault.path), acquired),
    )

    process_started = False
    try:
        with vault_lock(vault):
            # An inner acquisition must not release the outer OS lock.
            with vault_lock(Vault(vault.path)):
                pass
            process.start()
            process_started = True
            assert not acquired.wait(0.2), (
                "A second process entered the vault lock while it was held"
            )
        assert acquired.wait(5), "The child did not acquire the released lock"
    finally:
        if process_started:
            process.join(5)
            if process.is_alive():
                process.terminate()
                process.join(5)

    assert process.exitcode == 0


def test_concurrent_processes_preserve_metadata_updates(tmp_path):
    vault, data_key = make_vault(tmp_path / "vault")
    context = mp.get_context("spawn")
    barrier = context.Barrier(2)
    names = ("first.txt", "second.txt")
    processes = [
        context.Process(
            target=create_file_worker,
            args=(str(vault.path), data_key, name, barrier),
        )
        for name in names
    ]

    for process in processes:
        process.start()
    for process in processes:
        process.join(15)
        if process.is_alive():
            process.terminate()
            process.join(5)
        assert process.exitcode == 0

    metadata = vault._load_metadata(data_key)
    assert set(metadata["objects"]) == set(names)
