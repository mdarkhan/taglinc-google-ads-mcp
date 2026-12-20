"""Mutate operations for the write tools, and the numbers their previews show.

Operations follow the REST JSON of the Google Ads API v26 (``create`` / ``update`` +
``updateMask`` / ``remove``, int64 values as strings). Field names were checked against
Google's field service on 2026-12-11; ``containsEuPoliticalAdvertising`` is required when
creating a campaign.
"""

from __future__ import annotations

import re
from decimal import Decimal
from typing import Annotated, Any, Final, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from taglinc_google_ads_mcp.api.encoding import as_int, decimal_to_micros, money, update_mask

MatchType = Literal["EXACT", "PHRASE", "BROAD"]
Status = Literal["ENABLED", "PAUSED"]
Bidding = Literal["MANUAL_CPC", "MAXIMIZE_CLICKS", "MAXIMIZE_CONVERSIONS"]
DAYS_PER_MONTH: Final = Decimal("30.4")  # Google's monthly charging limit: 30.4 x daily budget
MAX_AMOUNT: Final = Decimal("10000000")
LARGE_INCREASE: Final = Decimal("0.5")  # budget increases above +50 % need extra confirmation
MAX_KEYWORDS: Final = 200
_NAME_RE: Final = re.compile(r"^[^\x00-\x1f\x7f]{1,255}$")


class InputError(ValueError):
    """A write request is not acceptable. The message says why."""


def resource(customer_id: str, collection: str, *ids: str | int) -> str:
    """``customers/1/adGroupCriteria/2~3``; IDs are checked to be numbers."""
    parts = [str(i) for i in ids]
    if not all(p.isdigit() for p in parts):
        raise InputError("IDs must be numbers.")
    return f"customers/{int(customer_id):010d}/{collection}/{'~'.join(parts)}"


def check_name(name: str, what: str = "name") -> str:
    clean = name.strip()
    if not _NAME_RE.fullmatch(clean):
        raise InputError(f"The {what} must be 1-255 characters without line breaks.")
    return clean


def amount_micros(amount: Decimal | float | str) -> int:
    value = Decimal(str(amount))
    if not value.is_finite() or value <= 0 or value > MAX_AMOUNT:
        raise InputError(f"Amounts must be greater than 0 and at most {MAX_AMOUNT}.")
    return decimal_to_micros(value)


class KeywordInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: Annotated[str, Field(min_length=1, max_length=80)]
    match_type: MatchType = "PHRASE"
    cpc_bid: Annotated[
        Decimal | None,
        Field(default=None, gt=0, description="Optional keyword bid (account currency)."),
    ] = None

    @field_validator("text")
    @classmethod
    def _one_line(cls, value: str) -> str:
        clean = " ".join(value.split())
        if not clean:
            raise ValueError("Keyword text can't be empty.")
        if len(clean.split()) > 10:
            raise ValueError("Google allows at most 10 words per keyword.")
        return clean


class NegativeKeywordInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: Annotated[str, Field(min_length=1, max_length=80)]
    match_type: MatchType = "PHRASE"

    @field_validator("text")
    @classmethod
    def _one_line(cls, value: str) -> str:
        return KeywordInput._one_line(value)


# ---- operations -----------------------------------------------------------------------------
def create(body: dict[str, Any]) -> dict[str, Any]:
    return {"create": body}


def update(body: dict[str, Any]) -> dict[str, Any]:
    return {"update": body, "updateMask": update_mask(body)}


def remove(resource_name: str) -> dict[str, Any]:
    return {"remove": resource_name}


def budget_body(name: str, micros: int, *, shared: bool) -> dict[str, Any]:
    return {
        "name": check_name(name, "budget name"),
        "amountMicros": str(micros),
        "deliveryMethod": "STANDARD",
        "explicitlyShared": shared,
    }


def campaign_body(
    *,
    name: str,
    budget_resource: str,
    bidding: Bidding,
    search_partners: bool,
    display_network: bool,
) -> dict[str, Any]:
    """A Search campaign, always created PAUSED."""
    body: dict[str, Any] = {
        "name": check_name(name, "campaign name"),
        "status": "PAUSED",
        "advertisingChannelType": "SEARCH",
        "campaignBudget": budget_resource,
        "networkSettings": {
            "targetGoogleSearch": True,
            "targetSearchNetwork": search_partners,
            "targetContentNetwork": display_network,
            "targetPartnerSearchNetwork": False,
        },
        "containsEuPoliticalAdvertising": "DOES_NOT_CONTAIN_EU_POLITICAL_ADVERTISING",
    }
    if bidding == "MANUAL_CPC":
        body["manualCpc"] = {}
    elif bidding == "MAXIMIZE_CLICKS":
        body["targetSpend"] = {}
    else:
        body["maximizeConversions"] = {}
    return body


def keyword_body(
    ad_group_resource: str, keyword: KeywordInput | NegativeKeywordInput, *, negative: bool
) -> dict[str, Any]:
    body: dict[str, Any] = {
        "adGroup": ad_group_resource,
        "status": "ENABLED",
        "keyword": {"text": keyword.text, "matchType": keyword.match_type},
    }
    if negative:
        body["negative"] = True
    elif isinstance(keyword, KeywordInput) and keyword.cpc_bid is not None:
        body["cpcBidMicros"] = str(amount_micros(keyword.cpc_bid))
    return body


def campaign_negative_body(campaign_resource: str, keyword: NegativeKeywordInput) -> dict[str, Any]:
    return {
        "campaign": campaign_resource,
        "negative": True,
        "keyword": {"text": keyword.text, "matchType": keyword.match_type},
    }


# ---- preview numbers -------------------------------------------------------------------------
def budget_change(before_micros: Any, after_micros: int, currency: str | None) -> dict[str, Any]:
    """Before/after, change and the monthly effect of a daily budget change."""
    before = as_int(before_micros) or 0
    delta = after_micros - before
    relative = (Decimal(delta) / Decimal(before)) if before else None
    monthly = (Decimal(delta) * DAYS_PER_MONTH).quantize(Decimal(1))
    old, new, month = (
        money(before, currency),
        money(after_micros, currency),
        money(int(monthly), currency),
    )
    return {
        "currency": currency,
        "daily_budget_before": old.model_dump() if old else None,
        "daily_budget_after": new.model_dump() if new else None,
        "change_percent": None if relative is None else float(round(relative * 100, 1)),
        "estimated_monthly_change": month.model_dump() if month else None,
        "is_increase": delta > 0,
        "is_large_increase": relative is not None and relative > LARGE_INCREASE,
    }


def keyword_texts(keywords: list[Any]) -> list[str]:
    return [f"{k.text} [{k.match_type}]" for k in keywords]


class Duplicate(BaseModel):
    text: str
    match_type: str


def duplicates(
    wanted: list[KeywordInput] | list[NegativeKeywordInput], existing: list[dict[str, Any]]
) -> list[Duplicate]:
    """Keywords that already exist with the same text and match type (case-insensitive)."""
    have = {(str(k.get("text", "")).lower(), str(k.get("match_type", ""))) for k in existing}
    return [
        Duplicate(text=k.text, match_type=k.match_type)
        for k in wanted
        if (k.text.lower(), k.match_type) in have
    ]
