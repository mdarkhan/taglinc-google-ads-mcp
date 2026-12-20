"""READ and ANALYZE tools over MCP against the demo fake (same client as real use)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from mcp import Client

from taglinc_google_ads_mcp.api.errors import MANAGER_HINT
from taglinc_google_ads_mcp.demo import DEMO_CUSTOMER_IDS, DEMO_MANAGER_ID, FakeAdsServer
from taglinc_google_ads_mcp.models import UNTRUSTED_NOTE
from taglinc_google_ads_mcp.services.metrics import FORMULAS
from tests.ads_helpers import call, error_of, make_server

SHOES, CAFE = DEMO_CUSTOMER_IDS


async def data(tmp_path: Path, tool: str, args: dict[str, Any] | None = None) -> dict[str, Any]:
    result = await call(make_server(tmp_path, caps="read,analyze"), tool, args or {})
    assert result.is_error is False, result.content
    out: dict[str, Any] = result.structured_content
    return out


# ---- read ------------------------------------------------------------------------------
async def test_list_campaigns_with_budget_in_currency(tmp_path: Path) -> None:
    out = await data(tmp_path, "ads_list_campaigns")
    assert out["account"] == {
        "customer_id": SHOES,
        "currency_code": "USD",
        "time_zone": "America/New_York",
    }
    by_id = {c["campaign_id"]: c for c in out["items"]}
    assert set(by_id) == {"101", "102", "103", "104", "105", "106"}
    assert by_id["101"]["daily_budget"] == {
        "amount_micros": 50_000_000,
        "amount": "50",
        "currency": "USD",
    }
    assert by_id["102"]["primary_status"] == "LIMITED"
    assert by_id["104"]["budget_shared"] is True
    assert "REMOVED" in out["query"]
    assert UNTRUSTED_NOTE in out["notes"]
    assert out["truncated"] is False


async def test_list_campaigns_filter_limit_and_truncation(tmp_path: Path) -> None:
    display = await data(tmp_path, "ads_list_campaigns", {"channel": "DISPLAY"})
    assert [c["campaign_id"] for c in display["items"]] == ["103"]
    limited = await data(tmp_path, "ads_list_campaigns", {"limit": 2})
    assert limited["count"] == 2
    assert limited["truncated"] is True


async def test_get_campaign_shows_status_reasons_and_networks(tmp_path: Path) -> None:
    out = await data(tmp_path, "ads_get_campaign", {"campaign_id": 102})
    (item,) = out["items"]
    assert item["primary_status_reasons"] == ["BUDGET_CONSTRAINED", "HAS_ADS_DISAPPROVED"]
    assert item["network_settings"]["targetSearchNetwork"] is True


async def test_get_campaign_unknown_id_is_not_found(tmp_path: Path) -> None:
    # Found with MCP Inspector (ADS-9): an unknown ID used to return an empty list.
    result = await call(
        make_server(tmp_path, caps="read"), "ads_get_campaign", {"campaign_id": 999999}
    )
    error = error_of(result)
    assert error["kind"] == "not_found"
    assert "999999" in error["message"]


async def test_budgets_ad_groups_ads_keywords(tmp_path: Path) -> None:
    budgets = await data(tmp_path, "ads_list_budgets")
    shared = next(b for b in budgets["items"] if b["shared"])
    assert shared["campaigns_using_it"] == 2
    groups = await data(tmp_path, "ads_list_ad_groups", {"campaign_id": 102})
    assert {g["ad_group_id"] for g in groups["items"]} == {"2021", "2022"}
    assert groups["items"][0]["cpc_bid"]["currency"] == "USD"
    ads = await data(tmp_path, "ads_list_ads", {"ad_group_id": 2021})
    disapproved = next(a for a in ads["items"] if a["approval_status"] == "DISAPPROVED")
    assert disapproved["ad_id"] == "3022"
    assert disapproved["headlines"][0] == "Best Running Shoes Guaranteed"
    negatives = await data(tmp_path, "ads_list_keywords", {"negative": True})
    assert [k["text"] for k in negatives["items"]] == ["free"]
    keywords = await data(tmp_path, "ads_list_keywords", {"ad_group_id": 2021, "negative": False})
    assert {k["quality_score"] for k in keywords["items"]} == {6, 3}


async def test_conversion_actions_recommendations_customer(tmp_path: Path) -> None:
    actions = await data(tmp_path, "ads_list_conversion_actions")
    assert {a["name"]: a["primary_for_goal"] for a in actions["items"]}["Add to cart"] is False
    recs = await data(tmp_path, "ads_list_recommendations", {"campaign_id": 102})
    assert {r["type"] for r in recs["items"]} == {"CAMPAIGN_BUDGET", "KEYWORD"}
    customer = await data(tmp_path, "ads_get_customer", {"customer_id": CAFE})
    assert customer["customer"]["currency_code"] == "EUR"
    assert customer["customer"]["test_account"] is True


async def test_hierarchy_on_manager(tmp_path: Path) -> None:
    out = await data(tmp_path, "ads_list_account_hierarchy", {"customer_id": DEMO_MANAGER_ID})
    assert {a["customer_id"] for a in out["items"]} == {DEMO_MANAGER_ID, SHOES, CAFE}
    assert out["account"]["customer_id"] == DEMO_MANAGER_ID


async def test_gaql_query_validates_and_adds_limit(tmp_path: Path) -> None:
    out = await data(
        tmp_path,
        "ads_gaql_query",
        {
            "query": "select campaign.id, campaign.name from campaign order by campaign.id",
            "limit": 2,
        },
    )
    assert out["query"].endswith("ORDER BY campaign.id LIMIT 2")
    assert [r["campaign"]["id"] for r in out["rows"]] == ["101", "102"]
    assert any("LIMIT 2 was added" in n for n in out["notes"])


async def test_gaql_query_rejects_or(tmp_path: Path) -> None:
    server = make_server(tmp_path, caps="read,analyze")
    result = await call(
        server,
        "ads_gaql_query",
        {"query": "SELECT campaign.id FROM campaign WHERE campaign.id = 1 OR campaign.id = 2"},
    )
    error = error_of(result)
    assert error["kind"] == "invalid_argument"
    assert "OR" in error["message"]


async def test_gaql_fields(tmp_path: Path) -> None:
    out = await data(tmp_path, "ads_list_gaql_fields", {"prefix": "metrics."})
    assert {"metrics.clicks", "metrics.cost_micros"} <= {f["name"] for f in out["items"]}
    bad = await call(make_server(tmp_path), "ads_list_gaql_fields", {"prefix": "x' OR"})
    assert error_of(bad)["kind"] == "invalid_argument"


# ---- analyze -----------------------------------------------------------------------------
async def test_performance_report_campaign_level(tmp_path: Path) -> None:
    out = await data(tmp_path, "ads_performance_report", {"date_range": "LAST_30_DAYS"})
    assert out["formulas"] == FORMULAS
    assert out["date_range"].startswith("LAST_30_DAYS (")
    assert "segments.date DURING LAST_30_DAYS" in out["query"]
    rows = {r["key"]["campaign_id"]: r for r in out["rows"]}
    assert set(rows) == {"101", "102", "103", "104"}  # the paused campaign had no traffic
    costs = [r["observed"]["cost"]["amount_micros"] for r in out["rows"]]
    assert costs == sorted(costs, reverse=True)
    assert out["totals"]["observed"]["cost"]["amount_micros"] == sum(costs)
    display = rows["103"]
    assert display["observed"]["conversions"] == 0
    assert display["calculated"]["cost_per_conversion"] is None
    assert display["observed"]["cost"]["currency"] == "USD"
    assert rows["101"]["calculated"]["roas"] > 0
    assert any("not comparable" in n for n in out["notes"])


async def test_performance_report_levels_and_currency(tmp_path: Path) -> None:
    account = await data(tmp_path, "ads_performance_report", {"level": "account"})
    assert len(account["rows"]) == 1
    euro = await data(tmp_path, "ads_performance_report", {"customer_id": CAFE})
    assert euro["totals"]["observed"]["cost"]["currency"] == "EUR"
    groups = await data(
        tmp_path, "ads_performance_report", {"level": "ad_group", "campaign_id": 102}
    )
    assert {r["key"]["ad_group_id"] for r in groups["rows"]} == {"2021", "2022"}
    by_clicks = await data(tmp_path, "ads_performance_report", {"sort_by": "clicks", "limit": 1})
    assert by_clicks["truncated"] is True
    assert by_clicks["row_count"] == 4


async def test_explicit_dates_and_bad_ranges(tmp_path: Path) -> None:
    out = await data(
        tmp_path,
        "ads_performance_report",
        {"level": "account", "start_date": "2026-11-01", "end_date": "2026-11-07"},
    )
    assert "BETWEEN '2026-11-01' AND '2026-11-07'" in out["query"]
    server = make_server(tmp_path)
    bad = await call(server, "ads_performance_report", {"start_date": "2026-11-01"})
    assert error_of(bad)["kind"] == "invalid_argument"


async def test_compare_periods(tmp_path: Path) -> None:
    out = await data(tmp_path, "ads_compare_periods", {"date_range": "LAST_7_DAYS"})
    a_start, b_end = out["period_a"]["date_range"], out["period_b"]["date_range"]
    assert a_start.startswith("LAST_7_DAYS")
    assert set(out["changes"]) >= {"cost", "clicks", "ctr", "roas"}
    deltas = [abs(r["cost_a"] - r["cost_b"]) for r in out["rows"]]
    assert deltas == sorted(deltas, reverse=True)
    del b_end
    custom = await data(
        tmp_path,
        "ads_compare_periods",
        {
            "start_date": "2026-11-15",
            "end_date": "2026-11-21",
            "compare_start_date": "2026-11-01",
            "compare_end_date": "2026-11-07",
        },
    )
    assert custom["period_b"]["date_range"] == "2026-11-01 to 2026-11-07"


async def test_search_terms_report(tmp_path: Path) -> None:
    out = await data(tmp_path, "ads_search_terms_report", {"campaign_id": 102})
    statuses = {r["search_term"]: r["status"] for r in out["rows"]}
    assert statuses["free running shoes"] == "EXCLUDED"
    assert statuses["running shoes"] == "ADDED"
    assert UNTRUSTED_NOTE in out["notes"]
    filtered = await data(tmp_path, "ads_search_terms_report", {"min_clicks": 10_000})
    assert filtered["rows"] == []


async def test_search_query_analysis_finds_waste(tmp_path: Path) -> None:
    out = await data(tmp_path, "ads_search_query_analysis", {"limit": 50})
    candidates = {c["search_term"] for c in out["negative_keyword_candidates"]}
    assert {"running shoes repair near me", "jobs at running shoe store"} <= candidates
    assert "free running shoes" not in candidates  # already excluded
    assert "running shoes" not in candidates  # converts
    assert 0 < out["zero_conversion_cost"] < out["total_cost"]
    assert any(g["ngram"] == "running" for g in out["ngrams"])
    assert any("heuristics" in n for n in out["notes"])
    strict = await data(tmp_path, "ads_search_query_analysis", {"min_cost": 1_000_000})
    assert strict["negative_keyword_candidates"] == []


async def test_ad_performance_shows_disapproved_ad(tmp_path: Path) -> None:
    out = await data(tmp_path, "ads_ad_performance", {"ad_group_id": 2021})
    keys = {r["key"]["ad_group_ad_ad_id"]: r["key"] for r in out["rows"]}
    assert keys["3022"]["ad_group_ad_policy_summary_approval_status"] == "DISAPPROVED"


async def test_conversion_report(tmp_path: Path) -> None:
    out = await data(tmp_path, "ads_conversion_report")
    by_name = {i["name"]: i for i in out["items"]}
    assert by_name["Old lead form"]["all_conversions"] == 0
    assert by_name["Add to cart"]["conversions"] == 0
    assert by_name["Add to cart"]["all_conversions"] > 0
    assert by_name["Purchase"]["conversion_action_id"] == "6001"
    per_campaign = await data(tmp_path, "ads_conversion_report", {"campaign_id": 101})
    assert "FROM campaign" in per_campaign["query"]


async def test_device_network_report(tmp_path: Path) -> None:
    out = await data(tmp_path, "ads_device_network_report", {"limit": 100})
    devices = {r["key"]["segments_device"] for r in out["rows"]}
    networks = {r["key"]["segments_ad_network_type"] for r in out["rows"]}
    assert devices == {"MOBILE", "DESKTOP", "TABLET"}
    assert {"SEARCH", "SEARCH_PARTNERS", "CONTENT"} <= networks
    per_campaign = await data(
        tmp_path, "ads_device_network_report", {"level": "campaign", "campaign_id": 101}
    )
    assert {r["key"]["campaign_id"] for r in per_campaign["rows"]} == {"101"}


# ---- shared behaviour -------------------------------------------------------------------
async def test_unknown_customer_explains_manager(tmp_path: Path) -> None:
    result = await call(make_server(tmp_path), "ads_list_campaigns", {"customer_id": "9999999999"})
    error = error_of(result)
    assert error["kind"] == "permission"
    assert error["hint"] == MANAGER_HINT


async def test_no_customer_configured(tmp_path: Path) -> None:
    server = make_server(tmp_path, default_customer=False)
    error = error_of(await call(server, "ads_performance_report"))
    assert error["kind"] == "invalid_argument"
    assert "TAGLINC_GOOGLE_ADS_DEFAULT_CUSTOMER_ID" in error["hint"]


async def test_account_facts_are_fetched_once(tmp_path: Path) -> None:
    fake = FakeAdsServer()
    server = make_server(tmp_path, fake)
    async with Client(server) as client:
        await client.call_tool("ads_list_campaigns", {})
        await client.call_tool("ads_list_budgets", {})
    customer_queries = [r for r in fake.requests if b"FROM customer LIMIT 1" in r.content]
    assert len(customer_queries) == 1


@pytest.mark.parametrize("tool", ["ads_list_campaigns", "ads_performance_report"])
async def test_customer_id_with_hyphens(tmp_path: Path, tool: str) -> None:
    out = await data(tmp_path, tool, {"customer_id": "100-000-0003"})
    assert out["account"]["customer_id"] == CAFE
