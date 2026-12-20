"""GAQL read-only validator and builder, including property-based (fuzz) tests."""

from __future__ import annotations

from collections.abc import Callable
from datetime import date

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from taglinc_google_ads_mcp.services import gaql
from taglinc_google_ads_mcp.services.gaql import (
    DATE_RANGES,
    Gaql,
    GaqlError,
    tokenize,
    validate_readonly,
)


# ---- accepted queries ---------------------------------------------------------------
@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("SELECT campaign.id FROM campaign", "SELECT campaign.id FROM campaign"),
        (
            "select campaign.id ,campaign.name from campaign",
            "SELECT campaign.id, campaign.name FROM campaign",
        ),
        (
            "SELECT campaign.name, metrics.clicks FROM campaign "
            "WHERE segments.date DURING LAST_7_DAYS AND metrics.clicks > 10 "
            "ORDER BY metrics.clicks DESC, campaign.name LIMIT 50",
            "SELECT campaign.name, metrics.clicks FROM campaign WHERE segments.date DURING "
            "LAST_7_DAYS AND metrics.clicks > 10 ORDER BY metrics.clicks DESC, campaign.name "
            "LIMIT 50",
        ),
        (
            "SELECT ad_group.id FROM ad_group WHERE ad_group.status IN (ENABLED, PAUSED) "
            "AND ad_group.name NOT LIKE '%test%' AND ad_group.name REGEXP_MATCH \"(?i)brand\"",
            "SELECT ad_group.id FROM ad_group WHERE ad_group.status IN (ENABLED, PAUSED) AND "
            "ad_group.name NOT LIKE '%test%' AND ad_group.name REGEXP_MATCH \"(?i)brand\"",
        ),
        (
            "SELECT campaign.id FROM campaign WHERE segments.date BETWEEN '2026-11-01' AND "
            "'2026-11-30' AND campaign.labels CONTAINS ANY ('customers/1/labels/2') AND "
            "campaign.end_date IS NOT NULL AND campaign.bidding_strategy IS NULL "
            "AND campaign.status NOT IN (REMOVED) AND campaign.id != 5 AND metrics.ctr <= 0.5 "
            "AND campaign.experiment_type = BASE AND metrics.cost_micros >= -1 "
            "AND campaign.serving_status < 3 AND campaign.name LIKE 'x' "
            "AND campaign.name NOT REGEXP_MATCH 'y' AND campaign.x = TRUE",
            None,
        ),
    ],
)
def test_valid_queries_are_accepted_and_normalized(query: str, expected: str | None) -> None:
    result = validate_readonly(query)
    if expected is not None:
        assert result.query == expected
    assert validate_readonly(result.query).query == result.query  # idempotent


def test_lowercase_enum_value_is_rejected() -> None:
    with pytest.raises(GaqlError, match="Expected a value"):
        validate_readonly("SELECT campaign.id FROM campaign WHERE campaign.status = enabled")


def test_result_metadata_and_parameters() -> None:
    result = validate_readonly(
        "SELECT campaign.id, metrics.clicks FROM campaign LIMIT 10 "
        "PARAMETERS include_drafts = TRUE, omit_unselected_resource_names = false"
    )
    assert result.resource == "campaign"
    assert result.fields == ("campaign.id", "metrics.clicks")
    assert result.limit == 10
    assert result.limit_added is False
    assert result.query.endswith(
        "LIMIT 10 PARAMETERS include_drafts = true, omit_unselected_resource_names = false"
    )


def test_default_limit_is_inserted_before_parameters() -> None:
    result = validate_readonly(
        "SELECT campaign.id FROM campaign PARAMETERS include_drafts = true", default_limit=25
    )
    assert result.query == (
        "SELECT campaign.id FROM campaign LIMIT 25 PARAMETERS include_drafts = true"
    )
    assert result.limit_added is True


def test_default_limit_is_capped() -> None:
    result = validate_readonly("SELECT a.b FROM x", default_limit=99_999, max_limit=100)
    assert result.limit == 100


def test_string_literals_are_kept_exactly() -> None:
    query = "SELECT a.b FROM x WHERE a.b IN ('x , y', '( z )', 'it\\'s') AND a.c = \"q\\\"\""
    assert "'x , y', '( z )', 'it\\'s'" in validate_readonly(query).query


