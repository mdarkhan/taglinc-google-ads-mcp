from __future__ import annotations

import json
import os
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import google.auth
import google.auth.exceptions
import httpx
import pytest
from google.oauth2 import credentials as user_credentials
from google.oauth2 import service_account
from pydantic import SecretStr

from taglinc_google_ads_mcp.auth import (
    AuthManager,
    CredentialError,
    NotAuthenticatedError,
    RevokeError,
)
from taglinc_google_ads_mcp.auth.google_creds import check_credentials, explain_refresh_error
from taglinc_google_ads_mcp.auth.revoke import REVOKE_URL
from taglinc_google_ads_mcp.auth.scopes import ADWORDS
from taglinc_google_ads_mcp.auth.store import CredentialStore, MemoryBackend, StoredCredential
from taglinc_google_ads_mcp.config import load_settings
from tests.conftest import CANARY_REFRESH
from tests.unit.test_auth_oauth import FakeFlow, FakeGoogleCreds


def _manager(tmp_path: Path, caps: str = "read,analyze") -> AuthManager:
    settings = load_settings(
        {"TAGLINC_GOOGLE_ADS_CAPABILITIES": caps, "TAGLINC_GOOGLE_ADS_CONFIG_DIR": str(tmp_path)}
    )
    return AuthManager(settings, store=CredentialStore(MemoryBackend(), tmp_path))


def _login(manager: AuthManager, secrets: Path, granted: Sequence[str]) -> None:
    flow = FakeFlow(FakeGoogleCreds(granted_scopes=list(granted)))

    def factory(config: dict[str, Any], scopes: Sequence[str]) -> FakeFlow:
        return flow

    manager.login_oauth(secrets, open_browser=False, flow_factory=factory)


def test_status_not_configured(tmp_path: Path) -> None:
    status = _manager(tmp_path).status()
    assert status.state == "not_configured"
    assert status.message is not None and "auth login" in status.message


def test_oauth_login_then_status_and_credentials(tmp_path: Path, client_secrets_file: Path) -> None:
    manager = _manager(tmp_path)
    _login(manager, client_secrets_file, [ADWORDS])
    status = manager.status()
    assert status.state == "configured"
    assert status.kind == "oauth_user"
    assert status.granted_scopes == [ADWORDS]
    assert CANARY_REFRESH not in status.model_dump_json()

    creds = manager.credentials()
    assert isinstance(creds, user_credentials.Credentials)
    assert creds.refresh_token == CANARY_REFRESH


def test_enabling_writes_needs_no_new_login(tmp_path: Path, client_secrets_file: Path) -> None:
    """Google Ads has one scope for reads and writes, so enabling a write group keeps the
    existing login valid; the capability groups decide what the server may do."""
    store = CredentialStore(MemoryBackend(), tmp_path)
    reader = AuthManager(
        load_settings({"TAGLINC_GOOGLE_ADS_CONFIG_DIR": str(tmp_path)}), store=store
    )
    _login(reader, client_secrets_file, [ADWORDS])

    writer = AuthManager(
        load_settings(
            {
                "TAGLINC_GOOGLE_ADS_CAPABILITIES": "read,analyze,update",
                "TAGLINC_GOOGLE_ADS_CONFIG_DIR": str(tmp_path),
            }
        ),
        store=store,
    )
    status = writer.status()
    assert status.state == "configured"
    assert writer.scopes == (ADWORDS,)


def test_credential_without_adwords_scope_needs_reauth(tmp_path: Path) -> None:
    store = CredentialStore(MemoryBackend(), tmp_path)
    store.put(
        "default",
        StoredCredential(
            kind="oauth_user",
            scopes=["https://www.googleapis.com/auth/analytics.readonly"],
            client_id="cid",
            client_secret=SecretStr("not-a-secret"),
            refresh_token=SecretStr(CANARY_REFRESH),
            token_uri="https://oauth2.googleapis.com/token",
        ),
    )
    manager = AuthManager(
        load_settings({"TAGLINC_GOOGLE_ADS_CONFIG_DIR": str(tmp_path)}), store=store
    )
    status = manager.status()
    assert status.state == "needs_reauth"
    assert status.missing_scopes == [ADWORDS]


def test_credentials_without_login_raises(tmp_path: Path) -> None:
    with pytest.raises(NotAuthenticatedError):
        _manager(tmp_path).credentials()


# ---- revoke -----------------------------------------------------------------------
def _client(status_code: int, seen: list[httpx.Request]) -> httpx.Client:
    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(status_code)

    return httpx.Client(transport=httpx.MockTransport(handler))


@pytest.mark.parametrize(("code", "expected"), [(200, "revoked"), (400, "already_invalid")])
def test_revoke_calls_google_then_deletes(
    tmp_path: Path, client_secrets_file: Path, code: int, expected: str
) -> None:
    manager = _manager(tmp_path)
    _login(manager, client_secrets_file, [ADWORDS])
    seen: list[httpx.Request] = []
    assert manager.revoke(http_client=_client(code, seen)) == expected
    assert str(seen[0].url) == REVOKE_URL
    assert seen[0].method == "POST"
    assert manager.status().state == "not_configured"


