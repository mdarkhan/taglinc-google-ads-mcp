"""Date ranges (GAQL literals, explicit dates) and metric math."""

from __future__ import annotations

from datetime import date

import pytest

from taglinc_google_ads_mcp.services.dates import (
    DateRange,
    DateRangeError,
    make_range,
    resolve_literal,
    today_in,
)
from taglinc_google_ads_mcp.services.gaql import DATE_RANGES
from taglinc_google_ads_mcp.services.metrics import MetricSum, change, ratio

THURSDAY = date(2026, 12, 10)


@pytest.mark.parametrize(
    ("literal", "start", "end"),
    [
        ("TODAY", date(2026, 12, 10), date(2026, 12, 10)),
        ("YESTERDAY", date(2026, 12, 9), date(2026, 12, 9)),
        ("LAST_7_DAYS", date(2026, 12, 3), date(2026, 12, 9)),
        ("LAST_14_DAYS", date(2026, 11, 26), date(2026, 12, 9)),
        ("LAST_30_DAYS", date(2026, 11, 10), date(2026, 12, 9)),
        ("THIS_WEEK_MON_TODAY", date(2026, 12, 7), date(2026, 12, 10)),
        ("THIS_WEEK_SUN_TODAY", date(2026, 12, 6), date(2026, 12, 10)),
        ("LAST_WEEK_MON_SUN", date(2026, 11, 30), date(2026, 12, 6)),
        ("LAST_WEEK_SUN_SAT", date(2026, 11, 29), date(2026, 12, 5)),
        ("LAST_BUSINESS_WEEK", date(2026, 11, 30), date(2026, 12, 4)),
        ("THIS_MONTH", date(2026, 12, 1), date(2026, 12, 10)),
        ("LAST_MONTH", date(2026, 11, 1), date(2026, 11, 30)),
    ],
)
def test_literals(literal: str, start: date, end: date) -> None:
    assert resolve_literal(literal, THURSDAY) == (start, end)


def test_every_grammar_literal_resolves() -> None:
    for literal in DATE_RANGES:
        start, end = resolve_literal(literal, THURSDAY)
        assert start <= end <= THURSDAY


def test_sunday_and_january_boundaries() -> None:
    sunday = date(2026, 12, 13)
    assert resolve_literal("THIS_WEEK_SUN_TODAY", sunday) == (sunday, sunday)
    assert resolve_literal("LAST_MONTH", date(2026, 1, 15)) == (
        date(2025, 12, 1),
        date(2025, 12, 31),
    )


def test_unknown_literal() -> None:
    with pytest.raises(DateRangeError):
        resolve_literal("LAST_90_DAYS", THURSDAY)


def test_make_range_and_conditions() -> None:
    lit = make_range(None, None, None, today=THURSDAY)
    assert lit.literal == "LAST_30_DAYS"
    assert lit.condition() == "segments.date DURING LAST_30_DAYS"
    assert lit.days == 30
    assert lit.describe() == "LAST_30_DAYS (2026-11-10 to 2026-12-09)"
    explicit = make_range(None, date(2026, 11, 1), date(2026, 11, 30), today=THURSDAY)
    assert explicit.condition() == "segments.date BETWEEN '2026-11-01' AND '2026-11-30'"
    assert explicit.previous() == DateRange(date(2026, 10, 2), date(2026, 10, 31))
    assert explicit.describe() == "2026-11-01 to 2026-11-30"


@pytest.mark.parametrize(
    ("args", "message"),
    [
        (("LAST_7_DAYS", date(2026, 11, 1), date(2026, 11, 2)), "not both"),
        ((None, date(2026, 11, 1), None), "both"),
        ((None, date(2026, 11, 2), date(2026, 11, 1)), "before"),
        ((None, date(2020, 1, 1), date(2026, 12, 1)), "at most"),
        ((None, date(2026, 12, 1), date(2026, 12, 20)), "future"),
        (("LAST_90_DAYS", None, None), "Unknown date_range"),
    ],
)
def test_make_range_rejects(
    args: tuple[str | None, date | None, date | None], message: str
) -> None:
    with pytest.raises(DateRangeError, match=message):
        make_range(*args, today=THURSDAY)


def test_today_in_time_zone() -> None:
    assert isinstance(today_in("Asia/Dhaka"), date)
    assert isinstance(today_in("Not/AZone"), date)
    assert isinstance(today_in(None), date)


# ---- metrics ------------------------------------------------------------------------------
def test_metric_sum_and_calculated_values() -> None:
    total = MetricSum()
    total.add_row(
        {
            "impressions": "1000",
            "clicks": "50",
            "costMicros": "25000000",
            "conversions": 2,
            "conversionsValue": 100.5,
            "allConversions": 3,
        }
    )
    total.add_row({"impressions": "1000", "clicks": "50", "costMicros": "25000000"})
    total.add_row(None)
    assert total.rows == 3
    observed = total.observed("EUR")
    assert observed.cost.amount == "50"
    assert observed.cost.currency == "EUR"
    assert observed.impressions == 2000
    calc = total.calculated()
    assert calc.ctr == 0.05
    assert calc.average_cpc == 0.5
    assert calc.cpm == 25.0
    assert calc.conversion_rate == 0.02
    assert calc.cost_per_conversion == 25.0
    assert calc.roas == 2.01


def test_zero_denominators_give_none() -> None:
    calc = MetricSum().calculated()
    assert set(calc.model_dump().values()) == {None}


def test_bad_metric_values_count_as_zero() -> None:
    total = MetricSum().add_row({"conversions": "n/a", "conversionsValue": True, "clicks": "x"})
    assert total.conversions == 0
    assert total.conversions_value == 0
    assert total.clicks == 0
    assert MetricSum().add(total).rows == 1


def test_ratio_and_change() -> None:
    assert ratio(1, 3) == 0.333333
    assert ratio(1, 0) is None
    assert change(110, 100) == {"absolute": 10, "relative": 0.1}
    assert change(5, 0) == {"absolute": 5, "relative": None}
    assert change(None, 3) == {"absolute": None, "relative": None}
