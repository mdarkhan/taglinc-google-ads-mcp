from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from taglinc_google_ads_mcp.auth.oauth import LoginError, load_client_config, run_login
from taglinc_google_ads_mcp.auth.scopes import ADWORDS
from tests.conftest import CANARY_CLIENT_SECRET, CANARY_REFRESH

OTHER_SCOPE = "https://www.googleapis.com/auth/analytics.readonly"


@dataclass
class FakeGoogleCreds:
    refresh_token: str | None = CANARY_REFRESH
    client_id: str | None = None
    client_secret: str | None = None
    token_uri: str | None = None
    granted_scopes: Sequence[str] | None = None
    scopes: Sequence[str] | None = None


@dataclass
class FakeFlow:
    creds: FakeGoogleCreds = field(default_factory=FakeGoogleCreds)
    error: Exception | None = None
    calls: list[dict[str, Any]] = field(default_factory=list)

    def run_local_server(self, **kwargs: Any) -> FakeGoogleCreds:
        self.calls.append(kwargs)
        if self.error:
            raise self.error
        return self.creds


def _factory(flow: FakeFlow) -> Any:
    def make(config: dict[str, Any], scopes: Sequence[str]) -> FakeFlow:
        return flow

    return make


# ---- client file validation ------------------------------------------------------
def test_valid_desktop_client(client_secrets_file: Path) -> None:
    config = load_client_config(client_secrets_file)
    assert set(config) == {"installed"}


@pytest.mark.parametrize(
    ("content", "match"),
    [
        ({"web": {"client_id": "x"}}, "Web application"),
        ({"type": "service_account", "client_email": "a@b"}, "service account"),
        ({"other": {}}, "Desktop app"),
        ({"installed": {"client_id": "x"}}, "missing 'client_secret'"),
        ([1, 2], "not a Google OAuth client"),
    ],
)
def test_invalid_client_files(tmp_path: Path, content: object, match: str) -> None:
    path = tmp_path / "c.json"
    path.write_text(json.dumps(content), encoding="utf-8")
    with pytest.raises(LoginError, match=match):
        load_client_config(path)


def test_client_file_not_json(tmp_path: Path) -> None:
    path = tmp_path / "c.json"
    path.write_text("not json", encoding="utf-8")
    with pytest.raises(LoginError, match="readable JSON"):
        load_client_config(path)


def test_client_file_missing(tmp_path: Path) -> None:
    with pytest.raises(LoginError, match="not found"):
        load_client_config(tmp_path / "nope.json")


def test_client_file_too_large(tmp_path: Path) -> None:
    path = tmp_path / "c.json"
    path.write_text("x" * (65 * 1024), encoding="utf-8")
    with pytest.raises(LoginError, match="too large"):
        load_client_config(path)


# ---- login flow -------------------------------------------------------------------
def test_login_success_uses_loopback_offline_consent(client_secrets_file: Path) -> None:
    flow = FakeFlow(FakeGoogleCreds(granted_scopes=[ADWORDS]))
    cred = run_login(
        load_client_config(client_secrets_file),
        [ADWORDS],
        open_browser=False,
        flow_factory=_factory(flow),
    )
    call = flow.calls[0]
    assert call["host"] == "127.0.0.1"
    assert call["port"] == 0
    assert call["access_type"] == "offline"
    assert call["prompt"] == "consent"
    assert call["open_browser"] is False
    assert cred.kind == "oauth_user"
    assert cred.refresh_token is not None
    assert cred.refresh_token.get_secret_value() == CANARY_REFRESH
    assert cred.client_secret is not None
    assert cred.client_secret.get_secret_value() == CANARY_CLIENT_SECRET
    assert cred.scopes == [ADWORDS]


def test_login_without_refresh_token_fails(client_secrets_file: Path) -> None:
    flow = FakeFlow(FakeGoogleCreds(refresh_token=None))
    with pytest.raises(LoginError, match="refresh token"):
        run_login(
            load_client_config(client_secrets_file),
            [ADWORDS],
            flow_factory=_factory(flow),
        )


def test_login_with_unticked_scope_fails(client_secrets_file: Path) -> None:
    flow = FakeFlow(FakeGoogleCreds(granted_scopes=[OTHER_SCOPE]))
    with pytest.raises(LoginError, match="not granted"):
        run_login(
            load_client_config(client_secrets_file),
            [ADWORDS],
            flow_factory=_factory(flow),
        )


def test_flow_errors_never_echo_payload(client_secrets_file: Path) -> None:
    flow = FakeFlow(error=RuntimeError(f"boom refresh_token={CANARY_REFRESH}"))
    with pytest.raises(LoginError) as exc:
        run_login(
            load_client_config(client_secrets_file),
            [ADWORDS],
            flow_factory=_factory(flow),
        )
    assert CANARY_REFRESH not in str(exc.value)
    assert exc.value.__cause__ is None
