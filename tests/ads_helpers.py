"""Shared helpers: a server wired to the in-memory fake Google Ads API."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from mcp import Client

from taglinc_google_ads_mcp.api import AdsClient, RateLimiter, RetryPolicy
from taglinc_google_ads_mcp.auth import AuthManager
from taglinc_google_ads_mcp.config import load_settings
from taglinc_google_ads_mcp.demo import DEMO_DEFAULT_CUSTOMER, FakeAdsServer, demo_transport
from taglinc_google_ads_mcp.safety import AuditLog
from taglinc_google_ads_mcp.server import build_server

ALL = "read,analyze,create,update,budget,activate,delete"


def fake_client(fake: FakeAdsServer | None = None) -> AdsClient:
    return AdsClient(
        None,
        transport=demo_transport(fake or FakeAdsServer()),
        limiter=RateLimiter(limit=100_000),
        retry=RetryPolicy(max_attempts=1),
    )


def make_server(
    config_dir: Path,
    fake: FakeAdsServer | None = None,
    *,
    caps: str = ALL,
    env: dict[str, str] | None = None,
    auth: AuthManager | None = None,
    default_customer: bool = True,
) -> Any:
    values = {
        "TAGLINC_GOOGLE_ADS_CAPABILITIES": caps,
        "TAGLINC_GOOGLE_ADS_CONFIG_DIR": str(config_dir),
    }
    if default_customer:
        values["TAGLINC_GOOGLE_ADS_DEFAULT_CUSTOMER_ID"] = DEMO_DEFAULT_CUSTOMER
    values.update(env or {})
    return build_server(load_settings(values), auth=auth, client=fake_client(fake))


async def call(server: Any, tool: str, args: dict[str, Any] | None = None, **kw: Any) -> Any:
    async with Client(server, **kw) as client:
        return await client.call_tool(tool, args or {})


async def preview_then_apply(
    server: Any, tool: str, args: dict[str, Any], *, client_kw: Any = None, **extra: Any
) -> tuple[Any, Any]:
    async with Client(server, **(client_kw or {})) as client:
        preview = await client.call_tool(tool, args)
        assert preview.is_error is False, preview.content
        token = preview.structured_content["confirmation_token"]
        applied = await client.call_tool(tool, {**args, "confirmation_token": token, **extra})
    return preview.structured_content, applied


def error_of(result: Any) -> dict[str, Any]:
    assert result.is_error is True, result.structured_content
    text = result.content[0].text
    payload = json.loads(text[text.index("{") :])
    error: dict[str, Any] = payload["error"]
    return error


def audit_outcomes(config_dir: Path) -> list[str]:
    return [e["outcome"] for e in AuditLog(config_dir).read()]
