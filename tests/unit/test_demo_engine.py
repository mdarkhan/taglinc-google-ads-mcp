"""The demo's GAQL engine: operators, grouping, sums, sorting and real-API row shapes."""

from __future__ import annotations

from datetime import date

import pytest

from taglinc_google_ads_mcp.demo import DEMO_CUSTOMER_IDS, DEMO_MANAGER_ID
from taglinc_google_ads_mcp.demo.data import demo_accounts
from taglinc_google_ads_mcp.demo.engine import (
    DemoAccountData,
    DemoQueryError,
    run_query,
    search_fields,
)

TODAY = date(2026, 12, 10)
ACCOUNTS = demo_accounts(DEMO_MANAGER_ID, DEMO_CUSTOMER_IDS)


def data(customer_id: str = DEMO_CUSTOMER_IDS[0]) -> DemoAccountData:
    return DemoAccountData(ACCOUNTS[customer_id], ACCOUNTS, TODAY)


def ids(rows: list[dict[str, object]], top: str = "campaign") -> list[str]:
    return [str(r[top]["id"]) for r in rows]  # type: ignore[index]


@pytest.mark.parametrize(
    ("where", "expected"),
    [
        ("campaign.status = ENABLED", ["101", "102", "103", "104", "106"]),
        ("campaign.status != ENABLED", ["105"]),
        ("campaign.id IN (101, 103)", ["101", "103"]),
        ("campaign.status NOT IN (PAUSED, REMOVED)", ["101", "102", "103", "104", "106"]),
        ("campaign.name LIKE '%search%'", ["101", "102", "104"]),
        ("campaign.name NOT LIKE '%search%'", ["103", "105", "106"]),
        ("campaign.name REGEXP_MATCH '^Brand'", ["101"]),
        ("campaign.name NOT REGEXP_MATCH 'Search'", ["103", "105", "106"]),
        ("campaign.id > 103", ["104", "105", "106"]),
        ("campaign.id >= 104", ["104", "105", "106"]),
        ("campaign.id < 102", ["101"]),
        ("campaign.id <= 101", ["101"]),
        ("campaign.end_date_time IS NULL", ["101", "102", "103", "104", "105", "106"]),
        ("campaign.start_date_time IS NOT NULL", ["101", "102", "103", "104", "105", "106"]),
        ("campaign.network_settings.target_content_network = TRUE", ["103"]),
        ("campaign.id BETWEEN 102 AND 103", ["102", "103"]),
    ],
)
def test_where_operators(where: str, expected: list[str]) -> None:
    rows = run_query(data(), f"SELECT campaign.id FROM campaign WHERE {where} ORDER BY campaign.id")
    assert ids(rows) == expected


def test_metrics_are_grouped_and_summed_like_google() -> None:
    daily = run_query(
        data(),
        "SELECT campaign.id, segments.date, metrics.clicks FROM campaign "
        "WHERE campaign.id = 101 AND segments.date DURING LAST_7_DAYS",
    )
    total = run_query(
        data(),
        "SELECT campaign.id, metrics.clicks, metrics.cost_micros, metrics.conversions "
        "FROM campaign WHERE campaign.id = 101 AND segments.date DURING LAST_7_DAYS",
    )
    assert len(daily) == 7
    assert len(total) == 1
    assert isinstance(total[0]["metrics"]["clicks"], str)  # int64 as string, as in real API
    assert isinstance(total[0]["metrics"]["costMicros"], str)
    assert isinstance(total[0]["metrics"]["conversions"], int | float)
    summed = sum(int(r["metrics"]["clicks"]) for r in daily)
    assert abs(summed - int(total[0]["metrics"]["clicks"])) <= 7  # per-row rounding only
    assert total[0]["campaign"]["resourceName"].endswith("/campaigns/101")


def test_between_dates_order_and_limit() -> None:
    rows = run_query(
        data(),
        "SELECT segments.date, metrics.impressions FROM customer WHERE segments.date "
        "BETWEEN '2026-12-01' AND '2026-12-05' ORDER BY segments.date DESC LIMIT 3",
    )
    assert [r["segments"]["date"] for r in rows] == ["2026-12-05", "2026-12-04", "2026-12-03"]


def test_conversion_action_segment() -> None:
    rows = run_query(
        data(),
        "SELECT segments.conversion_action_name, metrics.conversions, metrics.all_conversions "
        "FROM customer WHERE segments.date DURING LAST_30_DAYS",
    )
    by_name = {r["segments"]["conversionActionName"]: r["metrics"] for r in rows}
    assert by_name["Add to cart"]["conversions"] == 0
    assert by_name["Add to cart"]["allConversions"] > 0
    assert by_name["Old lead form"]["allConversions"] == 0
    assert by_name["Purchase"]["conversions"] > by_name["Newsletter sign-up"]["conversions"]


def test_entity_records_and_manager_hierarchy() -> None:
    assert (
        len(run_query(data(), "SELECT ad_group_criterion.keyword.text FROM ad_group_criterion"))
        == 6
    )
    clients = run_query(
        data(DEMO_MANAGER_ID),
        "SELECT customer_client.id, customer_client.level FROM customer_client",
    )
    assert {c["customerClient"]["level"] for c in clients} == {"0", "1"}
    assert len(run_query(data(), "SELECT recommendation.type FROM recommendation")) == 3


@pytest.mark.parametrize(
    "query",
    [
        "SELECT customer_client.id FROM customer_client",  # not a manager
        "SELECT x.y FROM unknown_resource",
        "SELECT metrics.clicks FROM campaign_budget",
        "SELECT campaign.id FROM campaign WHERE campaign.labels CONTAINS ANY ('x')",
        "SELECT campaign.id FROM campaign; x",
    ],
)
def test_unsupported_queries(query: str) -> None:
    with pytest.raises(DemoQueryError):
        run_query(data(), query)


def test_field_search() -> None:
    names = [f["name"] for f in search_fields("SELECT name WHERE name LIKE 'metrics.c%'")]
    assert names == ["metrics.clicks", "metrics.conversions", "metrics.cost_micros"]
