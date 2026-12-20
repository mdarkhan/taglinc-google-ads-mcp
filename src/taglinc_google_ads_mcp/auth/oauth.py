"""Interactive OAuth login for a user-owned Google "Desktop app" OAuth client.

Uses the loopback redirect (http://127.0.0.1:<random port>) with PKCE and a
validated ``state`` parameter, via google-auth-oauthlib. Runs only from the
terminal command ``taglinc-google-ads-mcp auth login`` — never inside an MCP session.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any, Final, Protocol

from pydantic import SecretStr

from taglinc_google_ads_mcp.auth.scopes import missing_scopes
from taglinc_google_ads_mcp.auth.store import StoredCredential

GOOGLE_TOKEN_URI: Final = "https://oauth2.googleapis.com/token"  # noqa: S105 - public URL
MAX_CLIENT_FILE_BYTES: Final = 64 * 1024
LOGIN_TIMEOUT_S: Final = 300

AUTH_PROMPT: Final = (
    "\nOpen this URL in your browser to authorize TagLinc Google Ads MCP "
    "(it should open automatically):\n\n{url}\n"
)
SUCCESS_PAGE: Final = (
    "TagLinc Google Ads MCP is authorized. You can close this tab and return to your terminal."
)


class LoginError(RuntimeError):
    """Login failed. Messages never contain secret values."""


class _GoogleUserCredentials(Protocol):
    refresh_token: str | None
    client_id: str | None
    client_secret: str | None
    token_uri: str | None
    granted_scopes: Sequence[str] | None
    scopes: Sequence[str] | None


class _Flow(Protocol):
    def run_local_server(self, **kwargs: Any) -> _GoogleUserCredentials: ...


FlowFactory = Callable[[dict[str, Any], Sequence[str]], _Flow]


def _default_flow_factory(client_config: dict[str, Any], scopes: Sequence[str]) -> _Flow:
    # Imported lazily: only `auth login` needs it, and it keeps server startup fast.
    from google_auth_oauthlib.flow import InstalledAppFlow  # noqa: PLC0415

    flow: _Flow = InstalledAppFlow.from_client_config(client_config, scopes=list(scopes))
    return flow


def load_client_config(path: Path) -> dict[str, Any]:
    """Read and validate a Google OAuth client JSON downloaded from Cloud Console.

    Only "Desktop app" clients (top-level key ``installed``) are accepted, because
    they are the type Google supports for loopback redirects.
    """
    try:
        size = path.stat().st_size
    except FileNotFoundError:
        raise LoginError(f"OAuth client file not found: {path}") from None
    if size > MAX_CLIENT_FILE_BYTES:
        raise LoginError(f"{path} is too large to be an OAuth client file.")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise LoginError(f"{path} is not a readable JSON file.") from None

    if not isinstance(data, dict):
        raise LoginError(f"{path} is not a Google OAuth client file.")
    if "web" in data and "installed" not in data:
        raise LoginError(
            "This is a 'Web application' OAuth client. Create an OAuth client of type "
            "'Desktop app' in Google Cloud Console and download its JSON instead."
        )
    if data.get("type") == "service_account":
        raise LoginError(
            "This is a service account key. Use `auth login --service-account <file>` instead."
        )
    installed = data.get("installed")
    if not isinstance(installed, dict):
        raise LoginError(f"{path} is not a Google 'Desktop app' OAuth client file.")
    for key in ("client_id", "client_secret", "auth_uri", "token_uri"):
        if not isinstance(installed.get(key), str) or not installed[key]:
            raise LoginError(f"OAuth client file is missing '{key}'.")
    return {"installed": installed}


def run_login(
    client_config: dict[str, Any],
    scopes: Sequence[str],
    *,
    open_browser: bool = True,
    timeout_s: int = LOGIN_TIMEOUT_S,
    flow_factory: FlowFactory | None = None,
) -> StoredCredential:
    """Run the browser consent flow and return a credential ready to store."""
    flow = (flow_factory or _default_flow_factory)(client_config, scopes)
    try:
        creds = flow.run_local_server(
            host="127.0.0.1",
            port=0,
            open_browser=open_browser,
            authorization_prompt_message=AUTH_PROMPT,
            success_message=SUCCESS_PAGE,
            timeout_seconds=timeout_s,
            # Ask for a refresh token and re-show consent so one is always issued.
            access_type="offline",
            prompt="consent",
        )
    except Exception as exc:  # oauthlib/wsgiref raise many types; never echo their payloads
        raise LoginError(
            f"Google sign-in did not complete ({type(exc).__name__}). Run the command again; "
            "if it keeps failing, see docs/troubleshooting.md."
        ) from None

    if not creds.refresh_token:
        raise LoginError(
            "Google did not return a refresh token. Remove the app's access at "
            "https://myaccount.google.com/permissions and log in again."
        )
    granted = list(creds.granted_scopes or creds.scopes or scopes)
    missing = missing_scopes(granted, scopes)
    if missing:
        raise LoginError(
            "Some permissions were not granted: "
            + ", ".join(missing)
            + ". Log in again and leave all requested permissions ticked."
        )
    installed = client_config["installed"]
    return StoredCredential(
        kind="oauth_user",
        scopes=sorted(granted),
        client_id=installed["client_id"],
        client_secret=SecretStr(installed["client_secret"]),
        refresh_token=SecretStr(creds.refresh_token),
        token_uri=installed.get("token_uri") or GOOGLE_TOKEN_URI,
    )
