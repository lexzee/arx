import hashlib
import hmac
import json
import os
import sys

from pathlib import Path
from platformdirs import user_data_dir


MAX_FAILURES = 3


class StateError(Exception):
    pass


def state_directory() -> Path:
    path = Path(user_data_dir("ARX", "ARX"))
    path.mkdir(parents=True, exist_ok=True)
    return path


def protect_secret(secret: bytes) -> bytes:
    if sys.platform != "win32":
        raise StateError(
            "Secure state protection is not implemented on this platform"
        )

    import win32crypt

    try:
        protected = win32crypt.CryptProtectData(
            secret,
            "ARX authentication secret",
            None,   # OptionalEntropy
            None,   # Reserved
            None,   # PromptStruct
            0,      # Flags
        )

        return bytes(protected)

    except Exception as exc:
        raise StateError(
            f"DPAPI protection failed: {exc}"
        ) from exc


def unprotect_secret(protected: bytes) -> bytes:
    if sys.platform != "win32":
        raise StateError("DPAPI is unavailable")

    import win32crypt

    # return win32crypt.CryptUnprotectData(
    #     protected,
    #     None,
    #     None,
    #     None,
    #     0,
    # )[1]

    try:
        _, secret = win32crypt.CryptUnprotectData(
            protected,
            None,   # OptionalEntropy
            None,   # Reserved
            None,   # PromptStruct
            0,      # Flags
        )

        return bytes(secret)

    except Exception as exc:
        raise StateError(
            f"DPAPI decryption failed: {exc}"
        ) from exc


def initialise_secret() -> bytes:
    directory = state_directory()
    secret_file = directory / "auth.secret.dpapi"

    if secret_file.exists():
        return unprotect_secret(secret_file.read_bytes())

    secret = os.urandom(32)
    protected = protect_secret(secret)

    temporary = secret_file.with_suffix(".tmp")
    temporary.write_bytes(protected)
    os.replace(temporary, secret_file)

    return secret


def _sign(payload: dict, secret: bytes) -> str:
    canonical = json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
    ).encode()

    return hmac.new(secret, canonical, hashlib.sha256).hexdigest()


def read_attempts(vault_id: str, secret: bytes) -> int:
    path = state_directory() / f"{vault_id}.state"

    if not path.exists():
        raise StateError("Attempt state is missing; refusing authentication")

    try:
        record = json.loads(path.read_text("utf-8"))
        payload = record["payload"]
        signature = record["signature"]

        expected = _sign(payload, secret)

        if not hmac.compare_digest(signature, expected):
            raise StateError("Attempt state integrity check failed")

        if payload["vault_id"] != vault_id:
            raise StateError("Attempt state belongs to another vault")

        attempts = payload["attempts"]

        if not isinstance(attempts, int) or attempts < 0:
            raise StateError("Invalid attempt counter")

        return attempts

    except StateError:
        raise
    except Exception as exc:
        raise StateError("Attempt state is damaged") from exc


def write_attempts(vault_id: str, attempts: int, secret: bytes) -> None:
    path = state_directory() / f"{vault_id}.state"

    payload = {
        "vault_id": vault_id,
        "attempts": attempts,
    }

    record = {
        "payload": payload,
        "signature": _sign(payload, secret),
    }

    temporary = path.with_suffix(".tmp")

    with temporary.open("w", encoding="utf-8") as file:
        json.dump(record, file)
        file.flush()
        os.fsync(file.fileno())

    os.replace(temporary, path)


def clear_attempts(vault_id: str) -> None:
    path = state_directory() / f"{vault_id}.state"
    path.unlink(missing_ok=True)