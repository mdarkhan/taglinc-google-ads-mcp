"""Mutations for the demo fake: ``customers/{id}/{service}:mutate`` on in-memory accounts.

Behaves like the REST API for what this server sends: ``validateOnly`` checks without
changing anything, ``partialFailure`` applies the valid operations and reports the others
in ``partialFailureError``, and errors carry a GoogleAdsFailure whose field path names the
failing operation (``operations[i]``). The checks are a small, documented subset of
Google's (duplicate names, missing fields, unknown items, budget units); the real API
checks much more.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any, Final

from taglinc_google_ads_mcp.demo.data import Account, Campaign

FAILURE_TYPE: Final = "type.googleapis.com/google.ads.googleads.v26.errors.GoogleAdsFailure"
_RN: Final = re.compile(r"^customers/([0-9]{10})/([A-Za-z]+)/([0-9~]+)$")
MIN_UNIT_MICROS: Final = 10_000


class OpError(Exception):
    def __init__(self, category: str, value: str, message: str, field: str | None = None):
        super().__init__(message)
        self.category, self.value, self.message, self.field = category, value, message, field


# Characters Google refuses in keyword text (subset; enough for the demo).
_INVALID_KEYWORD_CHARS = frozenset("!@%^()={};~`<>?\\|,")


def _parse_rn(account: Account, name: Any, collection: str) -> list[str]:
    match = _RN.fullmatch(str(name or ""))
    if not match or match[2] != collection or match[1] != account.customer_id:
        raise OpError("requestError", "INVALID_RESOURCE_NAME", f"Bad resource name {name!r}.")
    return match[3].split("~")


def _next_id(existing: list[str]) -> str:
    return str(max((int(i) for i in existing), default=900) + 1)


def _required(body: dict[str, Any], key: str, path: str | None = None) -> Any:
    value = body.get(key)
    if value in (None, ""):
        raise OpError(
            "fieldError", "REQUIRED", f"The field {path or key} is required.", path or key
        )
    return value


def _check_units(micros: int) -> None:
    if micros <= 0 or micros % MIN_UNIT_MICROS:
        raise OpError(
            "campaignBudgetError",
            "NON_MULTIPLE_OF_MINIMUM_CURRENCY_UNIT",
            "The budget amount must be a multiple of the currency's minimum unit.",
        )


def _not_removed(status: Any) -> None:
    if status == "REMOVED":
        raise OpError("mutateError", "RESOURCE_NOT_FOUND", "The item was removed.")


class DemoMutator:
    """Applies one service's operations to one demo account."""

    def __init__(self, account: Account) -> None:
        self.a = account

    def _rn(self, collection: str, *ids: str) -> str:
        return f"customers/{self.a.customer_id}/{collection}/{'~'.join(ids)}"

    def _find(self, items: list[Any], match: Callable[[Any], bool], what: str) -> Any:
        for item in items:
            if match(item):
                return item
        raise OpError("mutateError", "RESOURCE_NOT_FOUND", f"{what} doesn't exist.")

    def campaign(self, cid: str) -> Campaign:
        found: Campaign = self._find(self.a.campaigns, lambda c: c.id == cid, f"Campaign {cid}")
        return found

    def budget(self, bid: str) -> dict[str, Any]:
        found: dict[str, Any] = self._find(
            self.a.budgets, lambda b: b["id"] == bid, f"Budget {bid}"
        )
        return found

    def group(self, gid: str) -> dict[str, Any]:
        found: dict[str, Any] = self._find(
            self.a.ad_groups, lambda g: g["id"] == gid, f"Ad group {gid}"
        )
        return found

    def keyword(self, gid: str, kid: str) -> dict[str, Any]:
        found: dict[str, Any] = self._find(
            self.a.keywords,
            lambda k: k["adGroup"] == gid and k["id"] == kid,
            f"Criterion {kid}",
        )
        return found

    def ad(self, gid: str, ad_id: str) -> dict[str, Any]:
        found: dict[str, Any] = self._find(
            self.a.ads, lambda a: a["adGroup"] == gid and a["id"] == ad_id, f"Ad {ad_id}"
        )
        return found

    def _criterion_ids(self) -> list[str]:
        return [k["id"] for k in self.a.keywords] + [n["id"] for n in self.a.campaign_negatives]

    # ---- services ------------------------------------------------------------------------
    def campaign_budgets(self, op: dict[str, Any], apply: bool) -> str:
        if "create" in op:
            body = op["create"]
            name = _required(body, "name")
            micros = int(_required(body, "amountMicros"))
            _check_units(micros)
            if any(b["name"] == name and b["status"] != "REMOVED" for b in self.a.budgets):
                raise OpError("campaignBudgetError", "DUPLICATE_NAME", "Duplicate budget name.")
            new = {
                "id": _next_id([b["id"] for b in self.a.budgets]),
                "name": name,
                "amountMicros": str(micros),
                "deliveryMethod": body.get("deliveryMethod", "STANDARD"),
                "explicitlyShared": bool(body.get("explicitlyShared", True)),
                "referenceCount": "0",
                "status": "ENABLED",
                "period": "DAILY",
            }
            if apply:
                self.a.budgets.append(new)
            return self._rn("campaignBudgets", new["id"])
        if "update" not in op:
            raise OpError("requestError", "UNSUPPORTED", "The demo can't remove budgets.")
        body = op["update"]
        (bid,) = _parse_rn(self.a, body.get("resourceName"), "campaignBudgets")
        budget = self.budget(bid)
        if "amountMicros" in body:
            _check_units(int(body["amountMicros"]))
        if apply:
            budget.update({k: v for k, v in body.items() if k in ("amountMicros", "name")})
        return str(body["resourceName"])

    def campaigns(self, op: dict[str, Any], apply: bool) -> str:
        if "create" in op:
            body = op["create"]
            name = _required(body, "name")
            _required(body, "containsEuPoliticalAdvertising")
            (bid,) = _parse_rn(self.a, _required(body, "campaignBudget"), "campaignBudgets")
            self.budget(bid)
            if any(c.name == name and c.status != "REMOVED" for c in self.a.campaigns):
                raise OpError(
                    "campaignError", "DUPLICATE_CAMPAIGN_NAME", "Duplicate campaign name."
                )
            bidding = "MAXIMIZE_CONVERSIONS"
            if "manualCpc" in body:
                bidding = "MANUAL_CPC"
            elif "targetSpend" in body:
                bidding = "TARGET_SPEND"
            new = Campaign(
                _next_id([c.id for c in self.a.campaigns]), name,
                body.get("advertisingChannelType", "SEARCH"), body.get("status", "ENABLED"),
                bid, 0, 0, 0, 0, 0, primary_status="PAUSED", bidding=bidding,
            )  # fmt: skip
            new.networks = dict(body.get("networkSettings") or {})
            if apply:
                self.a.campaigns.append(new)
            return self._rn("campaigns", new.id)
        if "update" in op:
            body = op["update"]
            (cid,) = _parse_rn(self.a, body.get("resourceName"), "campaigns")
            camp = self.campaign(cid)
            _not_removed(camp.status)
            if apply:
                camp.name = body.get("name", camp.name)
                if "status" in body:
                    camp.status = body["status"]
                    camp.primary_status = "ELIGIBLE" if body["status"] == "ENABLED" else "PAUSED"
                if "networkSettings" in body:
                    camp.networks = {**(camp.networks or {}), **body["networkSettings"]}
            return str(body["resourceName"])
        (cid,) = _parse_rn(self.a, op.get("remove"), "campaigns")
        camp = self.campaign(cid)
        _not_removed(camp.status)
        if apply:
            camp.status = "REMOVED"
            camp.primary_status = "REMOVED"
        return str(op["remove"])

    def ad_groups(self, op: dict[str, Any], apply: bool) -> str:
        if "create" in op:
            body = op["create"]
            name = _required(body, "name")
            (cid,) = _parse_rn(self.a, _required(body, "campaign"), "campaigns")
            _not_removed(self.campaign(cid).status)
            if any(g["campaign"] == cid and g["name"] == name for g in self.a.ad_groups):
                raise OpError("adGroupError", "DUPLICATE_ADGROUP_NAME", "Duplicate ad group name.")
            new = {
                "id": _next_id([g["id"] for g in self.a.ad_groups]),
                "name": name,
                "campaign": cid,
                "weight": 0.0,
                "status": body.get("status", "ENABLED"),
                "type": body.get("type", "SEARCH_STANDARD"),
                "cpcBidMicros": body.get("cpcBidMicros", "1000000"),
            }
            if apply:
                self.a.ad_groups.append(new)
            return self._rn("adGroups", new["id"])
        if "update" in op:
            body = op["update"]
            (gid,) = _parse_rn(self.a, body.get("resourceName"), "adGroups")
            group = self.group(gid)
            _not_removed(group["status"])
            if apply:
                group.update(
                    {k: v for k, v in body.items() if k in ("name", "status", "cpcBidMicros")}
                )
            return str(body["resourceName"])
        (gid,) = _parse_rn(self.a, op.get("remove"), "adGroups")
        group = self.group(gid)
        _not_removed(group["status"])
        if apply:
            group["status"] = "REMOVED"
        return str(op["remove"])

    def ad_group_criteria(self, op: dict[str, Any], apply: bool) -> str:
        if "create" in op:
            body = op["create"]
            (gid,) = _parse_rn(self.a, _required(body, "adGroup"), "adGroups")
            _not_removed(self.group(gid)["status"])
            keyword = _required(body, "keyword")
            kw_text = str(_required(keyword, "text", "keyword.text"))
            if len(kw_text) > 80:
                raise OpError("criterionError", "KEYWORD_TEXT_TOO_LONG", "Keyword too long.")
            if any(ch in _INVALID_KEYWORD_CHARS for ch in kw_text):
                raise OpError(
                    "criterionError",
                    "KEYWORD_HAS_INVALID_CHARS",
                    "Keyword text has invalid characters or symbols.",
                )
            new = {
                "id": _next_id(self._criterion_ids()),
                "adGroup": gid,
                "text": kw_text,
                "match": _required(keyword, "matchType", "keyword.matchType"),
                "cpc": int(body["cpcBidMicros"]) / 1_000_000 if "cpcBidMicros" in body else None,
                "qs": None,
                "negative": bool(body.get("negative", False)),
                "status": body.get("status", "ENABLED"),
            }
            if apply:
                self.a.keywords.append(new)
            return self._rn("adGroupCriteria", gid, new["id"])
        if "update" in op:
            body = op["update"]
            gid, kid = _parse_rn(self.a, body.get("resourceName"), "adGroupCriteria")
            kw = self.keyword(gid, kid)
            _not_removed(kw.get("status", "ENABLED"))
            if apply:
                if "status" in body:
                    kw["status"] = body["status"]
                if "cpcBidMicros" in body:
                    kw["cpc"] = int(body["cpcBidMicros"]) / 1_000_000
            return str(body["resourceName"])
        gid, kid = _parse_rn(self.a, op.get("remove"), "adGroupCriteria")
        kw = self.keyword(gid, kid)
        _not_removed(kw.get("status", "ENABLED"))
        if apply:
            kw["status"] = "REMOVED"
        return str(op["remove"])

    def campaign_criteria(self, op: dict[str, Any], apply: bool) -> str:
        if "create" in op:
            body = op["create"]
            (cid,) = _parse_rn(self.a, _required(body, "campaign"), "campaigns")
            self.campaign(cid)
            if not body.get("negative"):
                raise OpError("requestError", "UNSUPPORTED", "The demo only adds negatives.")
            keyword = _required(body, "keyword")
            new = {
                "id": _next_id(self._criterion_ids()),
                "campaign": cid,
                "text": str(_required(keyword, "text", "keyword.text")),
                "match": _required(keyword, "matchType", "keyword.matchType"),
            }
            if apply:
                self.a.campaign_negatives.append(new)
            return self._rn("campaignCriteria", cid, new["id"])
        if "remove" not in op:
            raise OpError("requestError", "UNSUPPORTED", "The demo can't update this.")
        cid, kid = _parse_rn(self.a, op.get("remove"), "campaignCriteria")
        found = [n for n in self.a.campaign_negatives if n["campaign"] == cid and n["id"] == kid]
        if not found:
            raise OpError("mutateError", "RESOURCE_NOT_FOUND", f"Criterion {kid} doesn't exist.")
        if apply:
            self.a.campaign_negatives.remove(found[0])
        return str(op["remove"])

    def ad_group_ads(self, op: dict[str, Any], apply: bool) -> str:
        if "update" in op:
            body = op["update"]
            gid, ad_id = _parse_rn(self.a, body.get("resourceName"), "adGroupAds")
            ad = self.ad(gid, ad_id)
            _not_removed(ad["status"])
            if apply and "status" in body:
                ad["status"] = body["status"]
            return str(body["resourceName"])
        if "remove" not in op:
            raise OpError("requestError", "UNSUPPORTED", "The demo can't create ads.")
        gid, ad_id = _parse_rn(self.a, op.get("remove"), "adGroupAds")
        ad = self.ad(gid, ad_id)
        if apply:
            ad["status"] = "REMOVED"
        return str(op["remove"])


