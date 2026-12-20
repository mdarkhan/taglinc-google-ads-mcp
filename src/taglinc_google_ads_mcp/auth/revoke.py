"""Revoke a Google OAuth token at Google's revocation endpoint."""

from __future__ import annotations

from typing import Final, Literal

import httpx

REVOKE_URL: Final = "https://oauth2.googleapis.com/revoke"

RevokeResult = Literal["revoked", "already_invalid"]


class RevokeError(RuntimeError):
    """Revocation failed. Messages never contain the token."""


def revoke_token(token: str, *, client: httpx.Client | None = None) -> RevokeResult:
    owns_client = client is None
    http = client or httpx.Client(timeout=15.0)
    try:
        response = http.post(
            REVOKE_URL,
            data={"token": token},
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
    except httpx.HTTPError as exc:
        raise RevokeError(
            f"Could not reach Google to revoke access ({type(exc).__name__})."
        ) from None
    finally:
        if owns_client:
            http.close()

    if response.status_code == 200:
        return "revoked"
    if response.status_code == 400:
        # Google answers 400 invalid_token for tokens that are already revoked or expired.
        return "already_invalid"
    raise RevokeError(f"Google returned HTTP {response.status_code} when revoking access.")
