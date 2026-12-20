"""Date ranges: GAQL DURING literals or explicit dates, resolved in the account's time zone.

Google evaluates ``DURING LAST_30_DAYS`` in the Google Ads account's time zone; to compare
periods or describe a report we resolve the same literal ourselves with the same rules.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Final
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from taglinc_google_ads_mcp.services import gaql

MAX_SPAN_DAYS: Final = 3 * 366


class DateRangeError(ValueError):
    """The date range is invalid. The message says why."""


@dataclass(frozen=True)
class DateRange:
    start: date
    end: date
    literal: str | None = None  # the DURING literal, when one was used

    @property
    def days(self) -> int:
        return (self.end - self.start).days + 1

    def condition(self) -> str:
        """The GAQL condition on ``segments.date`` for this range."""
        if self.literal:
            return gaql.during("segments.date", self.literal)
        return gaql.between_dates("segments.date", self.start, self.end)

    def previous(self) -> DateRange:
        """The period of the same length right before this one."""
        end = self.start - timedelta(days=1)
        return DateRange(start=end - timedelta(days=self.days - 1), end=end)

    def describe(self) -> str:
        text = f"{self.start.isoformat()} to {self.end.isoformat()}"
        return f"{self.literal} ({text})" if self.literal else text


def today_in(time_zone: str | None) -> date:
    try:
        tz = ZoneInfo(time_zone) if time_zone else None
    except (ZoneInfoNotFoundError, ValueError):
        tz = None
    return datetime.now(tz).date()


def resolve_literal(literal: str, today: date) -> tuple[date, date]:  # noqa: PLR0911
    """Start and end dates of a GAQL DURING literal, as Google defines them."""
    yesterday = today - timedelta(days=1)
    if literal == "TODAY":
        return today, today
    if literal == "YESTERDAY":
        return yesterday, yesterday
    if literal in ("LAST_7_DAYS", "LAST_14_DAYS", "LAST_30_DAYS"):
        days = int(literal.split("_")[1])
        return today - timedelta(days=days), yesterday
    monday = today - timedelta(days=today.weekday())
    sunday = today - timedelta(days=(today.weekday() + 1) % 7)
    if literal == "THIS_WEEK_MON_TODAY":
        return monday, today
    if literal == "THIS_WEEK_SUN_TODAY":
        return sunday, today
    if literal == "LAST_WEEK_MON_SUN":
        return monday - timedelta(days=7), monday - timedelta(days=1)
    if literal == "LAST_WEEK_SUN_SAT":
        return sunday - timedelta(days=7), sunday - timedelta(days=1)
    if literal == "LAST_BUSINESS_WEEK":
        return monday - timedelta(days=7), monday - timedelta(days=3)
    first_this_month = today.replace(day=1)
    if literal == "THIS_MONTH":
        return first_this_month, today
    if literal == "LAST_MONTH":
        last_month_end = first_this_month - timedelta(days=1)
        return last_month_end.replace(day=1), last_month_end
    raise DateRangeError(f"Unknown date range {literal!r}.")


def make_range(
    date_range: str | None,
    start_date: date | None,
    end_date: date | None,
    *,
    today: date,
    default: str = "LAST_30_DAYS",
) -> DateRange:
    """A range from either a DURING literal or explicit start and end dates."""
    if start_date or end_date:
        if not (start_date and end_date):
            raise DateRangeError("Give both start_date and end_date, or neither.")
        if date_range:
            raise DateRangeError("Give either date_range or start_date/end_date, not both.")
        if end_date < start_date:
            raise DateRangeError("end_date is before start_date.")
        if (end_date - start_date).days + 1 > MAX_SPAN_DAYS:
            raise DateRangeError(f"Ranges can span at most {MAX_SPAN_DAYS} days.")
        if end_date > today:
            raise DateRangeError("end_date is in the future.")
        return DateRange(start=start_date, end=end_date)
    literal = date_range or default
    if literal not in gaql.DATE_RANGES:
        raise DateRangeError(
            f"Unknown date_range {literal!r}. Use one of: {', '.join(sorted(gaql.DATE_RANGES))}, "
            "or start_date and end_date."
        )
    start, end = resolve_literal(literal, today)
    return DateRange(start=start, end=end, literal=literal)
