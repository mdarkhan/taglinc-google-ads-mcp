"""Turn a stored credential into live google-auth credentials, and check them."""

from __future__ import annotations

import json
import os
import stat
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

import google.auth
import google.auth.exceptions
import google.auth.transport.requests
from google.auth.credentials import Credentials
from google.oauth2 import credentials as user_credentials
from google.oauth2 import service_account

from taglinc_google_ads_mcp.auth.store import StoredCredential


class CredentialError(RuntimeError):
    """Credentials can't be built or refreshed. Messages never contain secret values."""


def build_credentials(stored: StoredCredential, scopes: Sequence[str]) -> Credentials:
    if stored.kind == "oauth_user":
        if not (stored.refresh_token and stored.client_id and stored.client_secret):
            raise CredentialError("Stored OAuth credential is incomplete. Log in again.")
        creds: Credentials = user_credentials.Credentials(  # type: ignore[no-untyped-call]
            token=None,
            refresh_token=stored.refresh_token.get_secret_value(),
            token_uri=stored.token_uri,
            client_id=stored.client_id,
            client_secret=stored.client_secret.get_secret_value(),
            scopes=list(stored.scopes) or list(scopes),
        )
        return creds
    if stored.kind == "service_account":
        if not stored.service_account_file:
            raise CredentialError("Stored service account entry has no key file path.")
        path = Path(stored.service_account_file)
        try:
            sa: Credentials = service_account.Credentials.from_service_account_file(  # type: ignore[no-untyped-call]
                str(path), scopes=list(scopes)
            )
        except FileNotFoundError:
            raise CredentialError(
                f"Service account key file is missing: {path}. Move it back or log in again."
            ) from None
        except (ValueError, OSError):
            raise CredentialError(f"Service account key file is invalid: {path}") from None
        return sa
    try:
        adc, _project = google.auth.default(scopes=list(scopes))
    except google.auth.exceptions.DefaultCredentialsError:
        raise CredentialError(
            "Application Default Credentials not found. Run "
            "`gcloud auth application-default login --scopes=...` (see docs/oauth-setup.md)."
        ) from None
    result: Credentials = adc
    return result


def check_credentials(
    creds: Credentials,
    *,
    request_factory: Callable[[], Any] | None = None,
) -> None:
    """Refresh once against Google to prove the credential works (network call)."""
    request = (request_factory or google.auth.transport.requests.Request)()
    try:
        creds.refresh(request)  # type: ignore[no-untyped-call]
    except google.auth.exceptions.RefreshError as exc:
        raise CredentialError(explain_refresh_error(exc)) from None
    except google.auth.exceptions.TransportError:
        raise CredentialError("Could not reach Google to refresh the credential.") from None


def explain_refresh_error(exc: Exception) -> str:
    text = str(exc).lower()
    if "invalid_grant" in text:
        return (
            "Google rejected the stored refresh token (invalid_grant). Common causes: "
            "(1) your OAuth consent screen is in 'Testing' status, where tokens expire after "
            "7 days: publish the app ('In production'), then run `auth login` again; "
            "(2) access was revoked at https://myaccount.google.com/permissions; "
            "(3) the password changed. Run `taglinc-google-ads-mcp auth login` again."
        )
    if "invalid_client" in text or "unauthorized_client" in text:
        return (
            "Google rejected the OAuth client (invalid_client). The client may have been "
            "deleted or its secret rotated. Download the client JSON again and log in."
        )
    return (
        "Google refused to refresh the credential. Run `taglinc-google-ads-mcp auth login` again."
    )


def validate_service_account_file(path: Path) -> tuple[str, list[str]]:
    """Check a service-account key file. Returns (client_email, warnings)."""
    try:
        data: Any = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise CredentialError(f"Service account key file not found: {path}") from None
    except (OSError, ValueError):
        raise CredentialError(f"{path} is not a readable JSON key file.") from None
    if not isinstance(data, dict) or data.get("type") != "service_account":
        raise CredentialError(f"{path} is not a Google service account key file.")
    email = data.get("client_email")
    if not isinstance(email, str) or not email:
        raise CredentialError("Service account key file has no client_email.")
    warnings: list[str] = []
    if sys.platform != "win32":
        mode = os.stat(path).st_mode
        if mode & (stat.S_IRGRP | stat.S_IROTH):
            warnings.append(
                f"{path} is readable by other users. Restrict it with: chmod 600 '{path}'"
            )
    return email, warnings
