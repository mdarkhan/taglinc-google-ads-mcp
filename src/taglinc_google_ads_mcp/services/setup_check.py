"""Online setup check for `doctor --online`: can this login reach Google Ads?

It answers the questions users get stuck on: is the API enabled, which accounts can this
Google account open, does the Manager account (login-customer-id) work, and is the default
account a test or a production account (Test access only reaches test accounts).
"""

from __future__ import annotations

from typing import Any, Final, Literal

from pydantic import BaseModel

from taglinc_google_ads_mcp.api import AdsApiError, AdsClient

CUSTOMER_QUERY: Final = (
    "SELECT customer.id, customer.currency_code, customer.time_zone, customer.manager, "
    "customer.test_account FROM customer LIMIT 1"
)
Level = Literal["ok", "warning", "error"]


class CheckLine(BaseModel):
    """One line of the online check. Contains IDs and flags, never secrets."""

    level: Level
    label: str
    text: str
    hint: str | None = None


class CustomerFacts(BaseModel):
    customer_id: str
    currency_code: str | None = None
    time_zone: str | None = None
    manager: bool | None = None
    test_account: bool | None = None

    def describe(self) -> str:
        if self.test_account is None:
            kind = "account type unknown"
        else:
            kind = "test account" if self.test_account else "production account"
        parts = [self.customer_id, kind]
        if self.manager:
            parts.append("Manager")
        parts.extend(p for p in (self.currency_code, self.time_zone) if p)
        return ", ".join(parts)


def _bool(value: Any) -> bool | None:
    return value if isinstance(value, bool) else None


def customer_facts(
    client: AdsClient, customer_id: str, *, login_customer_id: str | None = None
) -> CustomerFacts:
    """Currency, time zone and manager/test flags of one account (one small request)."""
    data = client.search(customer_id, CUSTOMER_QUERY, login_customer_id=login_customer_id)
    rows = data.get("results") or []
    row: dict[str, Any] = rows[0].get("customer", {}) if rows else {}
    return CustomerFacts(
        customer_id=customer_id,
        currency_code=row.get("currencyCode"),
        time_zone=row.get("timeZone"),
        manager=_bool(row.get("manager")),
        test_account=_bool(row.get("testAccount")),
    )


def _error_line(label: str, error: AdsApiError) -> CheckLine:
    return CheckLine(level="error", label=label, text=f"FAILED: {error}", hint=error.hint)


def run_online_check(
    client: AdsClient,
    *,
    default_customer_id: str | None,
    login_customer_id: str | None,
) -> list[CheckLine]:
    try:
        accessible = client.list_accessible_customers()
    except AdsApiError as exc:
        return [_error_line("google ads", exc)]
    lines: list[CheckLine] = []
    if accessible:
        lines.append(
            CheckLine(
                level="ok",
                label="google ads",
                text=f"API reachable; {len(accessible)} account(s) directly accessible",
            )
        )
    else:
        lines.append(
            CheckLine(
                level="warning",
                label="google ads",
                text="API reachable, but this Google account can open no Google Ads account",
                hint="Log in with a Google account that has access to Google Ads.",
            )
        )

    if login_customer_id and login_customer_id not in accessible:
        lines.append(
            CheckLine(
                level="warning",
                label="login cust.",
                text=f"{login_customer_id} is not directly accessible to this Google account",
                hint="TAGLINC_GOOGLE_ADS_LOGIN_CUSTOMER_ID must be a Manager account that "
                "this Google account can open.",
            )
        )

    probe = default_customer_id or login_customer_id
    if probe is None:
        return lines
    try:
        facts = customer_facts(client, probe)
    except AdsApiError as exc:
        lines.append(_error_line("account", exc))
        return lines
    lines.append(CheckLine(level="ok", label="account", text=facts.describe()))
    return lines