# ---- rejected queries ----------------------------------------------------------------
@pytest.mark.parametrize(
    ("query", "message"),
    [
        ("", "empty"),
        ("   ", "empty"),
        ("SELECT campaign.id FROM campaign; DROP x", "Unexpected ';'"),
        ("SELECT campaign.id FROM campaign -- comment", "Unexpected '-'"),
        ("SELECT campaign.id FROM campaign /* c */", "Unexpected '/'"),
        ("SELECT campaign.id FROM campaign # c", "Unexpected '#'"),
        ("SELECT campaign.id FROM campaign WHERE campaign.name = 'open", "never closed"),
        ("SELECT campaign.id", "Expected FROM"),
        ("FROM campaign", "Expected SELECT"),
        ("SELECT FROM campaign", "field name"),
        ("SELECT Campaign.Id FROM campaign", "field name"),
        ("SELECT campaign.id FROM campaign.x", "resource name"),
        ("SELECT campaign.id FROM campaign WHERE campaign.id = 1 OR campaign.id = 2", "OR"),
        ("SELECT campaign.id FROM campaign WHERE campaign.id", "missing its operator"),
        ("SELECT campaign.id FROM campaign WHERE campaign.id ~ 1", "Unexpected '~'"),
        ("SELECT campaign.id FROM campaign WHERE campaign.id SELECT", "Unknown operator"),
        ("SELECT campaign.id FROM campaign WHERE segments.date DURING LAST_90_DAYS", "DURING"),
        ("SELECT campaign.id FROM campaign WHERE campaign.name LIKE 3", "quoted string"),
        ("SELECT campaign.id FROM campaign WHERE campaign.id NOT 3", "NOT must be"),
        ("SELECT campaign.id FROM campaign WHERE campaign.x CONTAINS (1)", "ANY, ALL or NONE"),
        ("SELECT campaign.id FROM campaign WHERE campaign.x IN 1", "Expected '\\('"),
        ("SELECT campaign.id FROM campaign WHERE campaign.x IN (1", "Expected '\\)'"),
        ("SELECT campaign.id FROM campaign WHERE campaign.x IS 1", "Expected NULL"),
        ("SELECT campaign.id FROM campaign WHERE campaign.x =", "value"),
        ("SELECT campaign.id FROM campaign WHERE campaign.x = (", "Expected a value"),
        ("SELECT campaign.id FROM campaign LIMIT 0", "LIMIT must be"),
        ("SELECT campaign.id FROM campaign LIMIT 20000", "LIMIT must be"),
        ("SELECT campaign.id FROM campaign LIMIT 1.5", "whole number"),
        ("SELECT campaign.id FROM campaign LIMIT 5 LIMIT 6", "Unexpected 'LIMIT'"),
        ("SELECT campaign.id FROM campaign ORDER campaign.id", "Expected BY"),
        ("SELECT campaign.id FROM campaign PARAMETERS foo = true", "PARAMETERS allows"),
        ("SELECT campaign.id FROM campaign PARAMETERS include_drafts true", "name = true"),
        ("SELECT campaign.id FROM campaign PARAMETERS include_drafts = 1", "true or false"),
        ("SELECT change_event.change_date_time FROM change_event", "need a LIMIT"),
        ("SELECT campaign.id FROM campaign WHERE x.y = ü", "'ü'"),
    ],
)
def test_bad_queries_are_rejected(query: str, message: str) -> None:
    with pytest.raises(GaqlError, match=message):
        validate_readonly(query)


def test_too_many_fields_and_too_long() -> None:
    fields = ", ".join(f"campaign.f{i}" for i in range(gaql.MAX_SELECT_FIELDS + 1))
    with pytest.raises(GaqlError, match="at most"):
        validate_readonly(f"SELECT {fields} FROM campaign")
    with pytest.raises(GaqlError, match="longer than"):
        long_value = "x" * gaql.MAX_QUERY_CHARS
        validate_readonly(f"SELECT a.b FROM x WHERE a.b = '{long_value}'")


def test_allowed_resources() -> None:
    with pytest.raises(GaqlError, match="not allowed"):
        validate_readonly("SELECT x.y FROM customer_user_access", allowed_resources={"campaign"})


