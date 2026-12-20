"""OAuth 2.1 resource-server support: verify JWT access tokens from the user's own IdP.

TagLinc runs no authorization server. In OAuth mode the user points this server at an
identity provider they control (Auth0, Keycloak, Authentik, Okta, Entra ID, ...). The SDK
publishes Protected Resource Metadata (``/.well-known/oauth-protected-resource``) and
calls this verifier for each request's bearer token.

Only asymmetric signature algorithms are accepted, so a token can't be forged with the
public key or with ``alg: none``.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any, Final, Protocol
from urllib.parse import urlparse

import anyio.to_thread
import httpx
import jwt
from mcp.server.auth.provider import AccessToken

from taglinc_google_ads_mcp._logging import get_logger

ALLOWED_ALGORITHMS: Final = ("RS256", "RS384", "RS512", "PS256", "ES256", "ES384")
DISCOVERY_PATHS: Final = (
    "/.well-known/openid-configuration",
    "/.well-known/oauth-authorization-server",
)
_log = get_logger("transport.oauth")


class OAuthConfigError(ValueError):
    """OAuth mode is misconfigured (e.g. the issuer's keys can't be discovered)."""


class _SigningKey(Protocol):
    key: Any


class _JwkClient(Protocol):
    def get_signing_key_from_jwt(self, token: str) -> _SigningKey: ...


def require_https(url: str, *, label: str) -> str:
    """Allow plain http only for localhost (development)."""
    parsed = urlparse(url)
    local = parsed.hostname in {"localhost", "127.0.0.1", "::1"}
    if parsed.scheme != "https" and not (parsed.scheme == "http" and local):
        raise OAuthConfigError(f"{label} must be an https:// URL (http is allowed for localhost).")
    if not parsed.hostname:
        raise OAuthConfigError(f"{label} is not a valid URL.")
    return url.rstrip("/")


class JwtTokenVerifier:
    def __init__(
        self,
        *,
        issuer: str,
        audience: str,
        jwks_url: str | None = None,
        required_scopes: Sequence[str] = (),
        leeway_s: int = 30,
        jwk_client_factory: Callable[[str], _JwkClient] | None = None,
        http_get: Callable[[str], httpx.Response] | None = None,
    ) -> None:
        self.issuer = issuer.rstrip("/")
        self.audience = audience
        self.required_scopes = frozenset(required_scopes)
        self._jwks_url = jwks_url
        self._leeway = leeway_s
        self._factory = jwk_client_factory or (lambda url: jwt.PyJWKClient(url, cache_keys=True))
        self._http_get = http_get or (lambda url: httpx.get(url, timeout=10.0))
        self._client: _JwkClient | None = None

    # ---- discovery ---------------------------------------------------------------------
    def jwks_url(self) -> str:
        if self._jwks_url:
            return self._jwks_url
        for path in DISCOVERY_PATHS:
            try:
                response = self._http_get(self.issuer + path)
            except httpx.HTTPError:
                continue
            if response.status_code != 200:
                continue
            try:
                document = response.json()
            except ValueError:
                continue
            uri = document.get("jwks_uri") if isinstance(document, dict) else None
            if isinstance(uri, str) and uri:
                if str(document.get("issuer", self.issuer)).rstrip("/") != self.issuer:
                    raise OAuthConfigError(
                        "The issuer's discovery document names a different issuer."
                    )
                self._jwks_url = require_https(uri, label="jwks_uri")
                return self._jwks_url
        raise OAuthConfigError(
            f"Could not discover the signing keys for {self.issuer}. Pass --oauth-jwks-url."
        )

    def _jwk_client(self) -> _JwkClient:
        if self._client is None:
            self._client = self._factory(self.jwks_url())
        return self._client

    # ---- verification ------------------------------------------------------------------
    async def verify_token(self, token: str) -> AccessToken | None:
        return await anyio.to_thread.run_sync(self.verify_sync, token)

    def verify_sync(self, token: str) -> AccessToken | None:
        try:
            key = self._jwk_client().get_signing_key_from_jwt(token).key
            claims: dict[str, Any] = jwt.decode(
                token,
                key,
                algorithms=list(ALLOWED_ALGORITHMS),
                audience=self.audience,
                issuer=self.issuer,
                leeway=self._leeway,
                options={"require": ["exp", "iss", "aud"]},
            )
        except OAuthConfigError as exc:
            _log.error("OAuth configuration error: %s", exc)
            return None
        except Exception as exc:  # any decode/key/network failure means "not authorized"
            _log.info("rejected access token (%s)", type(exc).__name__)
            return None

        scopes = _scopes(claims)
        if not self.required_scopes <= set(scopes):
            _log.info("rejected access token: missing required scope")
            return None
        aud = claims.get("aud")
        audiences = aud if isinstance(aud, list) else [aud]
        return AccessToken(
            token=token,
            client_id=str(claims.get("azp") or claims.get("client_id") or claims.get("sub") or ""),
            scopes=scopes,
            expires_at=int(claims["exp"]),
            resource=self.audience if self.audience in audiences else None,
            subject=str(claims["sub"]) if claims.get("sub") else None,
            claims={"iss": claims.get("iss")},
        )


def _scopes(claims: dict[str, Any]) -> list[str]:
    raw = claims.get("scope", claims.get("scp", []))
    if isinstance(raw, str):
        return raw.split()
    if isinstance(raw, list):
        return [str(s) for s in raw]
    return []
