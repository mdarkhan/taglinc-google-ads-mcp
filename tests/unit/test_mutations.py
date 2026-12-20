"""Mutation builders, preview numbers and the demo's mutate behaviour."""

from __future__ import annotations

from decimal import Decimal
from typing import Any

import pytest
from pydantic import ValidationError

from taglinc_google_ads_mcp.api.encoding import partial_failures
from taglinc_google_ads_mcp.demo import DEMO_CUSTOMER_IDS, DEMO_MANAGER_ID
from taglinc_google_ads_mcp.demo.data import demo_accounts
from taglinc_google_ads_mcp.demo.mutate import run_mutate
from taglinc_google_ads_mcp.services import mutations as M
from taglinc_google_ads_mcp.tools.write_tools import blocked_by_negative

SHOES = DEMO_CUSTOMER_IDS[0]


# ---- builders ---------------------------------------------------------------------------
def test_resource_names() -> None:
    assert M.resource("1234567890", "adGroupCriteria", 2, "3") == (
        "customers/1234567890/adGroupCriteria/2~3"
    )
    with pytest.raises(M.InputError):
        M.resource("1234567890", "campaigns", "1 OR 1")


@pytest.mark.parametrize("amount", ["0", "-1", "NaN", "10000001"])
def test_amount_bounds(amount: str) -> None:
    with pytest.raises((M.InputError, ArithmeticError)):
        M.amount_micros(Decimal(amount))


def test_amount_and_names() -> None:
    assert M.amount_micros("25.5") == 25_500_000
    assert M.check_name("  Spring  ") == "Spring"
    with pytest.raises(M.InputError):
        M.check_name("a\nb")


def test_campaign_body_bidding_and_networks() -> None:
    body = M.campaign_body(
        name="X",
        budget_resource="customers/1/campaignBudgets/2",
        bidding="MAXIMIZE_CONVERSIONS",
        search_partners=True,
        display_network=False,
    )
    assert body["status"] == "PAUSED"
    assert body["maximizeConversions"] == {}
    assert body["networkSettings"]["targetSearchNetwork"] is True
    manual = M.campaign_body(
        name="X", budget_resource="r", bidding="MANUAL_CPC", search_partners=False,
        display_network=False,
    )  # fmt: skip
    assert manual["manualCpc"] == {}


def test_update_and_remove_ops() -> None:
    op = M.update({"resourceName": "customers/1/campaigns/2", "status": "PAUSED"})
    assert op == {
        "update": {"resourceName": "customers/1/campaigns/2", "status": "PAUSED"},
        "updateMask": "status",
    }
    assert M.remove("customers/1/campaigns/2") == {"remove": "customers/1/campaigns/2"}


def test_keyword_inputs_and_bodies() -> None:
    kw = M.KeywordInput(text="  running   shoes ", match_type="EXACT", cpc_bid=Decimal("1.5"))
    assert kw.text == "running shoes"
    body = M.keyword_body("customers/1/adGroups/2", kw, negative=False)
    assert body["cpcBidMicros"] == "1500000"
    neg = M.keyword_body(
        "customers/1/adGroups/2", M.NegativeKeywordInput(text="free"), negative=True
    )
    assert neg["negative"] is True and "cpcBidMicros" not in neg
    with pytest.raises(ValidationError):
        M.KeywordInput(text="   ")
    with pytest.raises(ValidationError):
        M.NegativeKeywordInput(text=" ".join(["w"] * 11))


def test_budget_change_numbers() -> None:
    change = M.budget_change("40000000", 50_000_000, "EUR")
    assert change["change_percent"] == 25.0
    assert change["estimated_monthly_change"]["amount"] == "304"
    assert change["is_increase"] is True
    assert change["is_large_increase"] is False
    big = M.budget_change("10000000", 16_000_000, "EUR")
    assert big["is_large_increase"] is True
    new = M.budget_change(None, 5_000_000, "EUR")
    assert new["change_percent"] is None
    cut = M.budget_change("10000000", 5_000_000, "EUR")
    assert cut["estimated_monthly_change"]["amount"] == "-152"


def test_duplicates_are_case_insensitive_and_match_type_aware() -> None:
    wanted = [M.KeywordInput(text="Shoes", match_type="BROAD"), M.KeywordInput(text="shoes")]
    existing = [{"text": "shoes", "match_type": "BROAD"}]
    assert [(d.text, d.match_type) for d in M.duplicates(wanted, existing)] == [("Shoes", "BROAD")]


@pytest.mark.parametrize(
    ("negative", "match", "positive", "blocked"),
    [
        ("shoes", "BROAD", "running shoes", True),
        ("trail shoes", "BROAD", "shoes for trail", True),
        ("trail shoes", "PHRASE", "shoes for trail", False),
        ("running shoes", "PHRASE", "best running shoes", True),
        ("running shoes", "EXACT", "best running shoes", False),
        ("running shoes", "EXACT", "Running Shoes", True),
    ],
)
def test_negative_blocking(negative: str, match: Any, positive: str, blocked: bool) -> None:
    assert (
        blocked_by_negative(M.NegativeKeywordInput(text=negative, match_type=match), positive)
        is blocked
    )


