"""A small GAQL engine over the synthetic demo accounts.

It runs the subset of GAQL this server sends: SELECT of resource / segment / metric fields,
WHERE with AND (=, !=, <, <=, >, >=, IN, NOT IN, LIKE, NOT LIKE, REGEXP_MATCH, IS [NOT]
NULL, DURING, BETWEEN), ORDER BY and LIMIT. Rows with metrics are produced per day,
device and network, filtered, then grouped by the selected non-metric fields and summed,
like Google does. Output follows the real REST shape: lowerCamelCase, int64 as strings.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date
from functools import cached_property
from typing import Any, Final

from taglinc_google_ads_mcp.api.encoding import to_camel
from taglinc_google_ads_mcp.demo.data import (
    DEVICES,
    DISPLAY_NETWORKS,
    SEARCH_NETWORKS,
    Account,
    Campaign,
    daily_metrics,
    window,
)
from taglinc_google_ads_mcp.services.dates import resolve_literal
from taglinc_google_ads_mcp.services.gaql import GaqlError, Token, tokenize, validate_readonly
from taglinc_google_ads_mcp.services.reports import get

INT64_METRICS: Final = frozenset({"impressions", "clicks", "costMicros"})
# Not additive: Google computes them for the whole range; the demo keeps one value per
# campaign and averages if a query groups several campaigns. Left out when unavailable.
SHARE_METRICS: Final = {
    "searchImpressionShare": "impression_share",
    "searchBudgetLostImpressionShare": "lost_to_budget",
    "searchRankLostImpressionShare": "lost_to_rank",
}
METRIC_RESOURCES: Final = frozenset(
    {"customer", "campaign", "ad_group", "ad_group_ad", "search_term_view"}
)


class DemoQueryError(ValueError):
    """The demo can't answer this query (the real API might)."""


@dataclass(frozen=True)
class Condition:
    field: str  # JSON path, e.g. campaign.advertisingChannelType
    op: str
    values: tuple[Any, ...]


# ---- query parsing (the query was validated first) -------------------------------------
def _literal(token: Token) -> Any:
    if token.kind == "string":
        inner = token.text[1:-1]
        return re.sub(r"\\(.)", lambda m: {"n": "\n", "r": "\r", "t": "\t"}.get(m[1], m[1]), inner)
    if token.kind == "number":
        return float(token.text) if "." in token.text else int(token.text)
    if token.kind == "keyword" and token.text in ("TRUE", "FALSE"):
        return token.text == "TRUE"
    return token.text  # enum value


def _parse_where(tokens: list[Token], i: int) -> tuple[list[Condition], int]:
    conditions: list[Condition] = []
    while True:
        field = to_camel(tokens[i].text)
        i += 1
        t = tokens[i]
        if t.kind == "op":
            conditions.append(Condition(field, t.text, (_literal(tokens[i + 1]),)))
            i += 2
        elif t.text == "IS":
            negate = tokens[i + 1].text == "NOT"
            conditions.append(Condition(field, "IS NOT NULL" if negate else "IS NULL", ()))
            i += 3 if negate else 2
        elif t.text in ("IN", "NOT", "LIKE", "REGEXP_MATCH", "CONTAINS"):
            op = t.text
            i += 1
            if op in ("NOT", "CONTAINS"):
                op = f"{op} {tokens[i].text}"
                i += 1
            if op.endswith("IN") or op.startswith("CONTAINS"):
                values: list[Any] = []
                i += 1  # (
                while tokens[i].text != ")":
                    if tokens[i].text != ",":
                        values.append(_literal(tokens[i]))
                    i += 1
                i += 1
                conditions.append(Condition(field, op, tuple(values)))
            else:
                conditions.append(Condition(field, op, (_literal(tokens[i]),)))
                i += 1
        elif t.text == "DURING":
            conditions.append(Condition(field, "DURING", (tokens[i + 1].text,)))
            i += 2
        elif t.text == "BETWEEN":
            low, high = _literal(tokens[i + 1]), _literal(tokens[i + 3])
            conditions.append(Condition(field, "BETWEEN", (low, high)))
            i += 4
        if i < len(tokens) and tokens[i].text == "AND":
            i += 1
            continue
        return conditions, i


