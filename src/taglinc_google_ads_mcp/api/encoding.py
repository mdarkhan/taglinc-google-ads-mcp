"""JSON helpers for the Google Ads REST interface.

The REST interface uses the protobuf JSON mapping: field names in lowerCamelCase, int64
values (IDs, ``*_micros``) as strings, enums as their names, and an ``updateMask`` as one
comma-separated string of lowerCamelCase field paths. Money is in micros (1,000,000 per
currency unit) in the account's currency.
"""

from __future__ import annotations

import re
from decimal import ROUND_HALF_EVEN, Decimal, InvalidOperation
from typing import Any, Final

from pydantic import BaseModel

from taglinc_google_ads_mcp.api.errors import AdsErrorDetail, google_ads_failure

MICROS_PER_UNIT: Final = 1_000_000
_OPERATION_PATH: Final = re.compile(r"^operations\[(\d+)\]")


def to_camel(name: str) -> str:
    """``cpc_bid_micros`` → ``cpcBidMicros`` (dotted paths are converted per segment)."""
    return ".".join(
        part.split("_")[0] + "".join(w[:1].upper() + w[1:] for w in part.split("_")[1:])
        for part in name.split(".")
    )


def as_int(value: Any) -> int | None:
    """int64 values arrive as strings; return an int, or None if missing or not a number."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return value
    try:
        return int(str(value))
    except ValueError:
        return None


def micros_to_decimal(micros: Any) -> Decimal | None:
    value = as_int(micros)
    return None if value is None else Decimal(value) / MICROS_PER_UNIT


def decimal_to_micros(amount: Decimal | str | int | float) -> int:
    """Currency units → micros, exact (``"12.34"`` → 12_340_000). Rejects NaN/negative."""
    try:
        value = Decimal(str(amount))
    except InvalidOperation:
        raise ValueError(f"Not an amount: {amount!r}") from None
    if not value.is_finite() or value < 0:
        raise ValueError(f"Not a valid amount: {amount!r}")
    micros = (value * MICROS_PER_UNIT).quantize(Decimal(1), rounding=ROUND_HALF_EVEN)
    return int(micros)


class Money(BaseModel):
    """An observed money value: exact micros from Google plus a decimal amount."""

    amount_micros: int
    amount: str  # exact decimal string, e.g. "12.5"
    currency: str | None = None


def money(micros: Any, currency: str | None) -> Money | None:
    value = as_int(micros)
    if value is None:
        return None
    amount = Decimal(value) / MICROS_PER_UNIT
    text = format(amount.normalize(), "f") if amount else "0"
    return Money(amount_micros=value, amount=text, currency=currency)


def update_mask(resource: dict[str, Any]) -> str:
    """Comma-separated lowerCamelCase paths of the leaf fields set in ``resource``.

    ``resourceName`` identifies the object and is not part of the mask. Nested messages are
    walked; lists and scalars are leaves.
    """
    paths: list[str] = []

    def walk(prefix: str, value: dict[str, Any]) -> None:
        for key, item in value.items():
            if not prefix and key == "resourceName":
                continue
            path = f"{prefix}.{key}" if prefix else key
            if isinstance(item, dict) and item:
                walk(path, item)
            else:
                paths.append(path)

    walk("", resource)
    if not paths:
        raise ValueError("An update needs at least one field to change.")
    return ",".join(sorted(paths))


class OperationError(BaseModel):
    """One failed operation in a partial-failure mutate."""

    operation_index: int | None
    error: AdsErrorDetail


def partial_failures(response: dict[str, Any]) -> list[OperationError]:
    """Failed operations from a mutate response sent with ``partialFailure: true``.

    Google returns a ``partialFailureError`` status whose ``details`` hold one
    GoogleAdsFailure; ``location.fieldPathElements[0]`` names ``operations`` and the index
    of the failed operation. The REST field name is not shown in Google's REST docs; it
    follows the protobuf JSON mapping of ``partial_failure_error``; checked against the real
    API in a test account (ADS-11), also with ``validateOnly``.
    """
    status = response.get("partialFailureError")
    if not isinstance(status, dict) or not status:
        return []
    details, _ = google_ads_failure({"error": status})
    found: list[OperationError] = []
    for detail in details:
        match = _OPERATION_PATH.match(detail.field_path or "")
        found.append(
            OperationError(operation_index=int(match.group(1)) if match else None, error=detail)
        )
    return found
