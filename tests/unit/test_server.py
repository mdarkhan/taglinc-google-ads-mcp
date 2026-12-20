from __future__ import annotations

import pytest
from mcp import Client

from taglinc_google_ads_mcp import __version__
from taglinc_google_ads_mcp.api import API_VERSION
from taglinc_google_ads_mcp.config import load_settings
from taglinc_google_ads_mcp.demo import DEMO_CUSTOMER_IDS, DEMO_MANAGER_ID
from taglinc_google_ads_mcp.server import build_server
from tests.conftest import (
    ACTIVATE_TOOLS,
    BUDGET_TOOLS,
    CREATE_TOOLS,
    DEFAULT_TOOLS,
    DELETE_TOOLS,
    READ_TOOLS,
    UPDATE_TOOLS,
)


async def test_lists_server_info_tool_with_read_only_annotations() -> None:
    async with Client(build_server(load_settings({}))) as client:
        result = await client.list_tools()

    tools = {t.name: t for t in result.tools}
    assert set(tools) == DEFAULT_TOOLS
    for each in tools.values():
        assert each.annotations is not None
        assert each.annotations.read_only_hint is True, each.name
        assert each.output_schema is not None, each.name
    tool = tools["ads_server_info"]
    assert tool.annotations is not None
    assert tool.annotations.read_only_hint is True
    assert tool.annotations.destructive_hint is False
    assert tool.output_schema is not None
    assert "enabled_capabilities" in tool.output_schema["properties"]


async def test_server_info_reports_settings() -> None:
    settings = load_settings(
        {
            "TAGLINC_GOOGLE_ADS_CAPABILITIES": "read,analyze,update",
            "TAGLINC_GOOGLE_ADS_DEMO": "1",
            "TAGLINC_GOOGLE_ADS_DEFAULT_CUSTOMER_ID": "123-456-7890",
            "TAGLINC_GOOGLE_ADS_DEVELOPER_TOKEN": "CANARYdevTOKENmustNEVERleak",
            "TAGLINC_GOOGLE_ADS_PROFILE": "agency",
        }
    )
    async with Client(build_server(settings)) as client:
        result = await client.call_tool("ads_server_info", {})

    assert result.is_error is False
    data = result.structured_content
    assert data is not None
    assert data["version"] == __version__
    assert data["enabled_capabilities"] == ["analyze", "read", "update"]
    assert data["writes_enabled"] is True
    assert data["demo_mode"] is True
    assert data["default_customer_id"] == "1234567890"
    assert data["login_customer_id"] == DEMO_MANAGER_ID
    assert data["api_version"] == API_VERSION
    assert data["operations_last_24h"] == 0
    assert data["daily_operation_limit"] is None
    assert any("retired" in note for note in data["notes"])
    assert "CANARYdevTOKEN" not in str(result)
    assert data["profile"] == "agency"
    assert data["auth_configured"] is False
    # Text fallback for clients that ignore structured content.
    assert result.content
    assert result.content[0].type == "text"


async def test_unknown_tool_is_an_error() -> None:
    async with Client(build_server(load_settings({}))) as client:
        result = await client.call_tool("ads_does_not_exist", {})
    assert result.is_error is True


async def test_demo_lists_accessible_customers() -> None:
    settings = load_settings({"TAGLINC_GOOGLE_ADS_DEMO": "1"})
    async with Client(build_server(settings)) as client:
        result = await client.call_tool("ads_list_accessible_customers", {})
    assert result.is_error is False
    data = result.structured_content
    assert data is not None
    assert data["source"] == "google_ads"
    assert data["customer_ids"] == sorted([DEMO_MANAGER_ID, *DEMO_CUSTOMER_IDS])
    assert any("Demo data" in note for note in data["notes"])


@pytest.mark.parametrize(
    ("group", "expected"),
    [
        ("create", CREATE_TOOLS),
        ("update", UPDATE_TOOLS),
        ("budget", BUDGET_TOOLS),
        ("activate", ACTIVATE_TOOLS),
        ("delete", DELETE_TOOLS),
    ],
)
async def test_each_write_group_registers_only_its_tools(
    group: str, expected: frozenset[str]
) -> None:
    settings = load_settings({"TAGLINC_GOOGLE_ADS_CAPABILITIES": f"read,{group}"})
    async with Client(build_server(settings)) as client:
        tools = {t.name: t for t in (await client.list_tools()).tools}
    assert set(tools) == READ_TOOLS | expected
    for name in expected:
        annotations = tools[name].annotations
        assert annotations is not None
        assert annotations.read_only_hint is False