SERVICES: Final[dict[str, Callable[[DemoMutator, dict[str, Any], bool], str]]] = {
    "campaignBudgets": DemoMutator.campaign_budgets,
    "campaigns": DemoMutator.campaigns,
    "adGroups": DemoMutator.ad_groups,
    "adGroupCriteria": DemoMutator.ad_group_criteria,
    "campaignCriteria": DemoMutator.campaign_criteria,
    "adGroupAds": DemoMutator.ad_group_ads,
}


def _error(index: int, err: OpError) -> dict[str, Any]:
    elements: list[dict[str, Any]] = [{"fieldName": "operations", "index": index}]
    if err.field:
        elements += [{"fieldName": "create"}] + [
            {"fieldName": part} for part in err.field.split(".")
        ]
    return {
        "errorCode": {err.category: err.value},
        "message": err.message,
        "location": {"fieldPathElements": elements},
    }


def run_mutate(account: Account, service: str, body: dict[str, Any]) -> tuple[int, Any]:
    """(HTTP status, JSON body) for one mutate request, like the REST API."""
    handler = SERVICES.get(service)
    if handler is None:
        return 404, {"error": {"code": 404, "message": f"Unknown service {service}."}}
    operations = list(body.get("operations") or [])
    partial = bool(body.get("partialFailure"))
    mutator = DemoMutator(account)
    errors: list[dict[str, Any]] = []
    for index, op in enumerate(operations):  # check everything before changing anything
        try:
            handler(mutator, op, False)
        except OpError as err:
            errors.append(_error(index, err))
    failure = {"@type": FAILURE_TYPE, "errors": errors, "requestId": "demo-request"}
    if errors and not partial:
        return 400, {
            "error": {
                "code": 400,
                "message": "Request contains an invalid argument.",
                "status": "INVALID_ARGUMENT",
                "details": [failure],
            }
        }
    if body.get("validateOnly"):
        # Seen on the real API (ADS-11): validateOnly + partialFailure reports the operations
        # that would fail in partialFailureError instead of failing the request.
        if errors:
            return 200, {"partialFailureError": _partial_error(failure)}
        return 200, {}
    failed = {e["location"]["fieldPathElements"][0]["index"] for e in errors}
    results = [
        {} if i in failed else {"resourceName": handler(mutator, op, True)}
        for i, op in enumerate(operations)
    ]
    response: dict[str, Any] = {"results": results}
    if errors:
        response["partialFailureError"] = _partial_error(failure)
    return 200, response


def _partial_error(failure: dict[str, Any]) -> dict[str, Any]:
    return {"code": 3, "message": "Multiple errors in 'details'.", "details": [failure]}
