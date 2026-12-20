"""Check the pinned Google Ads API version against Google's published sunset dates.

Run monthly by `.github/workflows/api-sunset.yml`. Standard library only.

Exit codes: 0 = fine; 1 = the pinned version sunsets within WARN_DAYS, or the page no longer
lists it (the workflow then opens an issue); 2 = the page couldn't be read or parsed.
The page gives sunset dates as "Month YYYY"; the first day of that month is used, the
earliest the sunset could be.
"""

from __future__ import annotations

import datetime as dt
import html
import re
import sys
import urllib.request
from pathlib import Path

SUNSET_URL = "https://developers.google.com/google-ads/api/docs/sunset-dates"
CLIENT_FILE = Path(__file__).resolve().parents[1] / "src/taglinc_google_ads_mcp/api/client.py"
WARN_DAYS = 90

_ROW = re.compile(r"<tr\b.*?</tr>", re.S | re.I)
_CELL = re.compile(r"<t[dh]\b[^>]*>(.*?)</t[dh]>", re.S | re.I)
_TAG = re.compile(r"<[^>]+>")
# "v26", "v26 (Latest)" or "v30*" (planned); minors such as "v26.1" are skipped.
_MAJOR = re.compile(r"^(v\d+)\*?(\s*\(Latest\))?$")
_MONTH_YEAR = re.compile(r"^([A-Z][a-z]+)\s+(\d{4})$")


def _text(cell: str) -> str:
    return html.unescape(" ".join(_TAG.sub(" ", cell).split()))


def parse_sunsets(page: str) -> tuple[dict[str, dt.date], str | None]:
    """(major version -> first day of its sunset month, the version marked "Latest")."""
    found: dict[str, dt.date] = {}
    latest: str | None = None
    for row in _ROW.findall(page):
        cells = [_text(c) for c in _CELL.findall(row)]
        major = _MAJOR.match(cells[0]) if len(cells) >= 3 else None
        match = _MONTH_YEAR.match(cells[2]) if major else None
        if not major or not match:
            continue
        month = dt.datetime.strptime(match.group(1), "%B").month
        found.setdefault(major.group(1), dt.date(int(match.group(2)), month, 1))
        if major.group(2):
            latest = major.group(1)
    return found, latest


def pinned_version(source: str) -> str:
    match = re.search(r'^API_VERSION(?::\s*\w+(?:\[\w+\])?)?\s*=\s*"(v\d+)"', source, re.M)
    if not match:
        raise ValueError("API_VERSION not found in api/client.py")
    return match.group(1)


def verdict(
    pinned: str, sunsets: dict[str, dt.date], latest: str | None, today: dt.date
) -> tuple[int, str]:
    if not sunsets:
        return 2, "No versions found on the sunset-dates page; the page layout may have changed."
    newest = latest or max(sunsets, key=lambda v: int(v[1:]))
    if pinned not in sunsets:
        return 1, (
            f"The pinned Google Ads API version {pinned} is no longer listed on {SUNSET_URL} "
            f"(newest listed: {newest}). It may already be sunset."
        )
    days = (sunsets[pinned] - today).days
    summary = (
        f"Pinned {pinned} sunsets in {sunsets[pinned]:%B %Y} ({days} days from {today}); "
        f"latest released major: {newest}."
    )
    if days <= WARN_DAYS:
        return 1, (
            f"{summary} Upgrade API_VERSION in src/taglinc_google_ads_mcp/api/client.py, "
            "re-run the tests and the live read/write checks, and release."
        )
    return 0, summary


def main() -> int:
    try:
        with urllib.request.urlopen(SUNSET_URL, timeout=30) as response:
            page = response.read().decode("utf-8", "replace")
        pinned = pinned_version(CLIENT_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        sys.stdout.write(f"Couldn't check the sunset dates: {exc}\n")
        return 2
    sunsets, latest = parse_sunsets(page)
    code, message = verdict(pinned, sunsets, latest, dt.datetime.now(dt.UTC).date())
    sys.stdout.write(message + "\n")
    return code


if __name__ == "__main__":
    sys.exit(main())