@dataclass
class ParsedQuery:
    resource: str
    fields: tuple[str, ...]
    where: list[Condition]
    order_by: list[tuple[str, bool]]
    limit: int | None


def parse(query: str) -> ParsedQuery:
    checked = validate_readonly(query)
    tokens = tokenize(checked.query)
    i = next(n for n, t in enumerate(tokens) if t.text == "FROM") + 2
    where: list[Condition] = []
    order: list[tuple[str, bool]] = []
    if i < len(tokens) and tokens[i].text == "WHERE":
        where, i = _parse_where(tokens, i + 1)
    if i < len(tokens) and tokens[i].text == "ORDER":
        i += 2
        while True:
            name = to_camel(tokens[i].text)
            i += 1
            desc = False
            if i < len(tokens) and tokens[i].text in ("ASC", "DESC"):
                desc = tokens[i].text == "DESC"
                i += 1
            order.append((name, desc))
            if i < len(tokens) and tokens[i].text == ",":
                i += 1
                continue
            break
    return ParsedQuery(checked.resource, checked.fields, where, order, checked.limit)


# ---- data -------------------------------------------------------------------------------
class DemoAccountData:
    """Records and metric facts for one synthetic account."""

    def __init__(self, account: Account, accounts: dict[str, Account], today: date) -> None:
        self.account = account
        self.accounts = accounts
        self.today = today
        self.dates = [d.isoformat() for d in window(today)]

    # entity records ---------------------------------------------------------------------
    @cached_property
    def customer(self) -> dict[str, Any]:
        a = self.account
        return {
            "resourceName": f"customers/{a.customer_id}",
            "id": a.customer_id,
            "descriptiveName": a.name,
            "currencyCode": a.currency,
            "timeZone": a.time_zone,
            "manager": a.manager,
            "testAccount": True,
            "status": "ENABLED",
            "autoTaggingEnabled": a.auto_tagging,
            "optimizationScore": 0.72,
        }

    def _campaign(self, c: Campaign) -> dict[str, Any]:
        cid = self.account.customer_id
        return {
            "resourceName": f"customers/{cid}/campaigns/{c.id}",
            "id": c.id,
            "name": c.name,
            "status": c.status,
            "servingStatus": "SERVING",
            "primaryStatus": c.primary_status,
            "primaryStatusReasons": c.primary_status_reasons,
            "advertisingChannelType": c.channel,
            "biddingStrategyType": c.bidding,
            "startDateTime": f"{self.dates[0]} 00:00:00",
            "networkSettings": {
                "targetGoogleSearch": c.channel == "SEARCH",
                "targetSearchNetwork": c.channel == "SEARCH",
                "targetContentNetwork": c.channel == "DISPLAY",
                "targetPartnerSearchNetwork": False,
                **(c.networks or {}),
            },
        }

    def _budget(self, budget_id: str) -> dict[str, Any]:
        b = next(b for b in self.account.budgets if b["id"] == budget_id)
        return {"resourceName": f"customers/{self.account.customer_id}/campaignBudgets/{b['id']}",
                **b}  # fmt: skip

    def _ad_group(self, g: dict[str, Any]) -> dict[str, Any]:
        cid = self.account.customer_id
        return {
            "resourceName": f"customers/{cid}/adGroups/{g['id']}",
            "id": g["id"],
            "name": g["name"],
            "status": g["status"],
            "type": g["type"],
            "cpcBidMicros": g["cpcBidMicros"],
        }

    def campaign_of(self, campaign_id: str) -> Campaign:
        return next(c for c in self.account.campaigns if c.id == campaign_id)

    def group_of(self, ad_group_id: str) -> dict[str, Any]:
        return next(g for g in self.account.ad_groups if g["id"] == ad_group_id)

    def records(self, resource: str) -> list[dict[str, Any]]:  # noqa: PLR0911
        a = self.account
        if resource == "customer":
            return [{"customer": self.customer}]
        if resource == "customer_client":
            return self._clients()
        if resource == "campaign_budget":
            return [{"campaignBudget": self._budget(b["id"])} for b in a.budgets]
        if resource == "campaign":
            return [
                {"campaign": self._campaign(c), "campaignBudget": self._budget(c.budget_id)}
                for c in a.campaigns
            ]
        if resource == "ad_group":
            return [
                self._with_parents({"adGroup": self._ad_group(g)}, g["id"]) for g in a.ad_groups
            ]
        if resource == "ad_group_ad":
            return [self._ad_record(ad) for ad in a.ads]
        if resource == "ad_group_criterion":
            return [self._keyword_record(k) for k in a.keywords]
        if resource == "search_term_view":
            return [self._term_record(t) for t in a.search_terms]
        if resource == "campaign_criterion":
            return [self._campaign_negative(n) for n in a.campaign_negatives]
        if resource == "conversion_action":
            return [{"conversionAction": self._conversion_action(c)} for c in a.conversion_actions]
        if resource == "recommendation":
            return [
                {
                    "recommendation": {
                        "resourceName": f"customers/{a.customer_id}/recommendations/{n}",
                        "type": r["type"],
                        "campaign": f"customers/{a.customer_id}/campaigns/{r['campaign']}",
                    }
                }
                for n, r in enumerate(a.recommendations, start=1)
            ]
        raise DemoQueryError(f"The demo has no data for {resource}.")

    def _clients(self) -> list[dict[str, Any]]:
        if not self.account.manager:
            raise DemoQueryError("customer_client is only available on a Manager account.")
        out = []
        for level, acc in enumerate(self.accounts.values()):
            out.append(
                {
                    "customerClient": {
                        "resourceName": f"customers/{self.account.customer_id}/customerClients/"
                        f"{acc.customer_id}",
                        "id": acc.customer_id,
                        "descriptiveName": acc.name,
                        "level": "0" if acc is self.account else "1",
                        "manager": acc.manager,
                        "status": "ENABLED",
                        "currencyCode": acc.currency,
                        "timeZone": acc.time_zone,
                        "testAccount": True,
                    }
                }
            )
            del level
        return out

    def _with_parents(self, record: dict[str, Any], ad_group_id: str) -> dict[str, Any]:
        g = self.group_of(ad_group_id)
        c = self.campaign_of(g["campaign"])
        record.setdefault("adGroup", self._ad_group(g))
        record["campaign"] = self._campaign(c)
        return record

    def _ad_record(self, ad: dict[str, Any]) -> dict[str, Any]:
        cid = self.account.customer_id
        assets = [
            {"text": h, "policySummaryInfo": {"approvalStatus": "APPROVED"}}
            for h in ad["headlines"]
        ]
        body: dict[str, Any] = {
            "resourceName": f"customers/{cid}/ads/{ad['id']}",
            "id": ad["id"],
            "type": ad["type"],
            "finalUrls": ["https://shoes.example/"],
        }
        if ad["type"] == "RESPONSIVE_SEARCH_AD":
            body["responsiveSearchAd"] = {
                "headlines": assets,
                "descriptions": [{"text": "Synthetic demo ad text."}],
            }
        record = {
            "adGroupAd": {
                "resourceName": f"customers/{cid}/adGroupAds/{ad['adGroup']}~{ad['id']}",
                "status": ad["status"],
                "ad": body,
                "policySummary": {
                    "approvalStatus": ad["approval"],
                    "reviewStatus": "REVIEWED",
                },
            }
        }
        return self._with_parents(record, ad["adGroup"])

    def _keyword_record(self, k: dict[str, Any]) -> dict[str, Any]:
        cid = self.account.customer_id
        crit: dict[str, Any] = {
            "resourceName": f"customers/{cid}/adGroupCriteria/{k['adGroup']}~{k['id']}",
            "criterionId": k["id"],
            "type": "KEYWORD",
            "status": k.get("status", "ENABLED"),
            "negative": k["negative"],
            "keyword": {"text": k["text"], "matchType": k["match"]},
        }
        if k["cpc"] is not None:
            crit["cpcBidMicros"] = str(int(k["cpc"] * 1_000_000))
        if k["qs"] is not None:
            crit["qualityInfo"] = {"qualityScore": k["qs"]}
        return self._with_parents({"adGroupCriterion": crit}, k["adGroup"])

    def _campaign_negative(self, n: dict[str, Any]) -> dict[str, Any]:
        cid = self.account.customer_id
        return {
            "campaignCriterion": {
                "resourceName": f"customers/{cid}/campaignCriteria/{n['campaign']}~{n['id']}",
                "criterionId": n["id"],
                "type": "KEYWORD",
                "negative": True,
                "keyword": {"text": n["text"], "matchType": n["match"]},
            },
            "campaign": self._campaign(self.campaign_of(n["campaign"])),
        }

    def _term_record(self, t: dict[str, Any]) -> dict[str, Any]:
        cid = self.account.customer_id
        view = {
            "resourceName": f"customers/{cid}/searchTermViews/{t['adGroup']}~{t['text']}",
            "searchTerm": t["text"],
            "status": t["status"],
        }
        return self._with_parents({"searchTermView": view}, t["adGroup"])

    def _conversion_action(self, c: dict[str, Any]) -> dict[str, Any]:
        return {
            "resourceName": f"customers/{self.account.customer_id}/conversionActions/{c['id']}",
            "id": c["id"],
            "name": c["name"],
            "status": "ENABLED",
            "type": "WEBPAGE",
            "category": c["category"],
            "primaryForGoal": c["primary"],
            "countingType": "ONE_PER_CLICK",
            "includeInConversionsMetric": c["primary"],
        }

    # metric facts -------------------------------------------------------------------------
    def _bases(self, resource: str) -> Iterable[tuple[dict[str, Any], Campaign, float, float]]:
        """(record, campaign, share of the campaign's metrics, conversion factor)."""
        a = self.account
        if resource == "customer":
            for c in a.campaigns:
                yield {"customer": self.customer}, c, 1.0, 1.0
        elif resource == "campaign":
            for record in self.records("campaign"):
                yield record, self.campaign_of(record["campaign"]["id"]), 1.0, 1.0
        elif resource == "ad_group":
            for g in a.ad_groups:
                record = self._with_parents({"adGroup": self._ad_group(g)}, g["id"])
                yield record, self.campaign_of(g["campaign"]), g["weight"], 1.0
        elif resource == "ad_group_ad":
            for ad in a.ads:
                g = self.group_of(ad["adGroup"])
                share = g["weight"] * ad["weight"]
                yield self._ad_record(ad), self.campaign_of(g["campaign"]), share, 1.0
        elif resource == "search_term_view":
            for t in a.search_terms:
                g = self.group_of(t["adGroup"])
                share = g["weight"] * t["share"]
                yield self._term_record(t), self.campaign_of(g["campaign"]), share, t["conv"]

    def facts(self, resource: str, by_conversion_action: bool) -> list[dict[str, Any]]:
        if resource not in METRIC_RESOURCES:
            raise DemoQueryError(f"The demo has no metrics for {resource}.")
        actions = self.account.conversion_actions
        secondary = sum(a["secondary"] for a in actions)
        out: list[dict[str, Any]] = []
        for record, campaign, share, conv_factor in self._bases(resource):
            networks = DISPLAY_NETWORKS if campaign.channel == "DISPLAY" else SEARCH_NETWORKS
            for day, iso in enumerate(self.dates):
                m = daily_metrics(campaign, day, int(campaign.id))
                if not m["impressions"]:
                    continue
                for device, d_share in DEVICES:
                    for network, n_share in networks:
                        s = share * d_share * n_share
                        conv = m["conversions"] * s * conv_factor
                        base = {
                            **record,
                            "segments": {"date": iso, "device": device, "adNetworkType": network},
                        }
                        if by_conversion_action:
                            out.extend(self._by_action(base, conv, campaign, actions))
                            continue
                        shares = {
                            name: getattr(campaign, attr)
                            for name, attr in SHARE_METRICS.items()
                            if getattr(campaign, attr) is not None
                        }
                        base["metrics"] = {
                            **shares,
                            "impressions": m["impressions"] * s,
                            "clicks": m["clicks"] * s,
                            "costMicros": m["cost"] * s * 1_000_000,
                            "conversions": conv,
                            "conversionsValue": conv * campaign.value_per_conv,
                            "allConversions": conv * (1 + secondary),
                        }
                        out.append(base)
        return out

    def _by_action(
        self, base: dict[str, Any], conv: float, campaign: Campaign, actions: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        rows = []
        cid = self.account.customer_id
        for action in actions:
            primary = conv * action["share"]
            all_conv = primary + conv * action["secondary"]
            row = dict(base)
            row["segments"] = {
                **base["segments"],
                "conversionAction": f"customers/{cid}/conversionActions/{action['id']}",
                "conversionActionName": action["name"],
                "conversionActionCategory": action["category"],
            }
            row["metrics"] = {
                "conversions": primary,
                "conversionsValue": primary * campaign.value_per_conv,
                "allConversions": all_conv,
                "allConversionsValue": all_conv * campaign.value_per_conv,
            }
            rows.append(row)
        return rows


# ---- evaluation ---------------------------------------------------------------------------
def _compare(value: Any, op: str, literal: Any) -> bool:  # noqa: PLR0911
    if value is None:
        return False
    if isinstance(literal, bool):
        value = bool(value)
    elif isinstance(literal, int | float):
        try:
            value = float(value)
        except (TypeError, ValueError):
            return False
    if op == "=":
        return bool(value == literal)
    if op == "!=":
        return bool(value != literal)
    if op == ">":
        return bool(value > literal)
    if op == ">=":
        return bool(value >= literal)
    if op == "<":
        return bool(value < literal)
    return bool(value <= literal)


def _like(value: Any, pattern: str) -> bool:
    regex = "^" + ".*".join(re.escape(part) for part in pattern.split("%")) + "$"
    return value is not None and re.match(regex, str(value), re.IGNORECASE) is not None


def matches(row: dict[str, Any], cond: Condition, today: date) -> bool:  # noqa: PLR0911
    value = get(row, cond.field)
    op = cond.op
    if op == "IS NULL":
        return value is None
    if op == "IS NOT NULL":
        return value is not None
    if op == "DURING":
        start, end = resolve_literal(str(cond.values[0]), today)
        return value is not None and start.isoformat() <= str(value) <= end.isoformat()
    if op == "BETWEEN":
        low, high = cond.values
        return _compare(value, ">=", low) and _compare(value, "<=", high)
    if op in ("IN", "NOT IN"):
        hit = any(_compare(value, "=", v) for v in cond.values)
        return hit if op == "IN" else (value is not None and not hit)
    if op in ("LIKE", "NOT LIKE"):
        hit = _like(value, str(cond.values[0]))
        return hit if op == "LIKE" else not hit
    if op in ("REGEXP_MATCH", "NOT REGEXP_MATCH"):
        hit = value is not None and re.search(str(cond.values[0]), str(value)) is not None
        return hit if op == "REGEXP_MATCH" else not hit
    if op.startswith("CONTAINS"):
        raise DemoQueryError("The demo doesn't support CONTAINS.")
    return _compare(value, op, cond.values[0])


def _set(out: dict[str, Any], path: str, value: Any) -> None:
    parts = path.split(".")
    node = out
    for part in parts[:-1]:
        node = node.setdefault(part, {})
    node[parts[-1]] = value


def _metric_out(name: str, value: float) -> Any:
    if name in INT64_METRICS:
        return str(round(value))
    rounded = round(value, 2)
    return int(rounded) if rounded == int(rounded) else rounded


def _new_group(
    row: dict[str, Any], key_paths: list[str], metric_paths: list[str]
) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for p in key_paths:
        value = get(row, p)
        if value is not None:
            _set(out, p, value)
    for top in {p.split(".")[0] for p in key_paths} - {"segments"}:
        resource_name = get(row, f"{top}.resourceName")
        if resource_name:
            _set(out, f"{top}.resourceName", resource_name)
    out["_metrics"] = dict.fromkeys(metric_paths, 0.0)
    out["_shares"] = {p: [] for p in metric_paths if p.split(".")[-1] in SHARE_METRICS}
    return out


def _finish(out: dict[str, Any]) -> dict[str, Any]:
    sums = out.pop("_metrics")
    shares = out.pop("_shares")
    for p, value in sums.items():
        if p not in shares:
            _set(out, p, _metric_out(p.split(".")[-1], value))
        elif shares[p]:
            _set(out, p, round(sum(shares[p]) / len(shares[p]), 4))
    return out


def _group(
    rows: list[dict[str, Any]], key_paths: list[str], metric_paths: list[str]
) -> list[dict[str, Any]]:
    """Group rows by the selected non-metric fields; sum additive metrics."""
    grouped: dict[str, dict[str, Any]] = {}
    for row in rows:
        key = json.dumps([get(row, p) for p in key_paths], default=str)
        out = grouped.setdefault(key, _new_group(row, key_paths, metric_paths))
        for p in metric_paths:
            value = get(row, p)
            if p in out["_shares"]:
                if value is not None:
                    out["_shares"][p].append(float(value))
            else:
                out["_metrics"][p] += float(value or 0)
    return [_finish(out) for out in grouped.values()]


def run_query(data: DemoAccountData, query: str) -> list[dict[str, Any]]:
    """Rows for one GAQL query, as the REST API would return them."""
    try:
        q = parse(query)
    except GaqlError as exc:
        raise DemoQueryError(str(exc)) from None
    paths = [to_camel(f) for f in q.fields]
    metric_paths = [p for p in paths if p.startswith("metrics.")]
    by_action = any("segments.conversionAction" in p for p in paths) or any(
        "segments.conversionAction" in c.field for c in q.where
    )
    uses_facts = (
        bool(metric_paths)
        or any(p.startswith("segments.") for p in paths)
        or any(c.field.startswith("segments.") for c in q.where)
    )
    rows = data.facts(q.resource, by_action) if uses_facts else data.records(q.resource)
    rows = [r for r in rows if all(matches(r, c, data.today) for c in q.where)]
    key_paths = [p for p in paths if not p.startswith("metrics.")]
    results = _group(rows, key_paths, metric_paths)
    for field, desc in reversed(q.order_by):

        def by_field(row: dict[str, Any], path: str = field) -> tuple[int, Any]:
            return _sort_key(get(row, path))

        results.sort(key=by_field, reverse=desc)
    if q.limit is not None:
        results = results[: q.limit]
    return results


def _sort_key(value: Any) -> tuple[int, Any]:
    if value is None:
        return (0, 0)
    try:
        return (1, float(value))
    except (TypeError, ValueError):
        return (2, str(value))


# ---- field metadata ---------------------------------------------------------------------
DEMO_FIELDS: Final = (
    ("campaign.id", "ATTRIBUTE", "INT64"),
    ("campaign.name", "ATTRIBUTE", "STRING"),
    ("campaign.status", "ATTRIBUTE", "ENUM"),
    ("campaign.advertising_channel_type", "ATTRIBUTE", "ENUM"),
    ("campaign_budget.amount_micros", "ATTRIBUTE", "INT64"),
    ("campaign_budget.name", "ATTRIBUTE", "STRING"),
    ("ad_group.id", "ATTRIBUTE", "INT64"),
    ("ad_group.name", "ATTRIBUTE", "STRING"),
    ("metrics.clicks", "METRIC", "INT64"),
    ("metrics.conversions", "METRIC", "DOUBLE"),
    ("metrics.cost_micros", "METRIC", "INT64"),
    ("metrics.impressions", "METRIC", "INT64"),
    ("segments.date", "SEGMENT", "DATE"),
    ("segments.device", "SEGMENT", "ENUM"),
)


def search_fields(query: str) -> list[dict[str, Any]]:
    match = re.search(r"name LIKE '([^']*)'", query)
    prefix = (match.group(1) if match else "").rstrip("%")
    return [
        {
            "resourceName": f"googleAdsFields/{name}",
            "name": name,
            "category": category,
            "dataType": data_type,
            "selectable": True,
            "filterable": True,
            "sortable": category != "SEGMENT" or name == "segments.date",
            "isRepeated": False,
        }
        for name, category, data_type in DEMO_FIELDS
        if name.startswith(prefix)
    ]
