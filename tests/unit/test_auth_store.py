from __future__ import annotations

import json
import stat
import sys
from pathlib import Path

import keyring.errors
import pytest
from pydantic import SecretStr

from taglinc_google_ads_mcp.auth.store import (
    KEYRING_SERVICE,
    CredentialStore,
    FileBackend,
    KeyringBackend,
    MemoryBackend,
    SecretBackend,
    StoredCredential,
    StoreError,
    open_store,
)
from taglinc_google_ads_mcp.config import ConfigError, load_settings
from tests.conftest import CANARY_CLIENT_SECRET, CANARY_REFRESH, FakeKeyring

posix_only = pytest.mark.skipif(sys.platform == "win32", reason="POSIX permissions")


def _oauth_cred() -> StoredCredential:
    return StoredCredential(
        kind="oauth_user",
        scopes=["https://www.googleapis.com/auth/adwords"],
        client_id="cid",
        client_secret=SecretStr(CANARY_CLIENT_SECRET),
        refresh_token=SecretStr(CANARY_REFRESH),
        token_uri="https://oauth2.googleapis.com/token",
    )


def test_secrets_hidden_in_repr_str_and_dump() -> None:
    cred = _oauth_cred()
    for text in (repr(cred), str(cred), cred.model_dump_json()):
        assert CANARY_REFRESH not in text
        assert CANARY_CLIENT_SECRET not in text


def test_storage_json_roundtrip_keeps_secrets() -> None:
    cred = _oauth_cred()
    restored = StoredCredential.from_storage_json(cred.to_storage_json())
    assert restored.refresh_token is not None
    assert restored.refresh_token.get_secret_value() == CANARY_REFRESH
    assert restored.kind == "oauth_user"


def test_corrupt_storage_raises_store_error_without_content() -> None:
    with pytest.raises(StoreError) as exc:
        StoredCredential.from_storage_json('{"kind": "nope", "refresh_token": "' + CANARY_REFRESH)
    assert CANARY_REFRESH not in str(exc.value)


@pytest.mark.parametrize("backend_name", ["memory", "file", "keyring"])
def test_put_get_list_delete(backend_name: str, tmp_path: Path) -> None:
    backends: dict[str, SecretBackend] = {
        "memory": MemoryBackend(),
        "file": FileBackend(tmp_path),
        "keyring": KeyringBackend(),
    }
    backend = backends[backend_name]
    store = CredentialStore(backend, tmp_path)

    assert store.get("default") is None
    store.put("default", _oauth_cred())
    got = store.get("default")
    assert got is not None and got.refresh_token is not None
    assert got.refresh_token.get_secret_value() == CANARY_REFRESH

    profiles = store.list_profiles()
    assert [p.profile for p in profiles] == ["default"]
    assert profiles[0].backend == backend.name

    # The index is non-secret.
    index_text = (tmp_path / "profiles.json").read_text(encoding="utf-8")
    assert CANARY_REFRESH not in index_text
    assert CANARY_CLIENT_SECRET not in index_text

    assert store.delete("default") is True
    assert store.get("default") is None
    assert store.list_profiles() == []
    assert store.delete("default") is False


def test_keyring_backend_uses_service_name(fake_keyring: FakeKeyring, tmp_path: Path) -> None:
    CredentialStore(KeyringBackend(), tmp_path).put("work", _oauth_cred())
    assert (KEYRING_SERVICE, "work") in fake_keyring.items


@posix_only
def test_file_backend_is_owner_only(tmp_path: Path) -> None:
    store = CredentialStore(FileBackend(tmp_path), tmp_path)
    store.put("default", _oauth_cred())
    cred_file = tmp_path / "credentials" / "default.json"
    assert stat.S_IMODE(cred_file.stat().st_mode) == 0o600
    assert stat.S_IMODE((tmp_path / "credentials").stat().st_mode) == 0o700
    assert stat.S_IMODE((tmp_path / "profiles.json").stat().st_mode) == 0o600
    # No leftover temp files from the atomic write.
    assert [p.name for p in (tmp_path / "credentials").iterdir()] == ["default.json"]


def test_profile_names_are_validated(tmp_path: Path) -> None:
    store = CredentialStore(FileBackend(tmp_path), tmp_path)
    with pytest.raises(ConfigError):
        store.put("../escape", _oauth_cred())
    with pytest.raises(ConfigError):
        store.get("a/b")


def test_damaged_index_is_tolerated(tmp_path: Path) -> None:
    (tmp_path / "profiles.json").write_text("{not json", encoding="utf-8")
    store = CredentialStore(MemoryBackend(), tmp_path)
    assert store.list_profiles() == []
    store.put("default", _oauth_cred())
    data = json.loads((tmp_path / "profiles.json").read_text(encoding="utf-8"))
    assert list(data["profiles"]) == ["default"]


class _BrokenKeyring(FakeKeyring):
    def get_password(self, service: str, username: str) -> str | None:
        raise keyring.errors.NoKeyringError("no backend")

    def set_password(self, service: str, username: str, password: str) -> None:
        raise keyring.errors.NoKeyringError("no backend")

    def delete_password(self, service: str, username: str) -> None:
        raise keyring.errors.NoKeyringError("no backend")


def test_missing_keyring_gives_actionable_error(tmp_path: Path) -> None:
    keyring.set_keyring(_BrokenKeyring())
    store = CredentialStore(KeyringBackend(), tmp_path)
    for action in (
        lambda: store.get("default"),
        lambda: store.put("default", _oauth_cred()),
        lambda: store.delete("default"),
    ):
        with pytest.raises(StoreError, match="TAGLINC_GOOGLE_ADS_CREDENTIAL_STORE=file"):
            action()


def test_open_store_respects_settings(tmp_path: Path) -> None:
    file_store = open_store(
        load_settings(
            {
                "TAGLINC_GOOGLE_ADS_CREDENTIAL_STORE": "file",
                "TAGLINC_GOOGLE_ADS_CONFIG_DIR": str(tmp_path),
            }
        )
    )
    assert file_store.backend.name == "file"
    assert open_store(
        load_settings({"TAGLINC_GOOGLE_ADS_CONFIG_DIR": str(tmp_path)})
    ).backend.name == ("keyring")


def test_invalid_store_kind_rejected() -> None:
    with pytest.raises(ConfigError):
        load_settings({"TAGLINC_GOOGLE_ADS_CREDENTIAL_STORE": "plaintext"})
