import os
import struct, json
from pathlib import Path

from argon2.low_level import Type, hash_secret_raw
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM


MAGIC = b"LXVAULT1"
METADATA_MAGIC = b"LXVMETA1"
SALT_SIZE = 16
NONCE_SIZE = 12
KEY_SIZE = 32

ARGON_TIME_COST = 3
ARGON_MEMORY_COST = 65536
ARGON_PARALLELISM = 4

CHUNK_SIZE = 1024 * 1024


class VaultCryptoError(Exception):
    pass


def derive_key(password: str, salt: bytes) -> bytes:
    if not password:
        raise ValueError("Password cannot be empty")

    return hash_secret_raw(
        secret=password.encode("utf-8"),
        salt=salt,
        time_cost=ARGON_TIME_COST,
        memory_cost=ARGON_MEMORY_COST,
        parallelism=ARGON_PARALLELISM,
        hash_len=KEY_SIZE,
        type=Type.ID,
    )


def generate_data_key() -> bytes:
    return AESGCM.generate_key(bit_length=256)


def wrap_data_key(password: str, data_key: bytes) -> bytes:
    salt = os.urandom(SALT_SIZE)
    nonce = os.urandom(NONCE_SIZE)

    wrapping_key = derive_key(password, salt)
    encrypted_key = AESGCM(wrapping_key).encrypt(
        nonce,
        data_key,
        MAGIC,
    )

    return MAGIC + salt + nonce + encrypted_key


def unwrap_data_key(password: str, wrapped: bytes) -> bytes:
    expected_size = len(MAGIC) + SALT_SIZE + NONCE_SIZE + 48

    if len(wrapped) != expected_size or not wrapped.startswith(MAGIC):
        raise VaultCryptoError("Invalid vault key file")

    offset = len(MAGIC)

    salt = wrapped[offset:offset + SALT_SIZE]
    offset += SALT_SIZE

    nonce = wrapped[offset:offset + NONCE_SIZE]
    offset += NONCE_SIZE

    encrypted_key = wrapped[offset:]

    wrapping_key = derive_key(password, salt)

    try:
        return AESGCM(wrapping_key).decrypt(
            nonce,
            encrypted_key,
            MAGIC,
        )
    except InvalidTag as exc:
        raise VaultCryptoError("Incorrect password or damaged key file") from exc


def encrypt_file(source: Path, destination: Path, data_key: bytes) -> None:
    """
    Encrypts a file in independently authenticated chunks.

    Each chunk uses a distinct nonce. The chunk index is authenticated
    as associated data to prevent reordering.
    """
    aes = AESGCM(data_key)
    nonce_prefix = os.urandom(8)

    with source.open("rb") as src, destination.open("xb") as dst:
        dst.write(MAGIC)
        dst.write(nonce_prefix)

        chunk_index = 0

        while True:
            plaintext = src.read(CHUNK_SIZE)

            if not plaintext:
                break

            nonce = nonce_prefix + struct.pack(">I", chunk_index)
            aad = MAGIC + struct.pack(">I", chunk_index)

            ciphertext = aes.encrypt(nonce, plaintext, aad)

            dst.write(struct.pack(">I", len(ciphertext)))
            dst.write(ciphertext)

            chunk_index += 1

        dst.write(struct.pack(">I", 0))


def decrypt_file(source: Path, destination: Path, data_key: bytes) -> None:
    aes = AESGCM(data_key)

    with source.open("rb") as src, destination.open("xb") as dst:
        if src.read(len(MAGIC)) != MAGIC:
            raise VaultCryptoError("Invalid encrypted file")

        nonce_prefix = src.read(8)

        if len(nonce_prefix) != 8:
            raise VaultCryptoError("Truncated encrypted file")

        chunk_index = 0

        while True:
            length_bytes = src.read(4)

            if len(length_bytes) != 4:
                raise VaultCryptoError("Truncated encrypted file")

            chunk_length = struct.unpack(">I", length_bytes)[0]

            if chunk_length == 0:
                if src.read(1):
                    raise VaultCryptoError("Unexpected trailing data")
                break

            if chunk_length > CHUNK_SIZE + 16:
                raise VaultCryptoError("Invalid chunk size")

            ciphertext = src.read(chunk_length)

            if len(ciphertext) != chunk_length:
                raise VaultCryptoError("Truncated encrypted chunk")

            nonce = nonce_prefix + struct.pack(">I", chunk_index)
            aad = MAGIC + struct.pack(">I", chunk_index)

            try:
                plaintext = aes.decrypt(nonce, ciphertext, aad)
            except InvalidTag as exc:
                raise VaultCryptoError(
                    f"Authentication failed for chunk {chunk_index}"
                ) from exc

            dst.write(plaintext)
            chunk_index += 1



