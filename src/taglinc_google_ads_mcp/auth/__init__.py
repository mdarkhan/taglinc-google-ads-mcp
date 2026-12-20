"""Authentication: OAuth (Desktop app, loopback + PKCE), ADC and service accounts."""

from taglinc_google_ads_mcp.auth.google_creds import CredentialError
from taglinc_google_ads_mcp.auth.manager import AuthManager, AuthStatus, NotAuthenticatedError
from taglinc_google_ads_mcp.auth.oauth import LoginError
from taglinc_google_ads_mcp.auth.revoke import RevokeError
from taglinc_google_ads_mcp.auth.store import StoreError

__all__ = [
    "AuthManager",
    "AuthStatus",
    "CredentialError",
    "LoginError",
    "NotAuthenticatedError",
    "RevokeError",
    "StoreError",
]
