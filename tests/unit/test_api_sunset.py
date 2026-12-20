"""scripts/check_api_sunset.py: parsing Google's sunset table and the 90-day warning."""

from __future__ import annotations

import datetime as dt
import importlib.util
from pathlib import Path
from types import ModuleType

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts/check_api_sunset.py"


@pytest.fixture(scope="module")
def sunset() -> ModuleType:
    spec = importlib.util.spec_from_file_location("check_api_sunset", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# Shape of the real table (2026-12-20): a "(Latest)" marker, minors, planned versions with "*",
# and a later client-library table that also starts rows with "v26".
PAGE = """
<table><tr><th>API version</th><th>Release date</th><th>Sunset date</th></tr>
<tr><td>v25</td><td>July 22, 2026</td><td>August 2027</td></tr>
<tr><td><a href="#">v26</a> (Latest)</td><td>October 14, 2026</td><td>November 2027</td></tr>
<tr><td>v26.1</td><td>October 28, 2026</td><td>November 2027</td></tr>
<tr><td>v27*</td><td>January 2027</td><td>February 2028</td></tr></table>
<table><tr><td>v26</td><td>Min: 48.0.0 Max: -</td></tr></table>
"""


def test_parses_majors_latest_and_skips_other_tables(sunset: ModuleType) -> None:
    found, latest = sunset.parse_sunsets(PAGE)
    assert found == {
        "v25": dt.date(2027, 8, 1),
        "v26": dt.date(2027, 11, 1),
        "v27": dt.date(2028, 2, 1),
    }
    assert latest == "v26"


def test_pinned_version_matches_the_client(sunset: ModuleType) -> None:
    assert sunset.pinned_version('API_VERSION: Final = "v26"\n') == "v26"
    assert sunset.pinned_version(sunset.CLIENT_FILE.read_text()).startswith("v")
    with pytest.raises(ValueError):
        sunset.pinned_version("nothing here")


def test_verdict_warns_within_90_days_or_when_missing(sunset: ModuleType) -> None:
    found, latest = sunset.parse_sunsets(PAGE)
    ok, message = sunset.verdict("v26", found, latest, dt.date(2026, 12, 20))
    assert ok == 0 and "November 2027" in message
    soon, message = sunset.verdict("v26", found, latest, dt.date(2027, 9, 1))
    assert soon == 1 and "Upgrade API_VERSION" in message
    gone, message = sunset.verdict("v22", found, latest, dt.date(2026, 12, 20))
    assert gone == 1 and "no longer listed" in message
    assert sunset.verdict("v26", {}, None, dt.date(2026, 12, 20))[0] == 2
