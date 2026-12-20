"""Streamable HTTP transport: safety rules, bearer auth, OAuth resource server, real server."""

from __future__ import annotations

import socket
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import jwt
import pytest
import uvicorn
from cryptography.hazmat.primitives.asymmetric import rsa
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from mcp.shared._httpx_utils import create_mcp_http_client

from taglinc_google_ads_mcp.cli import EXIT_OK, main
from taglinc_google_ads_mcp.config import load_settings
from taglinc_google_ads_mcp.demo import DEMO_MANAGER_ID
from taglinc_google_ads_mcp.transport.http import (
    ENV_HTTP_TOKEN,
    HttpConfigError,
    HttpOptions,
    build_http_app,
    create_token,
    delete_token,
    resolve_token,
    security_settings,
    validate_options,
)
from taglinc_google_ads_mcp.transport.oauth import JwtTokenVerifier

TOKEN = "t" * 40
ISSUER = "https://idp.example.com"
ANY_ADDRESS = "0.0.0.0"  # noqa: S104 - tests the remote-binding guard
INIT = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-11-25",
        "capabilities": {},
        "clientInfo": {"name": "t", "version": "0"},
    },
}
MCP_HEADERS = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port: int = sock.getsockname()[1]
    return port


@contextmanager
def serve(app: Any, port: int) -> Iterator[str]:
    server = uvicorn.Server(
        uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning", lifespan="on")
    )
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 15
    while not server.started:
        if time.monotonic() > deadline:
            raise RuntimeError("server did not start")
        time.sleep(0.05)
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        thread.join(timeout=15)


def demo_settings(tmp_path: Path) -> Any:
    return load_settings(
        {"TAGLINC_GOOGLE_ADS_DEMO": "1", "TAGLINC_GOOGLE_ADS_CONFIG_DIR": str(tmp_path)}
    )


async def list_tool_names(url: str, headers: dict[str, str] | None = None) -> set[str]:
    http_client = create_mcp_http_client(headers=headers or {})
    async with Client(streamable_http_client(url, http_client=http_client)) as client:
        return {t.name for t in (await client.list_tools()).tools}


async def overview(url: str, headers: dict[str, str]) -> Any:
    http_client = create_mcp_http_client(headers=headers)
    async with Client(streamable_http_client(url, http_client=http_client)) as client:
        return await client.call_tool("ads_list_accessible_customers", {})


async def apost(url: str, **kwargs: Any) -> httpx.Response:
    async with httpx.AsyncClient() as http:
        return await http.post(url, **kwargs)


async def aget(url: str, **kwargs: Any) -> httpx.Response:
    async with httpx.AsyncClient() as http:
        return await http.get(url, **kwargs)


# ---- option validation ------------------------------------------------------------------
@pytest.mark.parametrize(
    ("opts", "creds", "demo", "match"),
    [
        (HttpOptions(host=ANY_ADDRESS), False, False, "allow-remote"),
        (
            HttpOptions(host=ANY_ADDRESS, allow_remote=True, auth="none"),
            False,
            True,
            "non-loopback",
        ),
        (HttpOptions(auth="none"), True, False, "credentials are configured"),
        (HttpOptions(auth="oauth"), False, False, "--oauth-issuer"),
        (
            HttpOptions(auth="oauth", oauth_issuer="http://idp.example", public_url="https://x"),
            False,
            False,
            "https",
        ),
        (HttpOptions(path="mcp"), False, False, "start with"),
        (HttpOptions(port=0), False, False, "--port"),
        (HttpOptions(allowed_origins=("example.com",)), False, False, "allowed-origin"),
    ],
)
def test_unsafe_options_rejected(opts: HttpOptions, creds: bool, demo: bool, match: str) -> None:
    with pytest.raises(HttpConfigError, match=match):
        validate_options(opts, credentials_configured=creds, demo=demo)


@pytest.mark.parametrize(
    ("opts", "creds", "demo"),
    [
        (HttpOptions(), True, False),
        (HttpOptions(auth="none"), False, False),
        (HttpOptions(auth="none"), True, True),
        (HttpOptions(host=ANY_ADDRESS, allow_remote=True), True, False),
        (
            HttpOptions(
                auth="oauth", oauth_issuer=ISSUER, public_url="https://mcp.example.com/mcp"
            ),
            True,
            False,
        ),
    ],
)
def test_safe_options_accepted(opts: HttpOptions, creds: bool, demo: bool) -> None:
    validate_options(opts, credentials_configured=creds, demo=demo)


