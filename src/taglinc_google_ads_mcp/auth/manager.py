"""High-level auth operations used by the CLI, the server and (later) the API layer."""

from __future__ import annotations

from pathlib import Path
from typing import Final, Literal

import httpx
from google.auth.credentials import Credentials
from pydantic import BaseModel, Field

from taglinc_google_ads_mcp.auth.google_creds import (
    CredentialError,
    build_credentials,
    check_credentials,
    validate_service_account_file,
)
from taglinc_google_ads_mcp.auth.oauth import FlowFactory, load_client_config, run_login
from taglinc_google_ads_mcp.auth.revoke import RevokeResult, revoke_token
from taglinc_google_ads_mcp.auth.scopes import missing_scopes, required_scopes
from taglinc_google_ads_mcp.auth.store import (
    CredentialKind,
    CredentialStore,
    StoredCredential,
    StoreError,
    open_store,
)
from taglinc_google_ads_mcp.config import Settings

LOGIN_HINT: Final = (
    "Run `taglinc-google-ads-mcp auth login` in a terminal to connect a Google account."
)

AuthState = Literal["configured", "not_configured", "needs_reauth", "store_unavailable"]


class NotAuthenticatedError(RuntimeError):
    """No usable credential for the profile."""


class AuthStatus(BaseModel):
    """Non-secret authentication summary, safe to show to users and MCP clients."""

    profile: str
    state: AuthState
    kind: CredentialKind | None = None
    backend: str | None = None
    granted_scopes: list[str] = Field(default_factory=list)
    missing_scopes: list[str] = Field(default_factory=list)
    service_account_email: str | None = None
    created_at: str | None = None
    message: str | None = None


class AuthManager:
    def __init__(self, settings: Settings, store: CredentialStore | None = None) -> None:
        self.settings = settings
        self.store = store or open_store(settings)

    @property
    def profile(self) -> str:
        return self.settings.profile

    @property
    def scopes(self) -> tuple[str, ...]:
        return required_scopes(self.settings.capabilities)

    # ---- status -----------------------------------------------------------------
    def status(self) -> AuthStatus:
        try:
            stored = self.store.get(self.profile)
        except StoreError as exc:
            return AuthStatus(profile=self.profile, state="store_unavailable", message=str(exc))
        if stored is None:
            return AuthStatus(profile=self.profile, state="not_configured", message=LOGIN_HINT)
        missing = (
            list(missing_scopes(stored.scopes, self.scopes)) if stored.kind == "oauth_user" else []
        )
        state: AuthState = "needs_reauth" if missing else "configured"
        message = (
            "Enabled tool groups need more permissions than were granted. " + LOGIN_HINT
            if missing
            else None
        )
        return AuthStatus(
            profile=self.profile,
            state=state,
            kind=stored.kind,
            backend=self.store.backend.name,
            granted_scopes=sorted(stored.scopes),
            missing_scopes=missing,
            service_account_email=stored.service_account_email,
            created_at=stored.created_at,
            message=message,
        )

    # ---- login ------------------------------------------------------------------
    def login_oauth(
        self,
        client_secrets: Path,
        *,
        open_browser: bool = True,
        flow_factory: FlowFactory | None = None,
    ) -> AuthStatus:
        config = load_client_config(client_secrets)
        credential = run_login(
            config, self.scopes, open_browser=open_browser, flow_factory=flow_factory
        )
        self.store.put(self.profile, credential)
        return self.status()

    def login_service_account(self, key_file: Path) -> tuple[AuthStatus, list[str]]:
        path = key_file.expanduser().resolve()
        email, warnings = validate_service_account_file(path)
        build_credentials(  # proves the key parses before we store a pointer to it
            StoredCredential(kind="service_account", service_account_file=str(path)),
            self.scopes,
        )
        self.store.put(
            self.profile,
            StoredCredential(
                kind="service_account",
                scopes=list(self.scopes),
                service_account_file=str(path),
                service_account_email=email,
            ),
        )
        return self.status(), warnings

    def login_adc(self) -> AuthStatus:
        build_credentials(StoredCredential(kind="adc"), self.scopes)  # raises if ADC missing
        self.store.put(self.profile, StoredCredential(kind="adc", scopes=list(self.scopes)))
        return self.status()

    # ---- use --------------------------------------------------------------------
    def credentials(self) -> Credentials:
        """Live credentials for API calls. google-auth refreshes them automatically."""
        stored = self.store.get(self.profile)
        if stored is None:
            raise NotAuthenticatedError(LOGIN_HINT)
        return build_credentials(stored, self.scopes)

    def verify_online(self) -> None:
        """Refresh once against Google (network). Raises CredentialError on failure."""
        check_credentials(self.credentials())

    # ---- logout / revoke ---------------------------------------------------------
    def logout(self) -> bool:
        """Delete local credentials only. Returns True if anything was removed."""
        return self.store.delete(self.profile)

    def revoke(self, *, http_client: httpx.Client | None = None) -> RevokeResult | None:
        """Revoke at Google (OAuth user credentials), then delete locally.

        Returns None when there is nothing to revoke remotely (service account / ADC);
        local data is still deleted.
        """
        stored = self.store.get(self.profile)
        if stored is None:
            raise NotAuthenticatedError("Nothing stored for this profile.")
        result: RevokeResult | None = None
        if stored.kind == "oauth_user" and stored.refresh_token is not None:
            result = revoke_token(stored.refresh_token.get_secret_value(), client=http_client)
        self.store.delete(self.profile)
        return result


__all__ = [
    "AuthManager",
    "AuthStatus",
    "CredentialError",
    "NotAuthenticatedError",
]
