"""JSON helpers: camelCase, int64 strings, micros, update masks, partial failures."""

from __future__ import annotations

from decimal import Decimal

import pytest

from taglinc_google_ads_mcp.api.encoding import (
    as_int,
    decimal_to_micros,
    micros_to_decimal,
    money,
    partial_failures,
    to_camel,
    update_mask,
)

FAILURE_TYPE = "type.googleapis.com/google.ads.googleads.v26.errors.GoogleAdsFailure"


@pytest.mark.parametrize(
    ("snake", "camel"),
    [
        ("cpc_bid_micros", "cpcBidMicros"),
        (
            "campaign.network_settings.target_search_network",
            "campaign.networkSettings.targetSearchNetwork",
        ),
        ("name", "name"),
    ],
)
def test_to_camel(snake: str, camel: str) -> None:
    assert to_camel(snake) == camel


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("12", 12), (7, 7), ("-3", -3), (None, None), ("x", None), (True, None)],
)
def test_as_int(raw: object, expected: int | None) -> None:
    assert as_int(raw) == expected


def test_micros_round_trip() -> None:
    assert micros_to_decimal("12340000") == Decimal("12.34")
    assert micros_to_decimal(None) is None
    assert decimal_to_micros("12.34") == 12_340_000
    assert decimal_to_micros(Decimal("0.0000005")) == 0  # half-even rounding
    assert decimal_to_micros(5) == 5_000_000


@pytest.mark.parametrize("bad", ["-1", "NaN", "Infinity", "abc"])
def test_decimal_to_micros_rejects(bad: str) -> None:
    with pytest.raises(ValueError):
        decimal_to_micros(bad)


def test_money() -> None:
    value = money("12500000", "EUR")
    assert value is not None
    assert value.model_dump() == {"amount_micros": 12_500_000, "amount": "12.5", "currency": "EUR"}
    zero = money("0", "USD")
    assert zero is not None and zero.amount == "0"
    big = money("1000000000000", "JPY")
    assert big is not None and big.amount == "1000000"
    assert money(None, "USD") is None


def test_update_mask_lists_leaf_paths() -> None:
    resource = {
        "resourceName": "customers/1/campaigns/2",
        "name": "New",
        "networkSettings": {"targetSearchNetwork": True, "targetContentNetwork": False},
        "finalUrlSuffix": "",
        "labels": ["a"],
        "manualCpc": {},
    }
    assert update_mask(resource) == (
        "finalUrlSuffix,labels,manualCpc,name,"
        "networkSettings.targetContentNetwork,networkSettings.targetSearchNetwork"
    )


def test_update_mask_needs_a_field() -> None:
    with pytest.raises(ValueError):
        update_mask({"resourceName": "customers/1/campaigns/2"})


def test_partial_failures_with_operation_index() -> None:
    response = {
        "results": [{"resourceName": "customers/1/adGroups/5"}, {}],
        "partialFailureError": {
            "code": 3,
            "message": "Multiple errors",
            "details": [
                {
                    "@type": FAILURE_TYPE,
                    "errors": [
                        {
                            "errorCode": {"adGroupError": "DUPLICATE_ADGROUP_NAME"},
                            "message": "Duplicate name",
                            "location": {
                                "fieldPathElements": [
                                    {"fieldName": "operations", "index": 1},
                                    {"fieldName": "create"},
                                    {"fieldName": "name"},
                                ]
                            },
                        },
                        {"errorCode": {"requestError": "UNKNOWN"}, "message": "No location"},
                    ],
                }
            ],
        },
    }
    failures = partial_failures(response)
    assert [f.operation_index for f in failures] == [1, None]
    assert failures[0].error.code == "adGroupError.DUPLICATE_ADGROUP_NAME"
    assert failures[0].error.field_path == "operations[1].create.name"


def test_no_partial_failure() -> None:
    assert partial_failures({"results": []}) == []
    assert partial_failures({"partialFailureError": {}}) == []