def test_security_settings_include_public_host_and_origins() -> None:
    settings = security_settings(
        HttpOptions(
            port=9000,
            public_url="https://mcp.example.com/mcp",
            allowed_hosts=("proxy.internal:8080",),
            allowed_origins=("https://app.example.com/",),
        )
    )
    assert settings.enable_dns_rebinding_protection is True
    assert {"127.0.0.1:9000", "mcp.example.com", "proxy.internal:8080"} <= set(
        settings.allowed_hosts
    )
    assert "https://app.example.com" in settings.allowed_origins
    assert "https://mcp.example.com" in settings.allowed_origins


# ---- token storage ----------------------------------------------------------------------
def test_token_create_resolve_delete(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    settings = load_settings({"TAGLINC_GOOGLE_ADS_CONFIG_DIR": str(tmp_path)})
    with pytest.raises(HttpConfigError, match="http-token create"):
        resolve_token(settings)
    token = create_token(settings)
    assert len(token) >= 32
    assert resolve_token(settings) == token
    monkeypatch.setenv(ENV_HTTP_TOKEN, "short")
    with pytest.raises(HttpConfigError, match="at least"):
        resolve_token(settings)
    monkeypatch.setenv(ENV_HTTP_TOKEN, TOKEN)
    assert resolve_token(settings) == TOKEN
    monkeypatch.delenv(ENV_HTTP_TOKEN)
    assert delete_token(settings) is True
    assert delete_token(settings) is False


def test_cli_http_token(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["http-token", "create"]) == EXIT_OK
    out = capsys.readouterr().out
    token = out.splitlines()[1]
    assert len(token) >= 32
    assert main(["http-token", "delete"]) == EXIT_OK
    assert "deleted" in capsys.readouterr().out


def test_cli_rejects_unsafe_http(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["serve", "--transport", "http", "--host", ANY_ADDRESS]) == 2
    assert "allow-remote" in capsys.readouterr().err


# ---- bearer mode over a real server -------------------------------------------------------
async def test_bearer_mode_end_to_end(tmp_path: Path) -> None:
    port = free_port()
    app = build_http_app(demo_settings(tmp_path), HttpOptions(port=port), token=TOKEN)
    with serve(app, port) as base:
        url = f"{base}/mcp"
        missing = await apost(url, json=INIT, headers=MCP_HEADERS)
        assert missing.status_code == 401
        assert missing.headers["www-authenticate"].startswith("Bearer")
        wrong = await apost(
            url, json=INIT, headers={**MCP_HEADERS, "Authorization": "Bearer " + "x" * 40}
        )
        assert wrong.status_code == 401

        auth = {"Authorization": f"Bearer {TOKEN}"}
        bad_origin = await apost(
            url, json=INIT, headers={**MCP_HEADERS, **auth, "Origin": "https://evil.example"}
        )
        assert bad_origin.status_code in {400, 403, 421}
        bad_host = await apost(
            url, json=INIT, headers={**MCP_HEADERS, **auth, "Host": "evil.example"}
        )
        assert bad_host.status_code in {400, 403, 421}

        names = await list_tool_names(url, auth)
        assert "ads_list_accessible_customers" in names
        result = await overview(url, auth)
        assert result.is_error is False
        assert DEMO_MANAGER_ID in result.structured_content["customer_ids"]


async def test_none_mode_demo_on_loopback(tmp_path: Path) -> None:
    port = free_port()
    opts = HttpOptions(port=port, auth="none")
    validate_options(opts, credentials_configured=False, demo=True)
    with serve(build_http_app(demo_settings(tmp_path), opts), port) as base:
        assert "ads_list_accessible_customers" in await list_tool_names(f"{base}/mcp")


# ---- OAuth resource-server mode -----------------------------------------------------------
@pytest.fixture(scope="module")
def rsa_key() -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


def make_token(key: rsa.RSAPrivateKey, **overrides: Any) -> str:
    now = int(time.time())
    claims: dict[str, Any] = {
        "iss": ISSUER,
        "aud": "AUDIENCE",
        "sub": "user-1",
        "azp": "chatgpt",
        "scope": "mcp:tools",
        "iat": now,
        "exp": now + 300,
    }
    claims.update(overrides)
    claims = {k: v for k, v in claims.items() if v is not None}
    return jwt.encode(claims, key, algorithm="RS256", headers={"kid": "k1"})


def verifier(
    key: rsa.RSAPrivateKey, audience: str = "AUDIENCE", scopes: tuple[str, ...] = ()
) -> JwtTokenVerifier:
    public = key.public_key()
    return JwtTokenVerifier(
        issuer=ISSUER,
        audience=audience,
        jwks_url="https://idp.example.com/jwks",
        required_scopes=scopes,
        jwk_client_factory=lambda url: SimpleNamespace(
            get_signing_key_from_jwt=lambda token: SimpleNamespace(key=public)
        ),
    )


def test_jwt_verifier_accepts_valid_token(rsa_key: rsa.RSAPrivateKey) -> None:
    access = verifier(rsa_key, scopes=("mcp:tools",)).verify_sync(make_token(rsa_key))
    assert access is not None
    assert access.client_id == "chatgpt"
    assert access.scopes == ["mcp:tools"]
    assert access.resource == "AUDIENCE"
    assert access.subject == "user-1"


@pytest.mark.parametrize(
    "overrides",
    [
        {"exp": 1},
        {"iss": "https://other.example"},
        {"aud": "SOMEONE-ELSE"},
        {"exp": None},
        {"aud": None},
    ],
)
def test_jwt_verifier_rejects_bad_claims(
    rsa_key: rsa.RSAPrivateKey, overrides: dict[str, Any]
) -> None:
    assert verifier(rsa_key).verify_sync(make_token(rsa_key, **overrides)) is None


def test_jwt_verifier_rejects_wrong_key_hs256_and_missing_scope(
    rsa_key: rsa.RSAPrivateKey,
) -> None:
    other = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    assert verifier(rsa_key).verify_sync(make_token(other)) is None
    forged = jwt.encode(
        {"iss": ISSUER, "aud": "AUDIENCE", "exp": int(time.time()) + 60},
        "s" * 64,
        algorithm="HS256",
    )
    assert verifier(rsa_key).verify_sync(forged) is None
    assert verifier(rsa_key, scopes=("admin",)).verify_sync(make_token(rsa_key)) is None
    scp_list = make_token(rsa_key, scope=None, scp=["mcp:tools", "x"])
    assert verifier(rsa_key, scopes=("x",)).verify_sync(scp_list) is not None


def test_jwks_discovery() -> None:
    calls: list[str] = []

    def http_get(url: str) -> httpx.Response:
        calls.append(url)
        if url.endswith("/openid-configuration"):
            return httpx.Response(404)
        return httpx.Response(200, json={"issuer": ISSUER, "jwks_uri": f"{ISSUER}/keys"})

    v = JwtTokenVerifier(issuer=ISSUER, audience="a", http_get=http_get)
    assert v.jwks_url() == f"{ISSUER}/keys"
    assert calls == [
        f"{ISSUER}/.well-known/openid-configuration",
        f"{ISSUER}/.well-known/oauth-authorization-server",
    ]

    mismatch = JwtTokenVerifier(
        issuer=ISSUER,
        audience="a",
        http_get=lambda url: httpx.Response(
            200, json={"issuer": "https://evil.example", "jwks_uri": "https://evil.example/k"}
        ),
    )
    assert mismatch.verify_sync("x.y.z") is None
    nothing = JwtTokenVerifier(
        issuer=ISSUER, audience="a", http_get=lambda url: httpx.Response(500)
    )
    assert nothing.verify_sync("x.y.z") is None


async def test_oauth_mode_end_to_end(tmp_path: Path, rsa_key: rsa.RSAPrivateKey) -> None:
    port = free_port()
    public_url = f"http://127.0.0.1:{port}/mcp"
    opts = HttpOptions(port=port, auth="oauth", oauth_issuer=ISSUER, public_url=public_url)
    validate_options(opts, credentials_configured=True, demo=False)
    app = build_http_app(demo_settings(tmp_path), opts, verifier=verifier(rsa_key, public_url))
    with serve(app, port) as base:
        metadata = await aget(f"{base}/.well-known/oauth-protected-resource/mcp")
        assert metadata.status_code == 200
        body = metadata.json()
        assert body["resource"].rstrip("/") == public_url
        assert any(s.rstrip("/") == ISSUER for s in body["authorization_servers"])

        unauthenticated = await apost(public_url, json=INIT, headers=MCP_HEADERS)
        assert unauthenticated.status_code == 401
        assert "resource_metadata" in unauthenticated.headers.get("www-authenticate", "")

        wrong_audience = make_token(rsa_key, aud="https://someone-else.example/mcp")
        denied = await apost(
            public_url,
            json=INIT,
            headers={**MCP_HEADERS, "Authorization": f"Bearer {wrong_audience}"},
        )
        assert denied.status_code == 401

        good = make_token(rsa_key, aud=public_url)
        result = await overview(public_url, {"Authorization": f"Bearer {good}"})
        assert result.is_error is False


def test_uvicorn_logs_go_to_stderr_only() -> None:
    from taglinc_google_ads_mcp.transport.http import uvicorn_log_config

    config = uvicorn_log_config()
    streams = {h["stream"] for h in config["handlers"].values()}
    assert streams == {"ext://sys.stderr"}
    assert "access" in config["handlers"]
