"""MCP server factory.

Tools are registered per capability group, so tools from a disabled group are never
visible to the client. In demo mode the same tools run against in-memory demo backends.
"""

from __future__ import annotations

import base64
import dataclasses
from functools import cache
from importlib import resources
from typing import Final

from mcp.server.auth.provider import TokenVerifier
from mcp.server.auth.settings import AuthSettings
from mcp.server.mcpserver import MCPServer
from mcp.types import Icon, ToolAnnotations
from pydantic import BaseModel, Field

from taglinc_google_ads_mcp import __version__
from taglinc_google_ads_mcp.api import API_VERSION, AdsClient, RateLimiter
from taglinc_google_ads_mcp.api.client import OperationCounter
from taglinc_google_ads_mcp.auth import AuthManager, AuthStatus
from taglinc_google_ads_mcp.config import Capability, Settings
from taglinc_google_ads_mcp.demo import DEMO_DEFAULT_CUSTOMER, DEMO_MANAGER_ID, demo_transport
from taglinc_google_ads_mcp.safety import Approver, AuditLog, DialogApprover
from taglinc_google_ads_mcp.tools._common import ToolContext
from taglinc_google_ads_mcp.tools.analyze import register_analyze_tools
from taglinc_google_ads_mcp.tools.read import register_read_tools
from taglinc_google_ads_mcp.tools.write import register_write_tools

SERVER_NAME: Final = "taglinc-google-ads-mcp"
WEBSITE: Final = "https://taglinc.com"


@cache
def server_icons() -> list[Icon]:
    """The TagLinc icon as a data URI, so clients can show it without any network request."""
    data = resources.files("taglinc_google_ads_mcp").joinpath("assets/icon-64.png").read_bytes()
    src = "data:image/png;base64," + base64.b64encode(data).decode("ascii")
    return [Icon(src=src, mime_type="image/png", sizes=["64x64"])]


INSTRUCTIONS: Final = (
    "TagLinc Google Ads MCP: tools for Google Ads accounts the user has authorized. "
    "Money values come in the account's currency; say which currency. Keep observed API "
    "values, calculated metrics (CTR, CPC, CPA, ROAS) and recommendations apart, and never "
    "invent missing values. Google Ads attribution differs from GA4 and Meta; don't add "
    "their conversions together. Write tools, if enabled, return a preview first and need "
    "explicit user confirmation; budget and status changes affect spend."
)
DEMO_INSTRUCTIONS: Final = (
    " DEMO MODE: all data is synthetic and writes only change in-memory demo state. "
    "Tell the user that results are demo data."
)

_READ_ONLY: Final = ToolAnnotations(
    read_only_hint=True,
    destructive_hint=False,
    idempotent_hint=True,
    open_world_hint=False,
)


class ServerInfo(BaseModel):
    """Diagnostic information about this server instance (contains no secrets)."""

    name: str = Field(description="Server package name.")
    version: str = Field(description="Server version.")
    website: str = Field(description="Project website.")
    profile: str = Field(description="Credential profile name in use.")
    enabled_capabilities: list[str] = Field(description="Enabled tool capability groups.")
    writes_enabled: bool = Field(description="True if any write group is enabled.")
    demo_mode: bool = Field(description="True if serving offline demo data.")
    api_version: str = Field(description="Google Ads API version this server calls.")
    default_customer_id: str | None = Field(description="Default customer ID, if configured.")
    login_customer_id: str | None = Field(
        description="Manager account used as login-customer-id, if configured."
    )
    requests_per_minute: int = Field(description="Client-side request limit per minute.")
    operations_last_24h: int = Field(
        description="Google Ads operations this server sent in the last 24 hours (this "
        "process only; Google's daily cap counts every caller of your Cloud project)."
    )
    daily_operation_limit: int | None = Field(
        description="Optional cap set by the user; None if not set."
    )
    notes: list[str] = Field(default_factory=list, description="Setup notes and warnings.")
    auth_configured: bool = Field(description="True if a usable credential is stored.")
    auth: AuthStatus = Field(description="Non-secret credential status for the profile.")


