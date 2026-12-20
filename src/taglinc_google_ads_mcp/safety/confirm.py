"""Single-use confirmation tokens that bind a write to its exact parameters.

A write tool called without a token returns a preview plus a token. Calling it again
with that token applies the change, but only if every parameter is unchanged, the
token hasn't expired, and it hasn't been used before. The HMAC key lives only in
process memory, so tokens never survive a server restart.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import time
from collections.abc import Callable, Mapping
from typing import Any, Final

DEFAULT_TTL_S: Final = 600


class ConfirmationError(ValueError):
    """The confirmation token is missing, malformed, expired, reused or doesn't match."""


def canonical(params: Mapping[str, Any]) -> str:
    return json.dumps(params, sort_keys=True, separators=(",", ":"), default=str)


class ConfirmationManager:
    def __init__(
        self,
        *,
        ttl_s: int = DEFAULT_TTL_S,
        clock: Callable[[], float] = time.time,
        key: bytes | None = None,
    ) -> None:
        self._ttl = ttl_s
        self._clock = clock
        self._key = key or secrets.token_bytes(32)
        self._used: dict[str, int] = {}

    def _sign(self, nonce: str, expires: int, action: str, params: Mapping[str, Any]) -> str:
        message = f"{nonce}.{expires}.{action}.{canonical(params)}".encode()
        return hmac.new(self._key, message, hashlib.sha256).hexdigest()

    def issue(self, action: str, params: Mapping[str, Any]) -> tuple[str, int]:
        """Return (token, expires_at_unix_seconds)."""
        nonce = secrets.token_urlsafe(12)
        expires = int(self._clock()) + self._ttl
        return f"{nonce}.{expires}.{self._sign(nonce, expires, action, params)}", expires

    def verify(self, token: str, action: str, params: Mapping[str, Any]) -> None:
        """Consume ``token`` for ``action`` with ``params`` or raise ConfirmationError."""
        self._prune()
        parts = token.split(".")
        if len(parts) != 3 or not parts[1].isdigit():
            raise ConfirmationError("The confirmation token is malformed.")
        nonce, expires_raw, signature = parts
        expires = int(expires_raw)
        expected = self._sign(nonce, expires, action, params)
        if not hmac.compare_digest(expected, signature):
            raise ConfirmationError(
                "The confirmation token doesn't match this action and these parameters. "
                "Call the tool again without a token to get a fresh preview."
            )
        if expires < int(self._clock()):
            raise ConfirmationError("The confirmation token has expired. Request a new preview.")
        if nonce in self._used:
            raise ConfirmationError("The confirmation token was already used.")
        self._used[nonce] = expires

    def _prune(self) -> None:
        now = int(self._clock())
        for nonce in [n for n, exp in self._used.items() if exp < now]:
            del self._used[nonce]