# ---- demo mutate ------------------------------------------------------------------------
def accounts() -> Any:
    return demo_accounts(DEMO_MANAGER_ID, DEMO_CUSTOMER_IDS)


def keyword_op(text: str, group: str = "2021") -> dict[str, Any]:
    return {
        "create": {
            "adGroup": f"customers/{SHOES}/adGroups/{group}",
            "keyword": {"text": text, "matchType": "PHRASE"},
        }
    }


def test_validate_only_changes_nothing() -> None:
    acc = accounts()[SHOES]
    before = len(acc.keywords)
    status, body = run_mutate(
        acc, "adGroupCriteria", {"operations": [keyword_op("new")], "validateOnly": True}
    )
    assert (status, body) == (200, {})
    assert len(acc.keywords) == before


def test_errors_without_partial_failure_reject_everything() -> None:
    acc = accounts()[SHOES]
    before = len(acc.keywords)
    status, body = run_mutate(
        acc, "adGroupCriteria", {"operations": [keyword_op("ok"), keyword_op("x" * 81)]}
    )
    assert status == 400
    error = body["error"]["details"][0]["errors"][0]
    assert error["errorCode"] == {"criterionError": "KEYWORD_TEXT_TOO_LONG"}
    assert error["location"]["fieldPathElements"][0] == {"fieldName": "operations", "index": 1}
    assert len(acc.keywords) == before


def test_partial_failure_applies_the_valid_operations() -> None:
    acc = accounts()[SHOES]
    status, body = run_mutate(
        acc,
        "adGroupCriteria",
        {"operations": [keyword_op("ok"), keyword_op("x" * 81)], "partialFailure": True},
    )
    assert status == 200
    assert body["results"][0]["resourceName"].startswith(f"customers/{SHOES}/adGroupCriteria/")
    assert body["results"][1] == {}
    failures = partial_failures(body)
    assert [f.operation_index for f in failures] == [1]
    assert any(k["text"] == "ok" for k in acc.keywords)


@pytest.mark.parametrize(
    ("service", "op", "code"),
    [
        ("campaigns", {"remove": "customers/1/campaigns/101"}, "INVALID_RESOURCE_NAME"),
        ("campaigns", {"remove": f"customers/{SHOES}/campaigns/999"}, "RESOURCE_NOT_FOUND"),
        (
            "campaignBudgets",
            {"create": {"name": "x", "amountMicros": "12345"}},
            "NON_MULTIPLE_OF_MINIMUM_CURRENCY_UNIT",
        ),
        (
            "campaignBudgets",
            {"create": {"name": "Brand budget", "amountMicros": "10000"}},
            "DUPLICATE_NAME",
        ),
        ("campaignBudgets", {"remove": "x"}, "UNSUPPORTED"),
        (
            "campaigns",
            {"create": {"name": "N", "campaignBudget": f"customers/{SHOES}/campaignBudgets/5001"}},
            "REQUIRED",
        ),
        (
            "adGroups",
            {"create": {"name": "Brand - Exact", "campaign": f"customers/{SHOES}/campaigns/101"}},
            "DUPLICATE_ADGROUP_NAME",
        ),
        (
            "campaignCriteria",
            {
                "create": {
                    "campaign": f"customers/{SHOES}/campaigns/101",
                    "keyword": {"text": "a", "matchType": "BROAD"},
                }
            },
            "UNSUPPORTED",
        ),
        (
            "campaignCriteria",
            {"remove": f"customers/{SHOES}/campaignCriteria/102~1"},
            "RESOURCE_NOT_FOUND",
        ),
        ("adGroupAds", {"create": {}}, "UNSUPPORTED"),
    ],
)
def test_demo_mutate_errors(service: str, op: dict[str, Any], code: str) -> None:
    status, body = run_mutate(accounts()[SHOES], service, {"operations": [op]})
    assert status == 400
    assert code in str(body["error"]["details"][0]["errors"][0]["errorCode"])


def test_unknown_service_and_removed_items() -> None:
    acc = accounts()[SHOES]
    assert run_mutate(acc, "videos", {"operations": []})[0] == 404
    rn = f"customers/{SHOES}/adGroups/2051"
    assert run_mutate(acc, "adGroups", {"operations": [{"remove": rn}]})[0] == 200
    status, _ = run_mutate(
        acc, "adGroups", {"operations": [{"update": {"resourceName": rn, "name": "x"}}]}
    )
    assert status == 400
    ad = f"customers/{SHOES}/adGroupAds/2021~3021"
    assert run_mutate(acc, "adGroupAds", {"operations": [{"remove": ad}]})[0] == 200
