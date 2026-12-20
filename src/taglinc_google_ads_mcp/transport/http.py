"""Optional Streamable HTTP transport for self-hosted, remote-capable deployments.

Safe defaults:

* binds to ``127.0.0.1``; another address requires ``--allow-remote``;
* authentication is on by default (a bearer token, or OAuth with the user's own IdP);
* unauthenticated mode is refused on non-loopback addresses, and refused whenever Google
  credentials are configured (except in demo mode), because anyone reaching the URL would
  act with the user's Google Ads access;
* Host and Origin headers are checked (DNS-rebinding protection).

TLS is expected to be terminated by the user's reverse proxy or tunnel. TagLinc runs no
endpoint.
"""

from __future__ import annotations

import copy
import hmac
import ipaddress
import json
import os
import secrets
from collections.abc import Awaitable, Callable, MutableMapping
from dataclasses import dataclass
from typing import Any, Final, Literal
from urllib.parse import urlparse

from mcp.server.auth.settings import AuthSettings
from mcp.server.transport_security import TransportSecuritySettings

from taglinc_google_ads_mcp._logging import get_logger
from taglinc_google_ads_mcp.api import AdsClient
from taglinc_google_ads_mcp.auth.store import CredentialStore, StoreError, open_store
from taglinc_google_ads_mcp.config import Settings
from taglinc_google_ads_mcp.safety import HeadlessApprover
from taglinc_google_ads_mcp.server import build_server
from taglinc_google_ads_mcp.transport.oauth import JwtTokenVerifier, OAuthConfigError, require_https

AuthMode = Literal["bearer", "oauth", "none"]
ENV_HTTP_TOKEN: Final = "TAGLINC_GOOGLE_ADS_HTTP_TOKEN"  # noqa: S105 - variable name, not a secret
MIN_TOKEN_LENGTH: Final = 32
TOKEN_KEY_SUFFIX: Final = ".http-token"  # noqa: S105 - storage key suffix, not a secret
DEFAULT_PORT: Final = 8765

Scope = MutableMapping[str, Any]
Message = MutableMapping[str, Any]
Receive = Callable[[], Awaitable[Message]]
Send = Callable[[Message], Awaitable[None]]
ASGIApp = Callable[[Scope, Receive, Send], Awaitable[None]]

_log = get_logger("transport.http")


class HttpConfigError(ValueError):
    """The HTTP transport configuration is unsafe or incomplete."""


@dataclass(frozen=True)
class HttpOptions:
    host: str = "127.0.0.1"
    port: int = DEFAULT_PORT
    path: str = "/mcp"
    auth: AuthMode = "bearer"
    allow_remote: bool = False
    allowed_hosts: tuple[str, ...] = ()
    allowed_origins: tuple[str, ...] = ()
    public_url: str | None = None
    oauth_issuer: str | None = None
    oauth_audience: str | None = None
    oauth_jwks_url: str | None = None
    oauth_scopes: tuple[str, ...] = ()
    stateless: bool = False


def is_loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host.strip("[]")).is_loopback
    except ValueError:
        return False


def validate_options(opts: HttpOptions, *, credentials_configured: bool, demo: bool) -> None:
    if not opts.path.startswith("/"):
        raise HttpConfigError("--path must start with '/'.")
    if not 1 <= opts.port <= 65535:
        raise HttpConfigError("--port must be between 1 and 65535.")
    loopback = is_loopback(opts.host)
    if not loopback and not opts.allow_remote:
        raise HttpConfigError(
            f"Binding to {opts.host} exposes the server beyond this machine. Add "
            "--allow-remote if that's intended (and put TLS in front of it)."
        )
    if opts.auth == "none":
        if not loopback:
            raise HttpConfigError("Refusing unauthenticated HTTP on a non-loopback address.")
        if credentials_configured and not demo:
            raise HttpConfigError(
                "Refusing unauthenticated HTTP while Google credentials are configured: any "
                "local process or web page could use your Google Ads access. Use "
                "--auth bearer or --auth oauth (or --demo)."
            )
    if opts.auth == "oauth":
        if not opts.oauth_issuer or not opts.public_url:
            raise HttpConfigError("--auth oauth needs --oauth-issuer and --public-url.")
        try:
            require_https(opts.oauth_issuer, label="--oauth-issuer")
            require_https(opts.public_url, label="--public-url")
            if opts.oauth_jwks_url:
                require_https(opts.oauth_jwks_url, label="--oauth-jwks-url")
        except OAuthConfigError as exc:
            raise HttpConfigError(str(exc)) from None
    for origin in opts.allowed_origins:
        parsed = urlparse(origin)
        if (
            parsed.scheme not in {"http", "https"}
            or not parsed.netloc
            or parsed.path not in {"", "/"}
        ):
            raise HttpConfigError(
                f"--allowed-origin '{origin}' must look like https://host[:port]."
            )


def security_settings(opts: HttpOptions) -> TransportSecuritySettings:
    hosts = [f"127.0.0.1:{opts.port}", f"localhost:{opts.port}", f"[::1]:{opts.port}"]
    origins = [f"http://127.0.0.1:{opts.port}", f"http://localhost:{opts.port}"]
    if opts.public_url:
        public = urlparse(opts.public_url)
        hosts.append(public.netloc)
        origins.append(f"{public.scheme}://{public.netloc}")
    hosts.extend(opts.allowed_hosts)
    origins.extend(o.rstrip("/") for o in opts.allowed_origins)
    return TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=hosts,
        allowed_origins=origins,
    )


