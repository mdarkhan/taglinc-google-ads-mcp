"""Observed and calculated metrics.

Observed values are summed exactly as Google returns them. Calculated metrics (CTR, CPC,
CPM, conversion rate, cost per conversion, ROAS) are always computed from the summed
observed values, never averaged across rows, and are None (with a note) when the
denominator is zero. Their formulas are part of every report.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any, Final

from pydantic import BaseModel, Field

from taglinc_google_ads_mcp.api.encoding import MICROS_PER_UNIT, Money, as_int, money

# GAQL fields every performance query selects (all additive across rows).
METRIC_FIELDS: Final = (
    "metrics.impressions",
    "metrics.clicks",
    "metrics.cost_micros",
    "metrics.conversions",
    "metrics.conversions_value",
    "metrics.all_conversions",
)
FORMULAS: Final = {
    "ctr": "clicks / impressions",
    "average_cpc": "cost / clicks",
    "cpm": "cost / impressions * 1000",
    "conversion_rate": "conversions / clicks",
    "cost_per_conversion": "cost / conversions",
    "roas": "conversions_value / cost",
}
CONVERSION_NOTE: Final = (
    "Conversions are Google Ads' 'conversions' column (primary conversion actions, Google Ads "
    "attribution). They are not comparable one-to-one with GA4 or Meta conversions."
)


class ObservedMetrics(BaseModel):
    """Values as reported by Google Ads (summed over the rows of a group)."""

    impressions: int = 0
    clicks: int = 0
    cost: Money
    conversions: float = 0.0
    conversions_value: float = 0.0
    all_conversions: float = 0.0


class CalculatedMetrics(BaseModel):
    """Computed by this server from the observed values; see the report's ``formulas``."""

    ctr: float | None = Field(default=None, description="Share, 0.05 = 5%.")
    average_cpc: float | None = Field(default=None, description="In the account currency.")
    cpm: float | None = Field(default=None, description="In the account currency.")
    conversion_rate: float | None = Field(default=None, description="Share of clicks.")
    cost_per_conversion: float | None = Field(default=None, description="Account currency.")
    roas: float | None = Field(default=None, description="Conversion value per unit of cost.")


def _float(value: Any) -> float:
    if isinstance(value, bool):
        return 0.0
    if isinstance(value, int | float):
        return float(value)
    try:
        return float(str(value))
    except ValueError:
        return 0.0


class MetricSum:
    """Accumulates additive metrics from GAQL result rows (``row["metrics"]``)."""

    def __init__(self) -> None:
        self.impressions = 0
        self.clicks = 0
        self.cost_micros = 0
        self.conversions = 0.0
        self.conversions_value = 0.0
        self.all_conversions = 0.0
        self.rows = 0

    def add_row(self, metrics: dict[str, Any] | None) -> MetricSum:
        m = metrics or {}
        self.impressions += as_int(m.get("impressions")) or 0
        self.clicks += as_int(m.get("clicks")) or 0
        self.cost_micros += as_int(m.get("costMicros")) or 0
        self.conversions += _float(m.get("conversions", 0))
        self.conversions_value += _float(m.get("conversionsValue", 0))
        self.all_conversions += _float(m.get("allConversions", 0))
        self.rows += 1
        return self

    def add(self, other: MetricSum) -> MetricSum:
        self.impressions += other.impressions
        self.clicks += other.clicks
        self.cost_micros += other.cost_micros
        self.conversions += other.conversions
        self.conversions_value += other.conversions_value
        self.all_conversions += other.all_conversions
        self.rows += other.rows
        return self

    @property
    def cost(self) -> float:
        return float(Decimal(self.cost_micros) / MICROS_PER_UNIT)

    def observed(self, currency: str | None) -> ObservedMetrics:
        cost = money(self.cost_micros, currency)
        assert cost is not None  # noqa: S101 - cost_micros is always an int here
        return ObservedMetrics(
            impressions=self.impressions,
            clicks=self.clicks,
            cost=cost,
            conversions=round(self.conversions, 4),
            conversions_value=round(self.conversions_value, 4),
            all_conversions=round(self.all_conversions, 4),
        )

    def calculated(self) -> CalculatedMetrics:
        cost = self.cost
        return CalculatedMetrics(
            ctr=ratio(self.clicks, self.impressions),
            average_cpc=ratio(cost, self.clicks, digits=4),
            cpm=ratio(cost * 1000, self.impressions, digits=4),
            conversion_rate=ratio(self.conversions, self.clicks),
            cost_per_conversion=ratio(cost, self.conversions, digits=4),
            roas=ratio(self.conversions_value, cost, digits=4),
        )


def ratio(numerator: float, denominator: float, *, digits: int = 6) -> float | None:
    if not denominator:
        return None
    return round(numerator / denominator, digits)


def change(current: float | None, previous: float | None) -> dict[str, float | None]:
    """Absolute and relative change; relative is None when the previous value is 0/None."""
    if current is None or previous is None:
        return {"absolute": None, "relative": None}
    return {
        "absolute": round(current - previous, 6),
        "relative": ratio(current - previous, previous) if previous else None,
    }
