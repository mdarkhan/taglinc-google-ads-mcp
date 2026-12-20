"""Campaign and account diagnostics from Google Ads data, each finding with its evidence.

Rules are deliberately simple and documented (docs/diagnostics.md). Every finding says
whether it is an observed fact from Google (``basis="observed"``, e.g. a disapproved ad or
Google's own BUDGET_CONSTRAINED reason) or a heuristic judgement (``basis="heuristic"``,
e.g. "spent X without conversions"). Recommendations are suggestions, never applied.

Impression share is not additive: it is read per campaign for the whole range (no date
segment) and never summed. Google leaves it out when it isn't available, and reports
values below 10 % as 0.0999.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
from typing import Any, Final, Literal

from pydantic import BaseModel, Field

from taglinc_google_ads_mcp.api.encoding import as_int, money
from taglinc_google_ads_mcp.services import gaql
from taglinc_google_ads_mcp.services.dates import DateRange
from taglinc_google_ads_mcp.services.gaql import Gaql
from taglinc_google_ads_mcp.services.metrics import MetricSum
from taglinc_google_ads_mcp.services.reports import get, text

Severity = Literal["high", "medium", "low", "info"]
SEVERITY_ORDER: Final = {"high": 0, "medium": 1, "low": 2, "info": 3}
BELOW_TEN_PERCENT: Final = 0.0999  # Google's value for "< 10 %"
BUDGET_LOST_MEDIUM: Final = 0.10
BUDGET_LOST_HIGH: Final = 0.20
RANK_LOST_MEDIUM: Final = 0.40
LOW_QUALITY_SCORE: Final = 3
LIMITED_APPROVALS: Final = ("DISAPPROVED", "AREA_OF_INTEREST_ONLY", "APPROVED_LIMITED")
STATUS_SEVERITY: Final[dict[str, Severity]] = {
    "NOT_ELIGIBLE": "high",
    "MISCONFIGURED": "high",
    "LIMITED": "medium",
    "ENDED": "low",
    "LEARNING": "info",
    "PENDING": "info",
}
# Reasons that already have their own, more specific finding.
EXPLAINED_REASONS: Final = frozenset({"BUDGET_CONSTRAINED", "HAS_ADS_DISAPPROVED"})


class Finding(BaseModel):
    code: str
    severity: Severity
    basis: Literal["observed", "heuristic"] = Field(
        description="observed: stated by Google; heuristic: TagLinc's rule on Google's data."
    )
    title: str
    campaign_id: str | None = None
    campaign_name: str | None = None
    evidence: dict[str, Any] = Field(description="The values the finding is based on.")
    recommendation: str | None = Field(
        default=None, description="A suggestion for a person to consider; nothing is changed."
    )


# ---- queries -----------------------------------------------------------------------------
def campaign_health_query(dates: DateRange, campaign_id: int | None) -> str:
    where = [dates.condition(), gaql.enum_eq("campaign.status", "ENABLED")]
    if campaign_id is not None:
        where.append(gaql.id_in("campaign.id", [campaign_id]))
    return Gaql(
        select=[
            "campaign.id",
            "campaign.name",
            "campaign.advertising_channel_type",
            "campaign.primary_status",
            "campaign.primary_status_reasons",
            "campaign.bidding_strategy_type",
            "campaign_budget.amount_micros",
            "campaign_budget.explicitly_shared",
            "metrics.impressions",
            "metrics.clicks",
            "metrics.cost_micros",
            "metrics.conversions",
            "metrics.conversions_value",
            "metrics.all_conversions",
            "metrics.search_impression_share",
            "metrics.search_budget_lost_impression_share",
            "metrics.search_rank_lost_impression_share",
        ],
        resource="campaign",
        where=where,
    ).build()


def campaign_status_query(campaign_id: int | None) -> str:
    """Every enabled campaign, without metrics: a query with metrics skips campaigns that
    had no traffic, and those are exactly the ones whose status matters."""
    where = [gaql.enum_eq("campaign.status", "ENABLED")]
    if campaign_id is not None:
        where.append(gaql.id_in("campaign.id", [campaign_id]))
    return Gaql(
        select=[
            "campaign.id",
            "campaign.name",
            "campaign.advertising_channel_type",
            "campaign.primary_status",
            "campaign.primary_status_reasons",
            "campaign_budget.amount_micros",
            "campaign_budget.explicitly_shared",
        ],
        resource="campaign",
        where=where,
        limit=10_000,
    ).build()


def disapproved_ads_query(campaign_id: int | None) -> str:
    where = [
        gaql.enum_eq("campaign.status", "ENABLED"),
        gaql.enum_eq("ad_group.status", "ENABLED"),
        gaql.enum_eq("ad_group_ad.status", "ENABLED"),
        gaql.enum_in("ad_group_ad.policy_summary.approval_status", LIMITED_APPROVALS),
    ]
    if campaign_id is not None:
        where.append(gaql.id_in("campaign.id", [campaign_id]))
    return Gaql(
        select=[
            "ad_group_ad.ad.id",
            "ad_group_ad.policy_summary.approval_status",
            "ad_group.id",
            "campaign.id",
            "campaign.name",
        ],
        resource="ad_group_ad",
        where=where,
        limit=1000,
    ).build()


def low_quality_keywords_query(campaign_id: int | None) -> str:
    where = [
        gaql.enum_eq("ad_group_criterion.type", "KEYWORD"),
        gaql.enum_eq("ad_group_criterion.status", "ENABLED"),
        gaql.eq("ad_group_criterion.negative", False),
        gaql.enum_eq("ad_group.status", "ENABLED"),
        gaql.enum_eq("campaign.status", "ENABLED"),
        gaql.compare("ad_group_criterion.quality_info.quality_score", "<=", LOW_QUALITY_SCORE),
    ]
    if campaign_id is not None:
        where.append(gaql.id_in("campaign.id", [campaign_id]))
    return Gaql(
        select=[
            "ad_group_criterion.criterion_id",
            "ad_group_criterion.keyword.text",
            "ad_group_criterion.quality_info.quality_score",
            "campaign.id",
            "campaign.name",
        ],
        resource="ad_group_criterion",
        where=where,
        limit=1000,
    ).build()


def conversion_actions_query() -> str:
    return Gaql(
        select=[
            "conversion_action.id",
            "conversion_action.name",
            "conversion_action.status",
            "conversion_action.include_in_conversions_metric",
            "conversion_action.primary_for_goal",
        ],
        resource="conversion_action",
        where=[gaql.enum_eq("conversion_action.status", "ENABLED")],
        limit=1000,
    ).build()


def conversions_by_action_query(dates: DateRange) -> str:
    return Gaql(
        select=["segments.conversion_action", "metrics.all_conversions"],
        resource="customer",
        where=[dates.condition()],
    ).build()


# ---- rules -------------------------------------------------------------------------------
def _share(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        return round(float(value), 4)
    except (TypeError, ValueError):
        return None


def share_text(value: float | None) -> str:
    if value is None:
        return "not available"
    if value <= BELOW_TEN_PERCENT:
        return "below 10%"
    return f"{value:.0%}"


def _finding(code: str, severity: Severity, basis: str, title: str, **kw: Any) -> Finding:
    return Finding(code=code, severity=severity, basis=basis, title=title, **kw)  # type: ignore[arg-type]


def campaign_findings(
    rows: Iterable[dict[str, Any]],
    *,
    currency: str | None,
    min_cost: float,
    status_rows: Iterable[dict[str, Any]] = (),
) -> tuple[list[Finding], int]:
    """Findings per enabled campaign. Returns (findings, campaigns checked).

    ``rows`` carry metrics; ``status_rows`` (no metrics) add campaigns without traffic.
    """
    campaigns: dict[str, dict[str, Any]] = {}
    sums: dict[str, MetricSum] = defaultdict(MetricSum)
    for row in rows:
        cid = str(get(row, "campaign.id") or "")
        campaigns.setdefault(cid, row)
        sums[cid].add_row(row.get("metrics"))
    for row in status_rows:
        cid = str(get(row, "campaign.id") or "")
        if cid not in campaigns:
            campaigns[cid] = row
            sums[cid] = MetricSum()

    findings: list[Finding] = []
    for cid, row in campaigns.items():
        total = sums[cid]
        base = {"campaign_id": cid, "campaign_name": text(get(row, "campaign.name"))}
        status = get(row, "campaign.primaryStatus")
        reasons = list(get(row, "campaign.primaryStatusReasons") or [])
        m = row.get("metrics") or {}
        budget_lost = _share(m.get("searchBudgetLostImpressionShare"))
        rank_lost = _share(m.get("searchRankLostImpressionShare"))
        impression_share = _share(m.get("searchImpressionShare"))
        budget = money(get(row, "campaignBudget.amountMicros"), currency)
        is_evidence = {
            "search_impression_share": impression_share,
            "search_impression_share_text": share_text(impression_share),
            "lost_to_budget": budget_lost,
            "lost_to_rank": rank_lost,
        }

        if "BUDGET_CONSTRAINED" in reasons or (budget_lost or 0) >= BUDGET_LOST_MEDIUM:
            spends_without_conversions = bool(total.cost_micros) and not total.conversions
            findings.append(
                _finding(
                    "BUDGET_LIMITED",
                    "high" if (budget_lost or 0) >= BUDGET_LOST_HIGH else "medium",
                    "observed",
                    "Limited by budget",
                    **base,
                    evidence={
                        **is_evidence,
                        "google_reason": "BUDGET_CONSTRAINED" in reasons,
                        "daily_budget": budget.model_dump() if budget else None,
                        "budget_shared": get(row, "campaignBudget.explicitlyShared"),
                        "cost": total.cost,
                    },
                    recommendation=(
                        "It spends without conversions: fix targeting or conversion tracking "
                        "before raising the budget."
                        if spends_without_conversions
                        else "Consider raising the budget, or narrowing keywords, locations "
                        "or schedule so the budget lasts all day."
                    ),
                )
            )
        if rank_lost is not None and rank_lost >= RANK_LOST_MEDIUM:
            findings.append(
                _finding(
                    "RANK_LIMITED",
                    "medium",
                    "observed",
                    "Losing most impressions to Ad Rank",
                    **base,
                    evidence=is_evidence,
                    recommendation="Improve ad relevance, landing pages and quality score, or "
                    "review bids/targets; a bigger budget won't fix this.",
                )
            )
        if (
            total.impressions
            and total.cost_micros
            and not total.conversions
            and total.cost >= min_cost
        ):
            findings.append(
                _finding(
                    "SPEND_WITHOUT_CONVERSIONS",
                    "high",
                    "heuristic",
                    "Spending without conversions",
                    **base,
                    evidence={
                        "cost": total.cost,
                        "currency": currency,
                        "clicks": total.clicks,
                        "conversions": total.conversions,
                        "all_conversions": round(total.all_conversions, 4),
                        "threshold": round(min_cost, 2),
                    },
                    recommendation="Check that conversion tracking covers this campaign's "
                    "goal; if it does, review targeting, search terms and landing pages, "
                    "or pause it.",
                )
            )
        if not total.impressions and status not in ("ENDED", "PAUSED", "REMOVED"):
            findings.append(
                _finding(
                    "NO_IMPRESSIONS",
                    "medium",
                    "observed",
                    "Enabled but no impressions in the period",
                    **base,
                    evidence={"primary_status": status, "primary_status_reasons": reasons},
                    recommendation="Check the primary status reasons, ad approvals, bids and "
                    "targeting.",
                )
            )
        unexplained = [r for r in reasons if r not in EXPLAINED_REASONS]
        if status in STATUS_SEVERITY and (status != "LIMITED" or unexplained):
            findings.append(
                _finding(
                    f"STATUS_{status}",
                    STATUS_SEVERITY[status],
                    "observed",
                    f"Google reports this campaign as {status}",
                    **base,
                    evidence={"primary_status": status, "primary_status_reasons": reasons},
                    recommendation=(
                        "The campaign has ended but is still enabled; pause or remove it to "
                        "keep reports clean."
                        if status == "ENDED"
                        else "See the reasons Google gives."
                    ),
                )
            )
    return findings, len(campaigns)


def _by_campaign(rows: Iterable[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        grouped[str(get(row, "campaign.id") or "")].append(row)
    return grouped


def ad_findings(rows: Iterable[dict[str, Any]]) -> list[Finding]:
    findings = []
    for cid, ads in _by_campaign(rows).items():
        statuses = [get(a, "adGroupAd.policySummary.approvalStatus") for a in ads]
        disapproved = statuses.count("DISAPPROVED")
        findings.append(
            _finding(
                "ADS_DISAPPROVED" if disapproved else "ADS_LIMITED_BY_POLICY",
                "high" if disapproved else "medium",
                "observed",
                f"{disapproved} disapproved ad(s)" if disapproved else "Ads limited by policy",
                campaign_id=cid,
                campaign_name=text(get(ads[0], "campaign.name")),
                evidence={
                    "ads": [
                        {
                            "ad_id": str(get(a, "adGroupAd.ad.id") or ""),
                            "ad_group_id": str(get(a, "adGroup.id") or ""),
                            "approval_status": get(a, "adGroupAd.policySummary.approvalStatus"),
                        }
                        for a in ads[:20]
                    ],
                    "count": len(ads),
                },
                recommendation="Open the ads in Google Ads to see the policy topics, then fix "
                "and resubmit, or appeal.",
            )
        )
    return findings


def keyword_findings(rows: Iterable[dict[str, Any]]) -> list[Finding]:
    return [
        _finding(
            "LOW_QUALITY_SCORE",
            "low",
            "observed",
            f"{len(kws)} keyword(s) with quality score {LOW_QUALITY_SCORE} or lower",
            campaign_id=cid,
            campaign_name=text(get(kws[0], "campaign.name")),
            evidence={
                "keywords": [
                    {
                        "criterion_id": str(get(k, "adGroupCriterion.criterionId") or ""),
                        "text": text(get(k, "adGroupCriterion.keyword.text")),
                        "quality_score": as_int(
                            get(k, "adGroupCriterion.qualityInfo.qualityScore")
                        ),
                    }
                    for k in kws[:20]
                ]
            },
            recommendation="Make ads and landing pages match these keywords more closely, or "
            "move them to their own ad group.",
        )
        for cid, kws in _by_campaign(rows).items()
    ]


def account_findings(
    *,
    customer: dict[str, Any],
    actions: list[dict[str, Any]],
    conversions_by_action: list[dict[str, Any]],
    account_clicks: int,
    dates: DateRange,
) -> list[Finding]:
    findings: list[Finding] = []
    if customer.get("autoTaggingEnabled") is False:
        findings.append(
            _finding(
                "AUTO_TAGGING_OFF",
                "medium",
                "observed",
                "Auto-tagging is off",
                evidence={"auto_tagging_enabled": False},
                recommendation="Turn on auto-tagging so GA4 and offline conversions can be "
                "matched to clicks (gclid).",
            )
        )
    counted = [a for a in actions if get(a, "conversionAction.includeInConversionsMetric")]
    if not counted:
        findings.append(
            _finding(
                "NO_PRIMARY_CONVERSION_ACTION",
                "high",
                "observed",
                "No enabled conversion action counts in 'conversions'",
                evidence={"enabled_conversion_actions": len(actions)},
                recommendation="Set up at least one primary conversion action, otherwise "
                "conversion-based bidding and reports have nothing to use.",
            )
        )
    recorded: dict[str, float] = defaultdict(float)
    for row in conversions_by_action:
        action_id = str(get(row, "segments.conversionAction") or "").rsplit("/", 1)[-1]
        recorded[action_id] += float(get(row, "metrics.allConversions") or 0)
    if account_clicks:
        for action in counted:
            aid = str(get(action, "conversionAction.id") or "")
            if recorded.get(aid, 0.0) == 0:
                findings.append(
                    _finding(
                        "CONVERSION_ACTION_SILENT",
                        "medium",
                        "heuristic",
                        "A primary conversion action recorded nothing",
                        evidence={
                            "conversion_action_id": aid,
                            "name": text(get(action, "conversionAction.name")),
                            "all_conversions": 0,
                            "date_range": dates.describe(),
                            "account_clicks": account_clicks,
                        },
                        recommendation="Check that its tag still fires (e.g. with Google Tag "
                        "Manager preview) or set it to secondary if it is no longer used.",
                    )
                )
    return findings


def sort_findings(findings: list[Finding]) -> list[Finding]:
    return sorted(
        findings, key=lambda f: (SEVERITY_ORDER[f.severity], f.campaign_name or "", f.code)
    )


def summarize(findings: list[Finding]) -> dict[str, int]:
    counts = dict.fromkeys(SEVERITY_ORDER, 0)
    for finding in findings:
        counts[finding.severity] += 1
    return counts
