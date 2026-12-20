from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest
from mcp import Client

from taglinc_google_ads_mcp import cli
from taglinc_google_ads_mcp.auth import oauth, revoke
from taglinc_google_ads_mcp.auth.scopes import ADWORDS
from taglinc_google_ads_mcp.cli import EXIT_ERROR, EXIT_OK, main
from taglinc_google_ads_mcp.config import load_settings
from taglinc_google_ads_mcp.server import build_server
from tests.conftest import CANARY_CLIENT_SECRET, CANARY_REFRESH
from tests.unit.test_auth_oauth import FakeFlow, FakeGoogleCreds

CANARIES = (CANARY_REFRESH, CANARY_CLIENT_SECRET)


@pytest.fixture
def fake_flow(monkeypatch: pytest.MonkeyPatch) -> FakeFlow:
    flow = FakeFlow(FakeGoogleCreds(granted_scopes=[ADWORDS]))

    def factory(config: dict[str, Any], scopes: Sequence[str]) -> FakeFlow:
        return flow

    monkeypatch.setattr(oauth, "_default_flow_factory", factory)
    return flow


def _no_leaks(text: str) -> None:
    for canary in CANARIES:
        assert canary not in text


def test_full_auth_lifecycle_never_leaks_secrets(
    fake_flow: FakeFlow,
    client_secrets_file: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    transcript = []

    assert main(["auth", "status", "--json"]) == EXIT_OK
    out = capsys.readouterr()
    assert json.loads(out.out)["state"] == "not_configured"

    assert main(["auth", "login", "--client-secrets", str(client_secrets_file)]) == EXIT_OK
    out = capsys.readouterr()
    transcript.append(out.out + out.err)
    assert "Connected profile 'default'" in out.out
    assert fake_flow.calls[0]["open_browser"] is True

    assert main(["auth", "status"]) == EXIT_OK
    assert main(["auth", "list"]) == EXIT_OK
    assert main(["doctor"]) == EXIT_OK
    out = capsys.readouterr()
    transcript.append(out.out + out.err)
    assert "state     configured" in out.out
    assert "oauth_user in keyring" in out.out

    monkeypatch.setattr(revoke, "revoke_token", lambda token, client=None: "revoked")
    monkeypatch.setattr("taglinc_google_ads_mcp.auth.manager.revoke_token", revoke.revoke_token)
    assert main(["auth", "revoke", "--yes"]) == EXIT_OK
    out = capsys.readouterr()
    transcript.append(out.out + out.err)
    assert "Access revoked" in out.out

    assert main(["auth", "status", "--json"]) == EXIT_OK
    assert json.loads(capsys.readouterr().out)["state"] == "not_configured"
    _no_leaks("\n".join(transcript))


def test_login_refuses_to_overwrite_without_consent(
    fake_flow: FakeFlow, client_secrets_file: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["auth", "login", "--client-secrets", str(client_secrets_file)]) == EXIT_OK
    capsys.readouterr()
    # stdin is not a TTY under pytest, so no confirmation is possible -> refuse.
    assert main(["auth", "login", "--client-secrets", str(client_secrets_file)]) == EXIT_ERROR
    assert "--force" in capsys.readouterr().err
    assert len(fake_flow.calls) == 1
    flags = ["auth", "login", "--force", "--no-browser", "--client-secrets"]
    assert main([*flags, str(client_secrets_file)]) == EXIT_OK
    assert fake_flow.calls[1]["open_browser"] is False


def test_interactive_confirmation(
    fake_flow: FakeFlow,
    client_secrets_file: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    main(["auth", "login", "--client-secrets", str(client_secrets_file)])
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    monkeypatch.setattr(cli, "ask", lambda prompt: "n")
    assert main(["auth", "revoke"]) == EXIT_ERROR
    assert "cancelled" in capsys.readouterr().err
    monkeypatch.setattr(cli, "ask", lambda prompt: "y")
    assert main(["auth", "login", "--client-secrets", str(client_secrets_file)]) == EXIT_OK


def test_revoke_without_yes_in_non_tty_is_refused(
    fake_flow: FakeFlow, client_secrets_file: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    main(["auth", "login", "--client-secrets", str(client_secrets_file)])
    capsys.readouterr()
    assert main(["auth", "revoke"]) == EXIT_ERROR
    assert "cancelled" in capsys.readouterr().err


def test_profiles_are_separate(
    fake_flow: FakeFlow, client_secrets_file: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    flags = ["--profile", "agency", "auth", "login", "--client-secrets"]
    assert main([*flags, str(client_secrets_file)]) == EXIT_OK
    capsys.readouterr()
    assert main(["auth", "status", "--json"]) == EXIT_OK
    assert json.loads(capsys.readouterr().out)["state"] == "not_configured"
    assert main(["--profile", "agency", "auth", "status", "--json"]) == EXIT_OK
    assert json.loads(capsys.readouterr().out)["state"] == "configured"


def test_bad_profile_name(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["--profile", "../x", "auth", "status"]) == 2
    assert "Profile names" in capsys.readouterr().err


def test_login_error_is_reported(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["auth", "login", "--client-secrets", str(tmp_path / "nope.json")]) == EXIT_ERROR
    assert "not found" in capsys.readouterr().err


def test_logout_and_revoke_when_empty(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["auth", "logout"]) == EXIT_OK
    assert "No credentials" in capsys.readouterr().out
    assert main(["auth", "revoke", "--yes"]) == EXIT_ERROR


def test_status_online_failure(
    fake_flow: FakeFlow,
    client_secrets_file: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from taglinc_google_ads_mcp.auth import CredentialError
    from taglinc_google_ads_mcp.auth.manager import AuthManager

    main(["auth", "login", "--client-secrets", str(client_secrets_file)])
    capsys.readouterr()

    def fail(self: AuthManager) -> None:
        raise CredentialError("Google rejected the stored refresh token (invalid_grant).")

    monkeypatch.setattr(AuthManager, "verify_online", fail)
    assert main(["auth", "status", "--online", "--json"]) == EXIT_ERROR
    payload = json.loads(capsys.readouterr().out)
    assert payload["online_check"] == "failed"
    assert main(["doctor", "--online"]) == EXIT_ERROR
    assert "FAILED" in capsys.readouterr().out


async def test_server_info_reports_auth_without_secrets(
    fake_flow: FakeFlow, client_secrets_file: Path
) -> None:
    assert main(["auth", "login", "--client-secrets", str(client_secrets_file)]) == EXIT_OK
    async with Client(build_server(load_settings())) as client:
        result = await client.call_tool("ads_server_info", {})
    data = result.structured_content
    assert data is not None
    assert data["auth_configured"] is True
    assert data["auth"]["kind"] == "oauth_user"
    _no_leaks(json.dumps(data))
    _no_leaks(" ".join(getattr(c, "text", "") for c in result.content))