def build_server(
    settings: Settings,
    auth: AuthManager | None = None,
    client: AdsClient | None = None,
    oauth: tuple[AuthSettings, TokenVerifier] | None = None,
    approver: Approver | None = None,
) -> MCPServer:
    """Create the MCP server with tools for the enabled capability groups.

    The Google Ads client is created lazily on first use, so the server starts (and lists tools)
    even before the user has logged in; data tools then return a clear auth error.
    """
    if settings.demo:
        settings = dataclasses.replace(
            settings,
            default_customer_id=settings.default_customer_id or DEMO_DEFAULT_CUSTOMER,
            login_customer_id=settings.login_customer_id or DEMO_MANAGER_ID,
        )

    server: MCPServer = MCPServer(
        name=SERVER_NAME,
        title="TagLinc Google Ads",
        description="Open-source MCP server for the Google Ads API by TagLinc.",
        instructions=INSTRUCTIONS + (DEMO_INSTRUCTIONS if settings.demo else ""),
        website_url=WEBSITE,
        icons=server_icons(),
        version=__version__,
        log_level=settings.log_level,  # type: ignore[arg-type]
        auth=oauth[0] if oauth else None,
        token_verifier=oauth[1] if oauth else None,
    )

    manager = auth or AuthManager(settings)
    if settings.demo:
        # No Google account, no credential checks, nothing written to the real audit log.
        ctx = ToolContext(
            settings=settings,
            client=client
            or AdsClient(
                None,
                login_customer_id=settings.login_customer_id,
                transport=demo_transport(),
                limiter=RateLimiter(limit=100_000),
            ),
            approver=approver or DialogApprover(),
        )
    else:
        ctx = ToolContext(
            settings=settings,
            client=client
            or AdsClient(
                manager.credentials,
                login_customer_id=settings.login_customer_id,
                limiter=RateLimiter(limit=settings.requests_per_minute),
                operations=OperationCounter(limit=settings.daily_operation_limit),
            ),
            auth=manager,
            audit=AuditLog(settings.config_dir) if settings.writes_enabled else None,
            approver=approver or DialogApprover(),
        )
    if Capability.READ in settings.capabilities:
        _register_read_tools(server, settings, manager, ctx.client)
        register_read_tools(server, ctx)
    if Capability.ANALYZE in settings.capabilities:
        register_analyze_tools(server, ctx)
    if settings.writes_enabled:
        register_write_tools(server, ctx)

    return server


def _register_read_tools(
    server: MCPServer, settings: Settings, auth: AuthManager, client: AdsClient
) -> None:
    @server.tool(
        name="ads_server_info",
        title="TagLinc Google Ads server info",
        description=(
            "Report this server's version, enabled capability groups, demo mode and whether "
            "credentials are configured. Use it to check the connection and setup."
        ),
        annotations=_READ_ONLY,
    )
    def ads_server_info() -> ServerInfo:
        status = auth.status()  # reads the store on each call; never returns secrets
        return ServerInfo(
            name=SERVER_NAME,
            version=__version__,
            website=WEBSITE,
            profile=settings.profile,
            enabled_capabilities=sorted(c.value for c in settings.capabilities),
            writes_enabled=settings.writes_enabled,
            demo_mode=settings.demo,
            api_version=API_VERSION,
            default_customer_id=settings.default_customer_id,
            login_customer_id=settings.login_customer_id,
            requests_per_minute=settings.requests_per_minute,
            operations_last_24h=client.operations.used,
            daily_operation_limit=settings.daily_operation_limit or None,
            notes=setup_notes(settings),
            auth_configured=status.state == "configured",
            auth=status,
        )


RETIRED_DEV_ACCESS_NOTE: Final = (
    "A Google Ads developer token is set in the environment. It is ignored: Google retired "
    "developer tokens on 2026-09-09, and API access now follows the access level of the "
    "Google Cloud project that owns your OAuth client."
)


def setup_notes(settings: Settings) -> list[str]:
    """Non-secret setup notes shown by ads_server_info and `doctor`."""
    notes: list[str] = []
    if settings.developer_token_set:
        notes.append(RETIRED_DEV_ACCESS_NOTE)
    if settings.demo:
        notes.append("Demo mode: synthetic accounts and data, no Google account is used.")
    return notes