class BearerAuthMiddleware:
    """Reject HTTP requests without the exact ``Authorization: Bearer <token>`` header."""

    def __init__(self, app: ASGIApp, token: str) -> None:
        self._app = app
        self._expected = f"Bearer {token}".encode()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope.get("type") != "http":
            await self._app(scope, receive, send)
            return
        provided = b""
        for name, value in scope.get("headers", []):
            if name.lower() == b"authorization":
                provided = value
                break
        if hmac.compare_digest(provided, self._expected):
            await self._app(scope, receive, send)
            return
        body = json.dumps({"error": "unauthorized", "message": "Missing or invalid token."})
        await send(
            {
                "type": "http.response.start",
                "status": 401,
                "headers": [
                    (b"content-type", b"application/json"),
                    (b"www-authenticate", b'Bearer realm="taglinc-google-ads-mcp"'),
                ],
            }
        )
        await send({"type": "http.response.body", "body": body.encode()})


# ---- bearer token storage ---------------------------------------------------------------
def token_key(profile: str) -> str:
    return f"{profile}{TOKEN_KEY_SUFFIX}"


def create_token(settings: Settings, store: CredentialStore | None = None) -> str:
    token = secrets.token_urlsafe(32)
    (store or open_store(settings)).backend.write(token_key(settings.profile), token)
    return token


def delete_token(settings: Settings, store: CredentialStore | None = None) -> bool:
    return (store or open_store(settings)).backend.delete(token_key(settings.profile))


def resolve_token(settings: Settings, store: CredentialStore | None = None) -> str:
    token = os.environ.get(ENV_HTTP_TOKEN, "").strip()
    if not token:
        try:
            token = (store or open_store(settings)).backend.read(token_key(settings.profile)) or ""
        except StoreError as exc:
            raise HttpConfigError(str(exc)) from None
    if not token:
        raise HttpConfigError(
            "No HTTP access token. Run `taglinc-google-ads-mcp http-token create` (or set "
            f"{ENV_HTTP_TOKEN})."
        )
    if len(token) < MIN_TOKEN_LENGTH:
        raise HttpConfigError(
            f"The HTTP access token must be at least {MIN_TOKEN_LENGTH} characters."
        )
    return token


# ---- app assembly -----------------------------------------------------------------------
def build_http_app(
    settings: Settings,
    opts: HttpOptions,
    *,
    token: str | None = None,
    verifier: Any | None = None,
    client: AdsClient | None = None,
) -> ASGIApp:
    oauth = None
    if opts.auth == "oauth":
        if not (opts.oauth_issuer and opts.public_url):
            raise HttpConfigError("--auth oauth needs --oauth-issuer and --public-url.")
        audience = opts.oauth_audience or opts.public_url
        oauth = (
            AuthSettings(
                issuer_url=opts.oauth_issuer,  # type: ignore[arg-type]
                resource_server_url=opts.public_url,  # type: ignore[arg-type]
                required_scopes=list(opts.oauth_scopes) or None,
                validate_token_resource=True,
            ),
            verifier
            or JwtTokenVerifier(
                issuer=opts.oauth_issuer,
                audience=audience,
                jwks_url=opts.oauth_jwks_url,
                required_scopes=opts.oauth_scopes,
            ),
        )
    # The server may run on another machine than the person, so no local dialog.
    server = build_server(settings, client=client, oauth=oauth, approver=HeadlessApprover())
    app: ASGIApp = server.streamable_http_app(
        streamable_http_path=opts.path,
        stateless_http=opts.stateless,
        transport_security=security_settings(opts),
        host=opts.host,
    )
    if opts.auth == "bearer":
        if not token:
            raise HttpConfigError("Bearer mode needs a token.")
        app = BearerAuthMiddleware(app, token)
    return app


def run_http(settings: Settings, opts: HttpOptions, *, credentials_configured: bool) -> None:
    validate_options(opts, credentials_configured=credentials_configured, demo=settings.demo)
    token = resolve_token(settings) if opts.auth == "bearer" else None
    app = build_http_app(settings, opts, token=token)

    import uvicorn  # noqa: PLC0415 - only needed in HTTP mode

    scheme_note = "" if is_loopback(opts.host) else " (put TLS in front of this)"
    _log.info(
        "serving MCP over Streamable HTTP on http://%s:%d%s, auth=%s%s",
        opts.host,
        opts.port,
        opts.path,
        opts.auth,
        scheme_note,
    )
    uvicorn.run(
        app,
        host=opts.host,
        port=opts.port,
        log_level=settings.log_level.lower(),
        log_config=uvicorn_log_config(),
        server_header=False,
        proxy_headers=False,
    )


def uvicorn_log_config() -> dict[str, Any]:
    """uvicorn's own logging, with every handler (including access logs) on stderr.

    By default uvicorn writes access logs to stdout; this server keeps stdout free of logs
    in every transport.
    """
    from uvicorn.config import LOGGING_CONFIG  # noqa: PLC0415 - only needed in HTTP mode

    config = copy.deepcopy(LOGGING_CONFIG)
    for handler in config["handlers"].values():
        handler["stream"] = "ext://sys.stderr"
    return config