def encrypt_bytes(plaintext: bytes, destination: Path, data_key: bytes) -> None:
    """Write bytes using the same authenticated chunk format as encrypt_file."""
    aes = AESGCM(data_key)
    nonce_prefix = os.urandom(8)

    with destination.open("xb") as dst:
        dst.write(MAGIC)
        dst.write(nonce_prefix)

        for chunk_index, start in enumerate(range(0, len(plaintext), CHUNK_SIZE)):
            chunk = plaintext[start:start + CHUNK_SIZE]
            nonce = nonce_prefix + struct.pack(">I", chunk_index)
            aad = MAGIC + struct.pack(">I", chunk_index)
            ciphertext = aes.encrypt(nonce, chunk, aad)
            dst.write(struct.pack(">I", len(ciphertext)))
            dst.write(ciphertext)

        dst.write(struct.pack(">I", 0))
        dst.flush()
        os.fsync(dst.fileno())


def decrypt_bytes(source: Path, data_key: bytes) -> bytes:
    """Authenticate and decrypt an encrypted object into memory."""
    aes = AESGCM(data_key)
    output = bytearray()

    with source.open("rb") as src:
        if src.read(len(MAGIC)) != MAGIC:
            raise VaultCryptoError("Invalid encrypted file")

        nonce_prefix = src.read(8)
        if len(nonce_prefix) != 8:
            raise VaultCryptoError("Truncated encrypted file")

        chunk_index = 0
        while True:
            raw_length = src.read(4)
            if len(raw_length) != 4:
                raise VaultCryptoError("Truncated encrypted file")

            chunk_length = struct.unpack(">I", raw_length)[0]
            if chunk_length == 0:
                if src.read(1):
                    raise VaultCryptoError("Unexpected trailing data")
                break
            if chunk_length < 16 or chunk_length > CHUNK_SIZE + 16:
                raise VaultCryptoError("Invalid chunk size")

            ciphertext = src.read(chunk_length)
            if len(ciphertext) != chunk_length:
                raise VaultCryptoError("Truncated encrypted chunk")

            nonce = nonce_prefix + struct.pack(">I", chunk_index)
            aad = MAGIC + struct.pack(">I", chunk_index)
            try:
                output.extend(aes.decrypt(nonce, ciphertext, aad))
            except InvalidTag as exc:
                raise VaultCryptoError(
                    f"Authentication failed for chunk {chunk_index}"
                ) from exc
            chunk_index += 1

    return bytes(output)


def encrypt_metadata(metadata: dict, data_key: bytes, vault_id: str) -> bytes:
    nonce = os.urandom(12)
    aad = METADATA_MAGIC + vault_id.encode("utf-8")

    plaintext = json.dumps(
        metadata,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")

    ciphertext = AESGCM(data_key).encrypt(
        nonce,
        plaintext,
        aad,
    )

    return METADATA_MAGIC + nonce + ciphertext


def decrypt_metadata(encrypted: bytes, data_key: bytes, vault_id: str) -> dict:
    if not encrypted.startswith(METADATA_MAGIC):
        raise VaultCryptoError("Invalid metadata format")

    offset = len(METADATA_MAGIC)
    nonce = encrypted[offset:offset + 12]
    ciphertext = encrypted[offset + 12:]

    if len(nonce) != 12 or len(ciphertext) < 16:
        raise VaultCryptoError("Truncated metadata")

    aad = METADATA_MAGIC + vault_id.encode("utf-8")

    try:
        plaintext = AESGCM(data_key).decrypt(
            nonce,
            ciphertext,
            aad,
        )
        return json.loads(plaintext.decode("utf-8"))

    except Exception as exc:
        raise VaultCryptoError(
            "Metadata authentication failed"
        ) from exc