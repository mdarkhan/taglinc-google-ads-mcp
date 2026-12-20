"""Synthetic demo accounts in the shape of the Google Ads REST API (checked against real
responses on 2026-12-11: lowerCamelCase keys, int64 values as strings).

All IDs and names are invented. Metrics are generated deterministically (no randomness),
so tests and demos are repeatable. The data contains deliberate problems for the
diagnostics: a budget-limited campaign, a campaign spending without conversions, a
disapproved ad, wasted search terms, a shared budget, an enabled conversion action that
never records conversions, and a low quality score keyword.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any, Final

DAYS: Final = 90
DEVICES: Final = (("MOBILE", 0.6), ("DESKTOP", 0.32), ("TABLET", 0.08))
SEARCH_NETWORKS: Final = (("SEARCH", 0.85), ("SEARCH_PARTNERS", 0.15))
DISPLAY_NETWORKS: Final = (("CONTENT", 1.0),)


@dataclass
class Campaign:
    id: str
    name: str
    channel: str
    status: str
    budget_id: str
    daily_impressions: float
    ctr: float
    cpc: float
    conv_rate: float
    value_per_conv: float
    primary_status: str = "ELIGIBLE"
    primary_status_reasons: list[str] = field(default_factory=list)
    bidding: str = "MAXIMIZE_CONVERSIONS"
    # Search impression share for the whole period (None = Google gives none, e.g. Display).
    impression_share: float | None = None
    lost_to_budget: float | None = None
    lost_to_rank: float | None = None
    networks: dict[str, Any] | None = None  # set by demo mutations; None = channel default


@dataclass
class Account:
    customer_id: str
    name: str
    currency: str
    time_zone: str
    manager: bool = False
    auto_tagging: bool = True
    budgets: list[dict[str, Any]] = field(default_factory=list)
    campaigns: list[Campaign] = field(default_factory=list)
    ad_groups: list[dict[str, Any]] = field(default_factory=list)
    ads: list[dict[str, Any]] = field(default_factory=list)
    keywords: list[dict[str, Any]] = field(default_factory=list)
    search_terms: list[dict[str, Any]] = field(default_factory=list)
    conversion_actions: list[dict[str, Any]] = field(default_factory=list)
    recommendations: list[dict[str, Any]] = field(default_factory=list)
    campaign_negatives: list[dict[str, Any]] = field(default_factory=list)


def _wave(day: int, seed: int) -> float:
    """A smooth, repeatable daily multiplier around 1.0 (weekly pattern plus drift)."""
    return 1.0 + 0.18 * math.sin((day + seed) * 2 * math.pi / 7) + 0.05 * math.sin(day / 11)


def demo_accounts(manager_id: str, client_ids: tuple[str, str]) -> dict[str, Account]:
    shoes, cafe = client_ids
    manager = Account(manager_id, "Demo Agency (Manager)", "USD", "America/New_York", True)

    store = Account(shoes, "Demo Shoe Store", "USD", "America/New_York")
    store.budgets = [
        _budget("5001", "Brand budget", 50, shared=False, refs=1),
        _budget("5002", "Generic shoes budget", 40, shared=False, refs=1),
        _budget("5003", "Shared prospecting budget", 30, shared=True, refs=2),
        _budget("5004", "Old promo budget", 20, shared=False, refs=1),
        _budget("5005", "Holiday budget", 25, shared=False, refs=1),
    ]
    store.campaigns = [
        Campaign(
            "101", "Brand Search", "SEARCH", "ENABLED", "5001", 900, 0.12, 0.45, 0.11, 85,
            impression_share=0.92, lost_to_budget=0.0, lost_to_rank=0.08,
        ),
        Campaign(
            "102", "Generic Search - Running Shoes", "SEARCH", "ENABLED", "5002",
            5200, 0.035, 1.9, 0.018, 95,
            primary_status="LIMITED",
            primary_status_reasons=["BUDGET_CONSTRAINED", "HAS_ADS_DISAPPROVED"],
            impression_share=0.41, lost_to_budget=0.35, lost_to_rank=0.24,
        ),
        Campaign(
            "103", "Display Remarketing", "DISPLAY", "ENABLED", "5003", 30000, 0.004, 0.6,
            0.0, 0, bidding="TARGET_CPA",
        ),
        Campaign(
            "104", "Competitor Search", "SEARCH", "ENABLED", "5003", 700, 0.05, 2.4, 0.012, 90,
            impression_share=0.0999, lost_to_budget=0.05, lost_to_rank=0.81,
        ),
        Campaign(
            "105", "Old Promo (paused)", "SEARCH", "PAUSED", "5004", 0, 0, 0, 0, 0,
            primary_status="PAUSED", primary_status_reasons=["CAMPAIGN_PAUSED"],
        ),
        Campaign(
            "106", "Holiday 2025 (ended)", "SEARCH", "ENABLED", "5005", 0, 0, 0, 0, 0,
            primary_status="ENDED", primary_status_reasons=["CAMPAIGN_ENDED"],
        ),
    ]  # fmt: skip
    store.ad_groups = [
        _ad_group("2011", "Brand - Exact", "101", 1.0, 0.6),
        _ad_group("2021", "Running Shoes - Broad", "102", 0.7, 1.5),
        _ad_group("2022", "Trail Shoes", "102", 0.3, 1.8),
        _ad_group("2031", "All Visitors", "103", 1.0, 0.5, type_="DISPLAY_STANDARD"),
        _ad_group("2041", "Competitors", "104", 1.0, 2.2),
        _ad_group("2051", "Summer Sale", "105", 1.0, 1.0, status="PAUSED"),
    ]
    store.ads = [
        _ad("3011", "2011", 1.0, ["Demo Shoe Store", "Official Site", "Free Returns"]),
        _ad("3021", "2021", 0.8, ["Running Shoes Sale", "Fast Delivery", "Shop Now"]),
        _ad(
            "3022", "2021", 0.2, ["Best Running Shoes Guaranteed", "No. 1 Store", "Buy"],
            approval="DISAPPROVED",
        ),
        _ad("3023", "2022", 1.0, ["Trail Running Shoes", "Grip on Any Ground", "Order Today"]),
        _ad("3031", "2031", 1.0, [], ad_type="RESPONSIVE_DISPLAY_AD"),
        _ad("3041", "2041", 1.0, ["Better Than The Rest", "Compare Prices", "Shop Now"]),
        _ad("3051", "2051", 1.0, ["Summer Sale", "Up To 50% Off", "Ends Soon"], status="PAUSED"),
    ]  # fmt: skip
    store.keywords = [
        _kw("4011", "2011", "demo shoe store", "EXACT", 0.6, 9),
        _kw("4021", "2021", "running shoes", "BROAD", 1.5, 6),
        _kw("4022", "2021", "shoes", "BROAD", 1.2, 3),
        _kw("4023", "2022", "trail running shoes", "PHRASE", 1.8, 7),
        _kw("4024", "2021", "free", "BROAD", None, None, negative=True),
        _kw("4041", "2041", "other shoe brand", "PHRASE", 2.2, 4),
    ]
    store.search_terms = [
        _term("demo shoe store", "2011", 0.7, 1.0, "ADDED"),
        _term("demo shoe store returns", "2011", 0.2, 0.6, "NONE"),
        _term("running shoes", "2021", 0.35, 1.4, "ADDED"),
        _term("best running shoes for women", "2021", 0.2, 1.0, "NONE"),
        _term("free running shoes", "2021", 0.1, 0.0, "EXCLUDED"),
        _term("running shoes repair near me", "2021", 0.12, 0.0, "NONE"),
        _term("jobs at running shoe store", "2021", 0.08, 0.0, "NONE"),
        _term("cheap shoes", "2021", 0.1, 0.2, "NONE"),
        _term("trail running shoes", "2022", 0.6, 1.2, "ADDED"),
        _term("trail shoes size guide", "2022", 0.25, 0.0, "NONE"),
        _term("other shoe brand outlet", "2041", 0.6, 0.6, "NONE"),
        _term("other shoe brand customer service", "2041", 0.3, 0.0, "NONE"),
    ]
    store.conversion_actions = [
        _conv("6001", "Purchase", "PURCHASE", True, 0.9),
        _conv("6002", "Newsletter sign-up", "SIGNUP", True, 0.1),
        _conv("6003", "Add to cart", "ADD_TO_CART", False, 0.0, secondary=2.5),
        _conv("6004", "Old lead form", "SUBMIT_LEAD_FORM", True, 0.0),
    ]
    store.campaign_negatives = [
        {"id": "4091", "campaign": "102", "text": "jobs", "match": "BROAD"},
    ]
    store.recommendations = [
        {"type": "CAMPAIGN_BUDGET", "campaign": "102"},
        {"type": "KEYWORD", "campaign": "102"},
        {"type": "RESPONSIVE_SEARCH_AD_ASSET", "campaign": "104"},
    ]

    euro = Account(cafe, "Demo Café Berlin", "EUR", "Europe/Berlin", auto_tagging=False)
    euro.budgets = [_budget("5101", "Local search budget", 15, shared=False, refs=1)]
    euro.campaigns = [
        Campaign("111", "Local Search - Café", "SEARCH", "ENABLED", "5101", 400, 0.08, 0.7,
                 0.09, 22, impression_share=0.67, lost_to_budget=0.02, lost_to_rank=0.31),
    ]  # fmt: skip
    euro.ad_groups = [_ad_group("2111", "Café near me", "111", 1.0, 0.7)]
    euro.ads = [_ad("3111", "2111", 1.0, ["Café in Berlin", "Fresh Coffee", "Open Daily"])]
    euro.keywords = [_kw("4111", "2111", "café berlin", "PHRASE", 0.7, 8)]
    euro.search_terms = [
        _term("café berlin mitte", "2111", 0.6, 1.2, "NONE"),
        _term("café jobs berlin", "2111", 0.1, 0.0, "NONE"),
    ]
    euro.conversion_actions = [_conv("6101", "Table booking", "BOOK_APPOINTMENT", True, 1.0)]
    return {manager_id: manager, shoes: store, cafe: euro}


def _budget(id_: str, name: str, amount: float, *, shared: bool, refs: int) -> dict[str, Any]:
    return {
        "id": id_,
        "name": name,
        "amountMicros": str(int(amount * 1_000_000)),
        "deliveryMethod": "STANDARD",
        "explicitlyShared": shared,
        "referenceCount": str(refs),
        "status": "ENABLED",
        "period": "DAILY",
    }


def _ad_group(
    id_: str, name: str, campaign: str, weight: float, cpc: float, *,
    status: str = "ENABLED", type_: str = "SEARCH_STANDARD",
) -> dict[str, Any]:  # fmt: skip
    return {
        "id": id_, "name": name, "campaign": campaign, "weight": weight, "status": status,
        "type": type_, "cpcBidMicros": str(int(cpc * 1_000_000)),
    }  # fmt: skip


def _ad(
    id_: str, ad_group: str, weight: float, headlines: list[str], *,
    approval: str = "APPROVED", status: str = "ENABLED", ad_type: str = "RESPONSIVE_SEARCH_AD",
) -> dict[str, Any]:  # fmt: skip
    return {
        "id": id_, "adGroup": ad_group, "weight": weight, "headlines": headlines,
        "approval": approval, "status": status, "type": ad_type,
    }  # fmt: skip


def _kw(
    id_: str, ad_group: str, text: str, match: str, cpc: float | None, qs: int | None, *,
    negative: bool = False,
) -> dict[str, Any]:  # fmt: skip
    return {
        "id": id_, "adGroup": ad_group, "text": text, "match": match, "cpc": cpc, "qs": qs,
        "negative": negative,
    }  # fmt: skip


def _term(
    text: str, ad_group: str, share: float, conv_factor: float, status: str
) -> dict[str, Any]:
    return {
        "text": text, "adGroup": ad_group, "share": share, "conv": conv_factor, "status": status
    }  # fmt: skip


def _conv(
    id_: str, name: str, category: str, primary: bool, share: float, secondary: float = 0.0
) -> dict[str, Any]:
    return {
        "id": id_, "name": name, "category": category, "primary": primary, "share": share,
        "secondary": secondary,
    }  # fmt: skip


def daily_metrics(campaign: Campaign, day: int, seed: int) -> dict[str, float]:
    """Metrics of one campaign on one day (day 0 = oldest of the DAYS window)."""
    if campaign.status != "ENABLED" or not campaign.daily_impressions:
        return {"impressions": 0, "clicks": 0, "cost": 0.0, "conversions": 0.0, "value": 0.0}
    wave = _wave(day, seed)
    impressions = round(campaign.daily_impressions * wave)
    clicks = round(impressions * campaign.ctr)
    cost = round(clicks * campaign.cpc * (0.95 + 0.1 * math.cos(day)), 2)
    conversions = round(clicks * campaign.conv_rate * wave, 2)
    return {
        "impressions": impressions,
        "clicks": clicks,
        "cost": cost,
        "conversions": conversions,
        "value": round(conversions * campaign.value_per_conv, 2),
    }


def window(today: date) -> list[date]:
    """The demo's dates: the DAYS days up to and including today."""
    return [today - timedelta(days=DAYS - 1 - i) for i in range(DAYS)]
