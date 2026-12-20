"""GAQL for the read and analyze tools, and shaping of Google's rows into outputs.

Everything here is pure: queries are built from validated pieces (``services.gaql``) and
rows are plain dicts as the REST API returns them (lowerCamelCase, int64 as strings).
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Iterable, Sequence
from typing import Any, Final, Literal

from taglinc_google_ads_mcp.api.encoding import as_int, money, to_camel
from taglinc_google_ads_mcp.services import gaql
from taglinc_google_ads_mcp.services.dates import DateRange
from taglinc_google_ads_mcp.services.gaql import Gaql
from taglinc_google_ads_mcp.services.metrics import METRIC_FIELDS, MetricSum

Level = Literal["account", "campaign", "ad_group"]
MAX_TEXT: Final = 300  # untrusted text (names, ad copy, search terms) is truncated
NGRAM_STOPWORDS: Final = frozenset({"a", "an", "and", "for", "in", "of", "on", "the", "to"})


def get(row: dict[str, Any], path: str) -> Any:
    """``get(row, "campaign.networkSettings.targetSearchNetwork")``."""
    value: Any = row
    for part in path.split("."):
        if not isinstance(value, dict):
            return None
        value = value.get(part)
    return value


def text(value: Any) -> str | None:
    if value is None:
        return None
    clean = " ".join(str(value).split())
    return clean[: MAX_TEXT - 1] + "…" if len(clean) > MAX_TEXT else clean


def status_filter(field: str, include_removed: bool) -> list[str]:
    return [] if include_removed else [gaql.enum_in(field, ["REMOVED"], negate=True)]


# ---- read: queries ----------------------------------------------------------------------
def customer_query() -> str:
    return Gaql(
        select=[
            "customer.id",
            "customer.descriptive_name",
            "customer.currency_code",
            "customer.time_zone",
            "customer.manager",
            "customer.test_account",
            "customer.status",
            "customer.auto_tagging_enabled",
            "customer.optimization_score",
        ],
        resource="customer",
        limit=1,
    ).build()


def hierarchy_query(max_level: int) -> str:
    return Gaql(
        select=[
            "customer_client.id",
            "customer_client.descriptive_name",
            "customer_client.level",
            "customer_client.manager",
            "customer_client.status",
            "customer_client.currency_code",
            "customer_client.time_zone",
            "customer_client.test_account",
        ],
        resource="customer_client",
        where=[gaql.compare("customer_client.level", "<=", max_level)],
        order_by=[("customer_client.level", False)],
        limit=1000,
    ).build()


CAMPAIGN_FIELDS: Final = (
    "campaign.id",
    "campaign.name",
    "campaign.status",
    "campaign.serving_status",
    "campaign.primary_status",
    "campaign.advertising_channel_type",
    "campaign.bidding_strategy_type",
    # v26 replaced campaign.start_date / end_date with *_date_time (found in a live test).
    "campaign.start_date_time",
    "campaign.end_date_time",
    "campaign_budget.id",
    "campaign_budget.amount_micros",
    "campaign_budget.explicitly_shared",
)


def campaigns_query(
    *, include_removed: bool, channel: str | None, campaign_id: int | None, limit: int
) -> str:
    where = status_filter("campaign.status", include_removed)
    if channel:
        where.append(gaql.enum_eq("campaign.advertising_channel_type", channel))
    if campaign_id is not None:
        where.append(gaql.id_in("campaign.id", [campaign_id]))
    fields = list(CAMPAIGN_FIELDS)
    if campaign_id is not None:
        fields += [
            "campaign.primary_status_reasons",
            "campaign.network_settings.target_google_search",
            "campaign.network_settings.target_search_network",
            "campaign.network_settings.target_content_network",
            "campaign.network_settings.target_partner_search_network",
            "campaign.final_url_suffix",
            "campaign_budget.delivery_method",
        ]
    return Gaql(
        select=fields, resource="campaign", where=where, order_by=[("campaign.name", False)],
        limit=limit,
    ).build()  # fmt: skip


def budgets_query(*, include_removed: bool, limit: int) -> str:
    return Gaql(
        select=[
            "campaign_budget.id",
            "campaign_budget.name",
            "campaign_budget.amount_micros",
            "campaign_budget.delivery_method",
            "campaign_budget.explicitly_shared",
            "campaign_budget.reference_count",
            "campaign_budget.status",
            "campaign_budget.period",
        ],
        resource="campaign_budget",
        where=status_filter("campaign_budget.status", include_removed),
        order_by=[("campaign_budget.amount_micros", True)],
        limit=limit,
    ).build()


def ad_groups_query(*, include_removed: bool, campaign_id: int | None, limit: int) -> str:
    where = status_filter("ad_group.status", include_removed)
    if campaign_id is not None:
        where.append(gaql.id_in("campaign.id", [campaign_id]))
    return Gaql(
        select=[
            "ad_group.id",
            "ad_group.name",
            "ad_group.status",
            "ad_group.type",
            "ad_group.cpc_bid_micros",
            "campaign.id",
            "campaign.name",
        ],
        resource="ad_group",
        where=where,
        order_by=[("campaign.name", False), ("ad_group.name", False)],
        limit=limit,
    ).build()


def ads_query(
    *, include_removed: bool, campaign_id: int | None, ad_group_id: int | None, limit: int
) -> str:
    where = status_filter("ad_group_ad.status", include_removed)
    if campaign_id is not None:
        where.append(gaql.id_in("campaign.id", [campaign_id]))
    if ad_group_id is not None:
        where.append(gaql.id_in("ad_group.id", [ad_group_id]))
    return Gaql(
        select=[
            "ad_group_ad.ad.id",
            "ad_group_ad.ad.type",
            "ad_group_ad.ad.final_urls",
            "ad_group_ad.ad.responsive_search_ad.headlines",
            "ad_group_ad.ad.responsive_search_ad.descriptions",
            "ad_group_ad.status",
            "ad_group_ad.policy_summary.approval_status",
            "ad_group_ad.policy_summary.review_status",
            "ad_group.id",
            "ad_group.name",
            "campaign.id",
            "campaign.name",
        ],
        resource="ad_group_ad",
        where=where,
        limit=limit,
    ).build()


def keywords_query(
    *,
    include_removed: bool,
    campaign_id: int | None,
    ad_group_id: int | None,
    negative: bool | None,
    limit: int,
) -> str:
    where = [gaql.enum_eq("ad_group_criterion.type", "KEYWORD")]
    where += status_filter("ad_group_criterion.status", include_removed)
    if campaign_id is not None:
        where.append(gaql.id_in("campaign.id", [campaign_id]))
    if ad_group_id is not None:
        where.append(gaql.id_in("ad_group.id", [ad_group_id]))
    if negative is not None:
        where.append(gaql.eq("ad_group_criterion.negative", negative))
    return Gaql(
        select=[
            "ad_group_criterion.criterion_id",
            "ad_group_criterion.keyword.text",
            "ad_group_criterion.keyword.match_type",
            "ad_group_criterion.status",
            "ad_group_criterion.negative",
            "ad_group_criterion.cpc_bid_micros",
            "ad_group_criterion.quality_info.quality_score",
            "ad_group.id",
            "ad_group.name",
            "campaign.id",
            "campaign.name",
        ],
        resource="ad_group_criterion",
        where=where,
        limit=limit,
    ).build()


def campaign_negatives_query(*, campaign_id: int | None, limit: int) -> str:
    where = [
        gaql.enum_eq("campaign_criterion.type", "KEYWORD"),
        gaql.eq("campaign_criterion.negative", True),
    ]
    if campaign_id is not None:
        where.append(gaql.id_in("campaign.id", [campaign_id]))
    return Gaql(
        select=[
            "campaign_criterion.criterion_id",
            "campaign_criterion.keyword.text",
            "campaign_criterion.keyword.match_type",
            "campaign.id",
            "campaign.name",
        ],
        resource="campaign_criterion",
        where=where,
        limit=limit,
    ).build()


def shape_campaign_negative(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "criterion_id": str(get(row, "campaignCriterion.criterionId") or ""),
        "text": text(get(row, "campaignCriterion.keyword.text")),
        "match_type": get(row, "campaignCriterion.keyword.matchType"),
        "level": "campaign",
        "campaign_id": str(get(row, "campaign.id") or ""),
        "campaign_name": text(get(row, "campaign.name")),
    }


def conversion_actions_query(*, include_removed: bool, limit: int) -> str:
    return Gaql(
        select=[
            "conversion_action.id",
            "conversion_action.name",
            "conversion_action.status",
            "conversion_action.type",
            "conversion_action.category",
            "conversion_action.primary_for_goal",
            "conversion_action.counting_type",
            "conversion_action.include_in_conversions_metric",
        ],
        resource="conversion_action",
        where=status_filter("conversion_action.status", include_removed),
        order_by=[("conversion_action.name", False)],
        limit=limit,
    ).build()


def recommendations_query(*, customer_id: str, campaign_id: int | None, limit: int) -> str:
    """A recommendation names its campaign by resource name (recommendation.campaign)."""
    where = []
    if campaign_id is not None:
        resource = f"customers/{int(customer_id)}/campaigns/{int(campaign_id)}"
        where.append(gaql.eq("recommendation.campaign", resource))
    return Gaql(
        select=["recommendation.resource_name", "recommendation.type", "recommendation.campaign"],
        resource="recommendation",
        where=where,
        limit=limit,
    ).build()


def fields_query(prefix: str, limit: int) -> str:
    """GoogleAdsFieldService query (no FROM) for fields starting with ``prefix``."""
    if not re.fullmatch(r"[a-z][a-z0-9_]*(\.[a-z0-9_]*)*", prefix):
        raise gaql.GaqlError(f"Not a valid field prefix: {prefix!r}")
    return (
        "SELECT name, category, selectable, filterable, sortable, data_type, is_repeated "
        f"WHERE name LIKE {gaql.quote(prefix + '%')} ORDER BY name LIMIT {int(limit)}"
    )


# ---- read: shaping ----------------------------------------------------------------------
def money_of(row: dict[str, Any], path: str, currency: str | None) -> dict[str, Any] | None:
    value = money(get(row, path), currency)
    return None if value is None else value.model_dump()


def shape_customer(row: dict[str, Any]) -> dict[str, Any]:
    c = row.get("customer") or {}
    return {
        "customer_id": str(c.get("id") or ""),
        "name": text(c.get("descriptiveName")),
        "currency_code": c.get("currencyCode"),
        "time_zone": c.get("timeZone"),
        "manager": c.get("manager"),
        "test_account": c.get("testAccount"),
        "status": c.get("status"),
        "auto_tagging_enabled": c.get("autoTaggingEnabled"),
        "optimization_score": c.get("optimizationScore"),
    }


def shape_client(row: dict[str, Any]) -> dict[str, Any]:
    c = row.get("customerClient") or {}
    return {
        "customer_id": str(c.get("id") or ""),
        "name": text(c.get("descriptiveName")),
        "level": as_int(c.get("level")),
        "manager": c.get("manager"),
        "status": c.get("status"),
        "currency_code": c.get("currencyCode"),
        "time_zone": c.get("timeZone"),
        "test_account": c.get("testAccount"),
    }


def shape_campaign(row: dict[str, Any], currency: str | None) -> dict[str, Any]:
    c = row.get("campaign") or {}
    item: dict[str, Any] = {
        "campaign_id": str(c.get("id") or ""),
        "name": text(c.get("name")),
        "status": c.get("status"),
        "serving_status": c.get("servingStatus"),
        "primary_status": c.get("primaryStatus"),
        "channel": c.get("advertisingChannelType"),
        "bidding_strategy_type": c.get("biddingStrategyType"),
        "start": c.get("startDateTime"),
        "end": c.get("endDateTime"),
        "budget_id": str(get(row, "campaignBudget.id") or "") or None,
        "daily_budget": money_of(row, "campaignBudget.amountMicros", currency),
        "budget_shared": get(row, "campaignBudget.explicitlyShared"),
    }
    if "networkSettings" in c or "primaryStatusReasons" in c:
        item["primary_status_reasons"] = c.get("primaryStatusReasons") or []
        item["network_settings"] = c.get("networkSettings") or {}
        item["final_url_suffix"] = text(c.get("finalUrlSuffix"))
        item["budget_delivery_method"] = get(row, "campaignBudget.deliveryMethod")
    return item


def shape_budget(row: dict[str, Any], currency: str | None) -> dict[str, Any]:
    b = row.get("campaignBudget") or {}
    return {
        "budget_id": str(b.get("id") or ""),
        "name": text(b.get("name")),
        "amount": money_of(row, "campaignBudget.amountMicros", currency),
        "period": b.get("period"),
        "delivery_method": b.get("deliveryMethod"),
        "shared": b.get("explicitlyShared"),
        "campaigns_using_it": as_int(b.get("referenceCount")),
        "status": b.get("status"),
    }


def shape_ad_group(row: dict[str, Any], currency: str | None) -> dict[str, Any]:
    g = row.get("adGroup") or {}
    return {
        "ad_group_id": str(g.get("id") or ""),
        "name": text(g.get("name")),
        "status": g.get("status"),
        "type": g.get("type"),
        "cpc_bid": money_of(row, "adGroup.cpcBidMicros", currency),
        "campaign_id": str(get(row, "campaign.id") or ""),
        "campaign_name": text(get(row, "campaign.name")),
    }


def _asset_texts(assets: Any) -> list[str]:
    if not isinstance(assets, list):
        return []
    return [t for t in (text(a.get("text")) for a in assets if isinstance(a, dict)) if t]


def shape_ad(row: dict[str, Any]) -> dict[str, Any]:
    ad = get(row, "adGroupAd.ad") or {}
    rsa = ad.get("responsiveSearchAd") or {}
    return {
        "ad_id": str(ad.get("id") or ""),
        "type": ad.get("type"),
        "status": get(row, "adGroupAd.status"),
        "approval_status": get(row, "adGroupAd.policySummary.approvalStatus"),
        "review_status": get(row, "adGroupAd.policySummary.reviewStatus"),
        "final_urls": [text(u) for u in ad.get("finalUrls") or []][:5],
        "headlines": _asset_texts(rsa.get("headlines"))[:15],
        "descriptions": _asset_texts(rsa.get("descriptions"))[:4],
        "ad_group_id": str(get(row, "adGroup.id") or ""),
        "ad_group_name": text(get(row, "adGroup.name")),
        "campaign_id": str(get(row, "campaign.id") or ""),
        "campaign_name": text(get(row, "campaign.name")),
    }


def shape_keyword(row: dict[str, Any], currency: str | None) -> dict[str, Any]:
    k = row.get("adGroupCriterion") or {}
    return {
        "criterion_id": str(k.get("criterionId") or ""),
        "text": text(get(row, "adGroupCriterion.keyword.text")),
        "match_type": get(row, "adGroupCriterion.keyword.matchType"),
        "status": k.get("status"),
        "negative": bool(k.get("negative")),
        "cpc_bid": money_of(row, "adGroupCriterion.cpcBidMicros", currency),
        "quality_score": as_int(get(row, "adGroupCriterion.qualityInfo.qualityScore")),
        "ad_group_id": str(get(row, "adGroup.id") or ""),
        "ad_group_name": text(get(row, "adGroup.name")),
        "campaign_id": str(get(row, "campaign.id") or ""),
        "campaign_name": text(get(row, "campaign.name")),
    }


def shape_conversion_action(row: dict[str, Any]) -> dict[str, Any]:
    a = row.get("conversionAction") or {}
    return {
        "conversion_action_id": str(a.get("id") or ""),
        "name": text(a.get("name")),
        "status": a.get("status"),
        "type": a.get("type"),
        "category": a.get("category"),
        "primary_for_goal": a.get("primaryForGoal"),
        "counting_type": a.get("countingType"),
        "included_in_conversions": a.get("includeInConversionsMetric"),
    }


def shape_recommendation(row: dict[str, Any]) -> dict[str, Any]:
    r = row.get("recommendation") or {}
    campaign = str(r.get("campaign") or "")
    return {
        "type": r.get("type"),
        "campaign_id": campaign.rsplit("/", 1)[-1] if campaign else None,
        "resource_name": r.get("resourceName"),
    }


def shape_field(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "name": row.get("name"),
        "category": row.get("category"),
        "data_type": row.get("dataType"),
        "selectable": bool(row.get("selectable")),
        "filterable": bool(row.get("filterable")),
        "sortable": bool(row.get("sortable")),
        "repeated": bool(row.get("isRepeated")),
    }


# ---- analyze: performance ----------------------------------------------------------------
LEVELS: Final[dict[str, tuple[str, tuple[str, ...]]]] = {
    "account": ("customer", ("customer.id",)),
    "campaign": ("campaign", ("campaign.id", "campaign.name", "campaign.status")),
    "ad_group": (
        "ad_group",
        ("ad_group.id", "ad_group.name", "ad_group.status", "campaign.id", "campaign.name"),
    ),
}


def performance_query(
    level: Level,
    dates: DateRange,
    *,
    campaign_id: int | None = None,
    extra_segments: Sequence[str] = (),
) -> str:
    resource, keys = LEVELS[level]
    where = [dates.condition()]
    if campaign_id is not None and level != "account":
        where.append(gaql.id_in("campaign.id", [campaign_id]))
    return Gaql(
        select=[*keys, *extra_segments, *METRIC_FIELDS], resource=resource, where=where
    ).build()


def group_key(row: dict[str, Any], paths: Iterable[str]) -> tuple[Any, ...]:
    return tuple(get(row, gaql_to_json(p)) for p in paths)


def gaql_to_json(path: str) -> str:
    """``ad_group.cpc_bid_micros`` → ``adGroup.cpcBidMicros`` (JSON keys of a row)."""
    return to_camel(path)


def aggregate(
    rows: Iterable[dict[str, Any]], key_paths: Sequence[str]
) -> dict[tuple[Any, ...], MetricSum]:
    """Sum metrics per key (rows may be split by date or other segments)."""
    groups: dict[tuple[Any, ...], MetricSum] = defaultdict(MetricSum)
    for row in rows:
        groups[group_key(row, key_paths)].add_row(row.get("metrics"))
    return dict(groups)


def key_dict(key_paths: Sequence[str], key: tuple[Any, ...]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for path, value in zip(key_paths, key, strict=True):
        out[path.replace(".", "_")] = text(value) if isinstance(value, str) else value
    return out


# ---- analyze: search terms -----------------------------------------------------------------
def search_terms_query(dates: DateRange, *, campaign_id: int | None) -> str:
    where = [dates.condition()]
    if campaign_id is not None:
        where.append(gaql.id_in("campaign.id", [campaign_id]))
    return Gaql(
        select=[
            "search_term_view.search_term",
            "search_term_view.status",
            "campaign.id",
            "campaign.name",
            "ad_group.id",
            "ad_group.name",
            *METRIC_FIELDS,
        ],
        resource="search_term_view",
        where=where,
    ).build()


def ngrams(term: str, n: int) -> list[str]:
    words = [w for w in re.findall(r"[\w'-]+", term.lower()) if w]
    grams = [" ".join(words[i : i + n]) for i in range(len(words) - n + 1)]
    if n == 1:
        grams = [g for g in grams if g not in NGRAM_STOPWORDS]
    return grams