def test_change_event_with_default_limit_is_accepted() -> None:
    result = validate_readonly(
        "SELECT change_event.change_date_time FROM change_event", default_limit=100
    )
    assert result.limit == 100


def test_tokenize_classifies_keywords() -> None:
    kinds = [t.kind for t in tokenize("select a.b from x where a.b >= 'x'")]
    assert kinds == ["keyword", "name", "keyword", "name", "keyword", "name", "op", "string"]


# ---- fuzz ---------------------------------------------------------------------------
_ALPHABET = st.sampled_from(list("SELECTFROMWHEREANDLIMIT abcxyz._,()'\"=<>!;-#/*\\0123456789\n"))


@settings(max_examples=400, deadline=None)
@given(st.text(_ALPHABET, max_size=120))
def test_fuzz_random_text_never_crashes(text: str) -> None:
    try:
        result = validate_readonly(text, default_limit=100)
    except GaqlError:
        return
    assert result.query.startswith("SELECT ")
    assert validate_readonly(result.query).query == result.query


_FIELD = st.from_regex(r"[a-z]{1,8}\.[a-z][a-z_]{0,7}", fullmatch=True)


@settings(max_examples=200, deadline=None)
@given(
    fields=st.lists(_FIELD, min_size=1, max_size=5),
    text=st.text(max_size=40),
    number=st.integers(min_value=-(10**9), max_value=10**9),
)
def test_fuzz_builder_output_always_validates(fields: list[str], text: str, number: int) -> None:
    query = Gaql(
        select=fields,
        resource="campaign",
        where=[gaql.eq(fields[0], text), gaql.compare(fields[-1], ">", number)],
        order_by=[(fields[0], True)],
        limit=10,
    ).build()
    assert validate_readonly(query).query == query


# ---- builder ------------------------------------------------------------------------
def test_builder_with_all_condition_helpers() -> None:
    query = Gaql(
        select=["campaign.id", "metrics.clicks"],
        resource="campaign",
        where=[
            gaql.during("segments.date", "LAST_30_DAYS"),
            gaql.between_dates("segments.date", date(2026, 11, 1), date(2026, 11, 30)),
            gaql.enum_in("campaign.status", ["ENABLED", "PAUSED"]),
            gaql.enum_in("campaign.status", ["REMOVED"], negate=True),
            gaql.enum_eq("campaign.advertising_channel_type", "SEARCH"),
            gaql.id_in("campaign.id", [1, "2"]),
            gaql.eq("campaign.name", "Brand 'A'\n"),
            gaql.eq("campaign.x", True),
            gaql.compare("metrics.ctr", "<", 0.5),
        ],
        order_by=[("metrics.clicks", True), ("campaign.id", False)],
        limit=100,
    ).build()
    assert "segments.date DURING LAST_30_DAYS" in query
    assert "BETWEEN '2026-11-01' AND '2026-11-30'" in query
    assert "campaign.status NOT IN (REMOVED)" in query
    assert "campaign.name = 'Brand \\'A\\'\\n'" in query
    assert "campaign.x = TRUE" in query
    assert "ORDER BY metrics.clicks DESC, campaign.id ASC LIMIT 100" in query


@pytest.mark.parametrize(
    "call",
    [
        lambda: gaql.check_field("Campaign.Name"),
        lambda: gaql.check_enum("enabled"),
        lambda: gaql.enum_in("campaign.status", []),
        lambda: gaql.id_in("campaign.id", ["1 OR 1"]),
        lambda: gaql.id_in("campaign.id", []),
        lambda: gaql.during("segments.date", "LAST_90_DAYS"),
        lambda: gaql.between_dates("segments.date", date(2026, 2, 1), date(2026, 1, 1)),
        lambda: gaql.compare("metrics.clicks", "LIKE", 1),
        lambda: Gaql(select=[], resource="campaign").build(),
        lambda: Gaql(select=["campaign.id"], resource="campaign; x").build(),
    ],
)
def test_builder_rejects_bad_pieces(call: Callable[[], object]) -> None:
    with pytest.raises(GaqlError):
        call()


def test_date_ranges_match_google_grammar() -> None:
    assert len(DATE_RANGES) == 12
    assert "LAST_30_DAYS" in DATE_RANGES