def test_revoke_failure_keeps_local_credential(tmp_path: Path, client_secrets_file: Path) -> None:
    manager = _manager(tmp_path)
    _login(manager, client_secrets_file, [ADWORDS])
    with pytest.raises(RevokeError) as exc:
        manager.revoke(http_client=_client(503, []))
    assert CANARY_REFRESH not in str(exc.value)
    assert manager.status().state == "configured"


def test_revoke_network_error(tmp_path: Path, client_secrets_file: Path) -> None:
    manager = _manager(tmp_path)
    _login(manager, client_secrets_file, [ADWORDS])

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down", request=request)

    with pytest.raises(RevokeError, match="Could not reach Google"):
        manager.revoke(http_client=httpx.Client(transport=httpx.MockTransport(handler)))


def test_revoke_without_credential(tmp_path: Path) -> None:
    with pytest.raises(NotAuthenticatedError):
        _manager(tmp_path).revoke()


def test_logout(tmp_path: Path, client_secrets_file: Path) -> None:
    manager = _manager(tmp_path)
    _login(manager, client_secrets_file, [ADWORDS])
    assert manager.logout() is True
    assert manager.logout() is False


# ---- service accounts & ADC -------------------------------------------------------
def _sa_file(tmp_path: Path) -> Path:
    path = tmp_path / "sa.json"
    path.write_text(
        json.dumps(
            {
                "type": "service_account",
                "client_email": "bot@proj.iam.gserviceaccount.com",
                "private_key": "-----BEGIN PRIVATE KEY-----\nFAKE\n-----END PRIVATE KEY-----\n",
            }
        ),
        encoding="utf-8",
    )
    os.chmod(path, 0o600)
    return path


def test_service_account_login(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    sentinel = object()
    monkeypatch.setattr(
        service_account.Credentials,
        "from_service_account_file",
        classmethod(lambda cls, path, scopes: sentinel),
    )
    manager = _manager(tmp_path)
    status, warnings = manager.login_service_account(_sa_file(tmp_path))
    assert status.state == "configured"
    assert status.kind == "service_account"
    assert status.service_account_email == "bot@proj.iam.gserviceaccount.com"
    assert warnings == []
    assert manager.credentials() is sentinel


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX permissions")
def test_service_account_world_readable_warns(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        service_account.Credentials,
        "from_service_account_file",
        classmethod(lambda cls, path, scopes: object()),
    )
    path = _sa_file(tmp_path)
    os.chmod(path, 0o644)
    _status, warnings = _manager(tmp_path).login_service_account(path)
    assert warnings and "chmod 600" in warnings[0]


def test_service_account_rejects_non_sa_file(tmp_path: Path, client_secrets_file: Path) -> None:
    with pytest.raises(CredentialError, match="not a Google service account"):
        _manager(tmp_path).login_service_account(client_secrets_file)


def test_service_account_missing_key_later(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        service_account.Credentials,
        "from_service_account_file",
        classmethod(lambda cls, path, scopes: object()),
    )
    manager = _manager(tmp_path)
    path = _sa_file(tmp_path)
    manager.login_service_account(path)
    path.unlink()
    monkeypatch.undo()
    with pytest.raises(CredentialError, match="missing"):
        manager.credentials()


def test_adc_login_success_and_missing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def missing(**_: Any) -> Any:
        raise google.auth.exceptions.DefaultCredentialsError("none")

    monkeypatch.setattr(google.auth, "default", missing)
    with pytest.raises(CredentialError, match="Application Default Credentials"):
        _manager(tmp_path).login_adc()

    sentinel = object()
    monkeypatch.setattr(google.auth, "default", lambda **_: (sentinel, "proj"))
    manager = _manager(tmp_path)
    assert manager.login_adc().kind == "adc"
    assert manager.credentials() is sentinel


# ---- refresh checks ---------------------------------------------------------------
class _Creds:
    def __init__(self, error: Exception | None) -> None:
        self.error = error

    def refresh(self, request: object) -> None:
        if self.error:
            raise self.error


def test_check_credentials_ok() -> None:
    check_credentials(_Creds(None), request_factory=object)  # type: ignore[arg-type]


def test_check_credentials_invalid_grant_explains_testing_mode() -> None:
    error = google.auth.exceptions.RefreshError(
        f"invalid_grant: Token has been expired or revoked. {CANARY_REFRESH}"
    )
    with pytest.raises(CredentialError) as exc:
        check_credentials(_Creds(error), request_factory=object)  # type: ignore[arg-type]
    assert "7 days" in str(exc.value)
    assert CANARY_REFRESH not in str(exc.value)


def test_check_credentials_transport_error() -> None:
    error = google.auth.exceptions.TransportError("offline")
    with pytest.raises(CredentialError, match="Could not reach Google"):
        check_credentials(_Creds(error), request_factory=object)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("text", "expected"),
    [("invalid_client: x", "invalid_client"), ("something else", "refused")],
)
def test_explain_refresh_error_variants(text: str, expected: str) -> None:
    assert expected in explain_refresh_error(Exception(text))
