"""Local credential storage.

Secrets go to the operating system keyring by default (macOS Keychain, Windows
Credential Manager, Linux Secret Service). A file store exists for headless
machines without a keyring, but it must be selected explicitly
(``TAGLINC_GOOGLE_ADS_CREDENTIAL_STORE=file``) and writes owner-only (0600) files.

A separate non-secret index (``profiles.json``) records which profiles exist,
because keyrings cannot be enumerated portably.
"""

from __future__ import annotations

import contextlib
import json
import os
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Final, Literal, Protocol

import keyring
import keyring.errors
from pydantic import BaseModel, Field, SecretStr, ValidationError

from taglinc_google_ads_mcp.config import APP_NAME, Settings, validate_profile

KEYRING_SERVICE: Final = APP_NAME
SCHEMA_VERSION: Final = 1

CredentialKind = Literal["oauth_user", "service_account", "adc"]


class StoreError(RuntimeError):
    """Credential storage failed. Messages never contain secret values."""


class StoredCredential(BaseModel):
    """What we keep per profile. Secret fields are ``SecretStr`` so they never print."""

    schema_version: int = SCHEMA_VERSION
    kind: CredentialKind
    scopes: list[str] = Field(default_factory=list)
    created_at: str = Field(default_factory=lambda: datetime.now(UTC).isoformat(timespec="seconds"))
    # oauth_user
    client_id: str | None = None
    client_secret: SecretStr | None = None
    refresh_token: SecretStr | None = None
    token_uri: str | None = None
    # service_account
    service_account_file: str | None = None
    service_account_email: str | None = None

    def to_storage_json(self) -> str:
        """Serialize *including* secrets — only for writing to the store."""
        data = self.model_dump(mode="python")
        for key in ("client_secret", "refresh_token"):
            value = data.get(key)
            if isinstance(value, SecretStr):
                data[key] = value.get_secret_value()
        return json.dumps(data, sort_keys=True)

    @classmethod
    def from_storage_json(cls, raw: str) -> StoredCredential:
        try:
            return cls.model_validate_json(raw)
        except ValidationError:
            raise StoreError(
                "Stored credential is unreadable or from an incompatible version. "
                "Run `taglinc-google-ads-mcp auth logout` and log in again."
            ) from None


class ProfileInfo(BaseModel):
    """Non-secret summary of a stored profile."""

    profile: str
    kind: CredentialKind
    scopes: list[str]
    created_at: str
    backend: str
    service_account_email: str | None = None


class SecretBackend(Protocol):
    name: str

    def read(self, profile: str) -> str | None: ...
    def write(self, profile: str, payload: str) -> None: ...
    def delete(self, profile: str) -> bool: ...


class KeyringBackend:
    name = "keyring"

    def read(self, profile: str) -> str | None:
        try:
            return keyring.get_password(KEYRING_SERVICE, profile)
        except keyring.errors.KeyringError as exc:
            raise _keyring_error(exc) from None

    def write(self, profile: str, payload: str) -> None:
        try:
            keyring.set_password(KEYRING_SERVICE, profile, payload)
        except keyring.errors.KeyringError as exc:
            raise _keyring_error(exc) from None

    def delete(self, profile: str) -> bool:
        try:
            keyring.delete_password(KEYRING_SERVICE, profile)
        except keyring.errors.PasswordDeleteError:
            return False
        except keyring.errors.KeyringError as exc:
            raise _keyring_error(exc) from None
        return True


def _keyring_error(exc: Exception) -> StoreError:
    return StoreError(
        f"The OS keyring is unavailable ({type(exc).__name__}). On a headless machine you can "
        "set TAGLINC_GOOGLE_ADS_CREDENTIAL_STORE=file to store credentials in an owner-only file "
        "instead (less secure; see docs/oauth-setup.md)."
    )


class FileBackend:
    """Owner-only JSON files. Opt-in fallback for machines without a keyring."""

    name = "file"

    def __init__(self, directory: Path) -> None:
        self._dir = directory / "credentials"

    def _path(self, profile: str) -> Path:
        return self._dir / f"{validate_profile(profile)}.json"

    def read(self, profile: str) -> str | None:
        path = self._path(profile)
        try:
            return path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return None
        except OSError as exc:
            raise StoreError(f"Cannot read credential file {path}: {exc.strerror}") from None

    def write(self, profile: str, payload: str) -> None:
        _ensure_private_dir(self._dir)
        _atomic_write(self._path(profile), payload, mode=0o600)

    def delete(self, profile: str) -> bool:
        try:
            self._path(profile).unlink()
        except FileNotFoundError:
            return False
        return True


class MemoryBackend:
    """In-memory backend for tests and demo mode."""

    name = "memory"

    def __init__(self) -> None:
        self.data: dict[str, str] = {}

    def read(self, profile: str) -> str | None:
        return self.data.get(profile)

    def write(self, profile: str, payload: str) -> None:
        self.data[profile] = payload

    def delete(self, profile: str) -> bool:
        return self.data.pop(profile, None) is not None


class CredentialStore:
    """Secret backend plus the non-secret profile index."""

    def __init__(self, backend: SecretBackend, config_dir: Path) -> None:
        self.backend = backend
        self._index_path = config_dir / "profiles.json"
        self._config_dir = config_dir

    def get(self, profile: str) -> StoredCredential | None:
        raw = self.backend.read(validate_profile(profile))
        return None if raw is None else StoredCredential.from_storage_json(raw)

    def put(self, profile: str, credential: StoredCredential) -> None:
        validate_profile(profile)
        self.backend.write(profile, credential.to_storage_json())
        index = self._read_index()
        index[profile] = ProfileInfo(
            profile=profile,
            kind=credential.kind,
            scopes=credential.scopes,
            created_at=credential.created_at,
            backend=self.backend.name,
            service_account_email=credential.service_account_email,
        )
        self._write_index(index)

    def delete(self, profile: str) -> bool:
        removed = self.backend.delete(validate_profile(profile))
        index = self._read_index()
        if index.pop(profile, None) is not None:
            self._write_index(index)
            removed = True
        return removed

    def list_profiles(self) -> list[ProfileInfo]:
        return sorted(self._read_index().values(), key=lambda p: p.profile)

    def _read_index(self) -> dict[str, ProfileInfo]:
        try:
            raw = json.loads(self._index_path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        except (OSError, ValueError):
            return {}  # a damaged index only affects `auth list`; secrets are elsewhere
        result: dict[str, ProfileInfo] = {}
        for name, item in raw.get("profiles", {}).items():
            with contextlib.suppress(ValidationError):
                result[name] = ProfileInfo.model_validate(item)
        return result

    def _write_index(self, index: dict[str, ProfileInfo]) -> None:
        _ensure_private_dir(self._config_dir)
        payload = {
            "schema_version": SCHEMA_VERSION,
            "profiles": {k: v.model_dump() for k, v in sorted(index.items())},
        }
        _atomic_write(self._index_path, json.dumps(payload, indent=2) + "\n", mode=0o600)


def open_store(settings: Settings) -> CredentialStore:
    backend: SecretBackend = (
        FileBackend(settings.config_dir)
        if settings.credential_store == "file"
        else KeyringBackend()
    )
    return CredentialStore(backend, settings.config_dir)


def _ensure_private_dir(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    if sys.platform != "win32":
        os.chmod(path, 0o700)


def _atomic_write(path: Path, content: str, *, mode: int) -> None:
    """Write via a temp file in the same directory, then rename over the target."""
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        if sys.platform != "win32":
            os.fchmod(fd, mode)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(tmp)
        raise
