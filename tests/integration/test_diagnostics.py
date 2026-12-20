"""Diagnostics rules and the diagnostics / account report tools (demo data).

Every problem planted in the demo account must be found, with evidence, and healthy
campaigns must not be flagged.
"""

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Any

import pytest

from taglinc_google_ads_mcp.demo import DEMO_CUSTOMER_IDS, FakeAdsServer
from taglinc_google_ads_mcp.services import diagnostics as D
from taglinc_google_ads_mcp.services.dates import DateRange
from tests.ads_helpers import call, make_server

SHOES, CAFE = DEMO_CUSTOMER_IDS


async def run(tmp_path: Path, tool: str, args: dict[str, Any] | None = None) -> dict[str, Any]:
    result = await call(make_server(tmp_path, caps="read,analyze"), tool, args or {})
    assert result.is_error is False, result.content
    out: dict[str, Any] = result.structured_content
    return out


def codes(findings: list[dict[str, Any]], campaign_id: str | None = None) -> set[str]:
    return {f["code"] for f in findings if campaign_id is None or f["campaign_id"] == campaign_id}


# ---- the tool on demo data ----------------------------------------------------------------
async def test_every_planted_problem_is_found(tmp_path: Path) -> None:
    out = await run(tmp_path, "ads_campaign_diagnostics")
    findings = out["findings"]
    assert codes(findings, "102") == {"BUDGET_LIMITED", "ADS_DISAPPROVED", "LOW_QUALITY_SCORE"}
    assert codes(findings, "103") == {"SPEND_WITHOUT_CONVERSIONS"}
    assert codes(findings, "104") == {"RANK_LIMITED"}
    assert codes(findings, "106") == {"STATUS_ENDED"}
    assert codes(findings, "101") == set()  # healthy campaign: no findings
    assert "CONVERSION_ACTION_SILENT" in codes(findings)
    assert out["campaigns_checked"] == 5  # enabled campaigns
    assert sum(out["summary"].values()) == len(findings)
    severities = [D.SEVERITY_ORDER[f["severity"]] for f in findings]
    assert severities == sorted(severities)
    assert any("browser" in n for n in out["notes"])


async def test_findings_carry_evidence_and_basis(tmp_path: Path) -> None:
    findings = (await run(tmp_path, "ads_campaign_diagnostics"))["findings"]
    by_code = {(f["campaign_id"], f["code"]): f for f in findings}
    budget = by_code[("102", "BUDGET_LIMITED")]
    assert budget["severity"] == "high"
    assert budget["basis"] == "observed"
    assert budget["evidence"]["lost_to_budget"] == 0.35
    assert budget["evidence"]["google_reason"] is True
    assert budget["evidence"]["daily_budget"]["currency"] == "USD"
    rank = by_code[("104", "RANK_LIMITED")]
    assert rank["evidence"]["search_impression_share_text"] == "below 10%"
    spend = by_code[("103", "SPEND_WITHOUT_CONVERSIONS")]
    assert spend["basis"] == "heuristic"
    assert spend["evidence"]["conversions"] == 0
    assert spend["evidence"]["cost"] > spend["evidence"]["threshold"] > 0
    ads = by_code[("102", "ADS_DISAPPROVED")]
    assert ads["evidence"]["ads"][0]["ad_id"] == "3022"
    keywords = by_code[("102", "LOW_QUALITY_SCORE")]
    assert keywords["evidence"]["keywords"][0]["text"] == "shoes"
    silent = next(f for f in findings if f["code"] == "CONVERSION_ACTION_SILENT")
    assert silent["evidence"]["name"] == "Old lead form"


async def test_campaign_filter_and_no_account_checks(tmp_path: Path) -> None:
    out = await run(
        tmp_path, "ads_campaign_diagnostics", {"campaign_id": 104, "account_checks": False}
    )
    assert out["campaigns_checked"] == 1
    assert codes(out["findings"]) == {"RANK_LIMITED"}
    assert len(out["queries"]) == 4


async def test_high_min_cost_silences_spend_rule(tmp_path: Path) -> None:
    out = await run(tmp_path, "ads_campaign_diagnostics", {"min_cost": 10_000_000})
    assert "SPEND_WITHOUT_CONVERSIONS" not in codes(out["findings"])
    assert out["spend_threshold"] == 10_000_000


async def test_auto_tagging_off_in_euro_account(tmp_path: Path) -> None:
    out = await run(tmp_path, "ads_campaign_diagnostics", {"customer_id": CAFE})
    assert codes(out["findings"]) == {"AUTO_TAGGING_OFF"}


async def test_account_report(tmp_path: Path) -> None:
    out = await run(tmp_path, "ads_account_report", {"date_range": "LAST_30_DAYS"})
    assert out["customer"]["name"] == "Demo Shoe Store"
    assert out["period"]["date_range"].startswith("LAST_30_DAYS")
    assert out["previous_period"]["observed"]["cost"]["amount_micros"] > 0
    assert set(out["changes"]) >= {"cost", "conversions", "roas"}
    top = [r["key"]["campaign_id"] for r in out["top_campaigns"]]
    assert len(top) == 4  # only campaigns with traffic
    assert out["conversion_tracking"] == {
        "enabled_conversion_actions": 4,
        "counted_in_conversions": 3,
        "primary_actions_without_conversions": ["Old lead form"],
        "auto_tagging_enabled": True,
    }
    assert out["diagnostics_summary"]["high"] >= 3
    assert out["google_recommendations"] == {
        "CAMPAIGN_BUDGET": 1,
        "KEYWORD": 1,
        "RESPONSIVE_SEARCH_AD_ASSET": 1,
    }


