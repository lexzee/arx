"""Persistent, non-sensitive security preferences for the desktop GUI.

This module deliberately stores only timing and cleanup behavior.  Vault
passwords, data keys, and unlocked-session state never belong in this file.
"""
from __future__ import annotations

import json
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path

from platformdirs import user_config_path


AUTO_LOCK_OPTIONS = (0, 5, 15, 30)
DEFAULT_AUTO_LOCK_MINUTES = 5


class SecuritySettingsError(Exception):
    """A security-preference persistence or validation error."""


@dataclass(frozen=True)
class SecuritySettings:
    """User preferences which do not contain vault credentials or key material."""

    auto_lock_minutes: int = DEFAULT_AUTO_LOCK_MINUTES
    unmount_mounted_on_auto_lock: bool = True

    def __post_init__(self) -> None:
        if (
            type(self.auto_lock_minutes) is not int
            or self.auto_lock_minutes not in AUTO_LOCK_OPTIONS
        ):
            raise ValueError(
                "Auto-lock timeout must be off, 5, 15, or 30 minutes."
            )
        if type(self.unmount_mounted_on_auto_lock) is not bool:
            raise ValueError("Mounted-vault cleanup preference must be true or false.")


def default_security_settings_path() -> Path:
    # Keep the original location so existing preferences survive the ARX rebrand.
    return Path(user_config_path("LEXZEE VAULT", "Lexzee")) / "security.json"


class SecuritySettingsStore:
    """Load and atomically save non-sensitive security preferences."""

    def __init__(self, storage_path=None):
        self.storage_path = (
            Path(storage_path)
            if storage_path is not None
            else default_security_settings_path()
        )

    def load(self) -> SecuritySettings:
        try:
            raw = self.storage_path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return SecuritySettings()
        except OSError as exc:
            raise SecuritySettingsError(
                f"Unable to read security settings: {exc}"
            ) from exc

        try:
            document = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise SecuritySettingsError(
                "Security settings are not valid JSON"
            ) from exc
        if not isinstance(document, dict) or document.get("version") != 1:
            raise SecuritySettingsError(
                "Security settings have an unsupported format"
            )
        expected_fields = {
            "version",
            "auto_lock_minutes",
            "unmount_mounted_on_auto_lock",
        }
        if set(document) != expected_fields:
            raise SecuritySettingsError(
                "Security settings contain missing or unknown fields"
            )
        try:
            return SecuritySettings(
                auto_lock_minutes=document["auto_lock_minutes"],
                unmount_mounted_on_auto_lock=document[
                    "unmount_mounted_on_auto_lock"
                ],
            )
        except ValueError as exc:
            raise SecuritySettingsError(
                f"Security settings are invalid: {exc}"
            ) from exc

    def save(self, settings: SecuritySettings) -> None:
        if not isinstance(settings, SecuritySettings):
            raise SecuritySettingsError("Invalid security settings value")
        document = {
            "version": 1,
            "auto_lock_minutes": settings.auto_lock_minutes,
            "unmount_mounted_on_auto_lock": settings.unmount_mounted_on_auto_lock,
        }
        temporary_name = None
        try:
            self.storage_path.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=self.storage_path.parent,
                prefix=self.storage_path.name + ".",
                suffix=".tmp",
                delete=False,
            ) as temporary:
                temporary_name = temporary.name
                json.dump(document, temporary, indent=2)
                temporary.write("\n")
                temporary.flush()
                os.fsync(temporary.fileno())
            os.replace(temporary_name, self.storage_path)
            temporary_name = None
        except OSError as exc:
            raise SecuritySettingsError(
                f"Unable to save security settings: {exc}"
            ) from exc
        finally:
            if temporary_name is not None:
                try:
                    Path(temporary_name).unlink(missing_ok=True)
                except OSError:
                    pass