async def test_account_report_request_count(tmp_path: Path) -> None:
    fake = FakeAdsServer()
    await call(make_server(tmp_path, fake), "ads_account_report", {"top": 2})
    assert len(fake.requests) <= 12


# ---- rules on hand-made rows ---------------------------------------------------------------
def row(**campaign: Any) -> dict[str, Any]:
    metrics = campaign.pop("metrics", {})
    out: dict[str, Any] = {"campaign": {"id": "1", "name": "C", **campaign}, "metrics": metrics}
    return out


@pytest.mark.parametrize(
    ("metrics", "reasons", "expected_severity"),
    [
        ({"searchBudgetLostImpressionShare": 0.25, "impressions": "10"}, [], "high"),
        ({"searchBudgetLostImpressionShare": 0.12, "impressions": "10"}, [], "medium"),
        ({"impressions": "10"}, ["BUDGET_CONSTRAINED"], "medium"),
    ],
)
def test_budget_rule(metrics: dict[str, Any], reasons: list[str], expected_severity: str) -> None:
    findings, _ = D.campaign_findings(
        [row(primaryStatus="LIMITED", primaryStatusReasons=reasons, metrics=metrics)],
        currency="USD",
        min_cost=0,
    )
    (finding,) = [f for f in findings if f.code == "BUDGET_LIMITED"]
    assert finding.severity == expected_severity


def test_budget_advice_when_spending_without_conversions() -> None:
    metrics = {"searchBudgetLostImpressionShare": 0.3, "impressions": "9", "costMicros": "5"}
    findings, _ = D.campaign_findings([row(metrics=metrics)], currency="USD", min_cost=1_000)
    budget = next(f for f in findings if f.code == "BUDGET_LIMITED")
    assert "before raising the budget" in (budget.recommendation or "")


def test_missing_impression_share_is_not_zero() -> None:
    findings, checked = D.campaign_findings(
        [row(primaryStatus="ELIGIBLE", metrics={"impressions": "100"})],
        currency=None,
        min_cost=0,
    )
    assert checked == 1
    assert findings == []
    assert D.share_text(None) == "not available"
    assert D.share_text(0.0999) == "below 10%"
    assert D.share_text(0.5) == "50%"


def test_no_impressions_and_unexplained_status() -> None:
    findings, _ = D.campaign_findings(
        [row(primaryStatus="NOT_ELIGIBLE", primaryStatusReasons=["CAMPAIGN_DRAFT"], metrics={})],
        currency=None,
        min_cost=0,
    )
    assert {f.code for f in findings} == {"NO_IMPRESSIONS", "STATUS_NOT_ELIGIBLE"}
    assert next(f for f in findings if f.code == "STATUS_NOT_ELIGIBLE").severity == "high"


def test_campaign_without_traffic_comes_from_status_rows() -> None:
    ended = row(primaryStatus="ENDED", primaryStatusReasons=["CAMPAIGN_ENDED"])
    findings, checked = D.campaign_findings([], currency=None, min_cost=0, status_rows=[ended])
    assert checked == 1
    assert {f.code for f in findings} == {"STATUS_ENDED"}


def test_limited_with_other_reasons_is_reported() -> None:
    limited = row(
        primaryStatus="LIMITED",
        primaryStatusReasons=["AD_GROUPS_PAUSED"],
        metrics={"impressions": "5"},
    )
    findings, _ = D.campaign_findings([limited], currency=None, min_cost=0)
    assert {f.code for f in findings} == {"STATUS_LIMITED"}


def test_rows_split_by_segment_are_summed_per_campaign() -> None:
    rows = [
        row(metrics={"impressions": "10", "clicks": "2", "costMicros": "3000000"}),
        row(metrics={"impressions": "10", "clicks": "2", "costMicros": "3000000"}),
    ]
    findings, checked = D.campaign_findings(rows, currency="USD", min_cost=5)
    assert checked == 1
    spend = next(f for f in findings if f.code == "SPEND_WITHOUT_CONVERSIONS")
    assert spend.evidence["cost"] == 6.0


def test_policy_limited_ads() -> None:
    ad = {
        "campaign": {"id": "1", "name": "C"},
        "adGroupAd": {"ad": {"id": "9"}, "policySummary": {"approvalStatus": "APPROVED_LIMITED"}},
    }
    (finding,) = D.ad_findings([ad])
    assert finding.code == "ADS_LIMITED_BY_POLICY"
    assert finding.severity == "medium"


def test_account_rules() -> None:
    dates = DateRange(date(2026, 11, 1), date(2026, 11, 30))
    none_counted = D.account_findings(
        customer={"autoTaggingEnabled": True},
        actions=[{"conversionAction": {"id": "1", "includeInConversionsMetric": False}}],
        conversions_by_action=[],
        account_clicks=100,
        dates=dates,
    )
    assert {f.code for f in none_counted} == {"NO_PRIMARY_CONVERSION_ACTION"}
    quiet_account = D.account_findings(
        customer={},
        actions=[{"conversionAction": {"id": "1", "includeInConversionsMetric": True}}],
        conversions_by_action=[],
        account_clicks=0,  # no clicks: silence proves nothing
        dates=dates,
    )
    assert quiet_account == []
