"""Shared plumbing for tools: customer selection, threading and errors."""

from __future__ import annotations

import functools
import json
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date
from typing import Annotated, Any, Final, Literal, TypeVar

import anyio.to_thread
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import Field

from taglinc_google_ads_mcp.api import AdsApiError, AdsClient
from taglinc_google_ads_mcp.auth import AuthManager
from taglinc_google_ads_mcp.config import ConfigError, Settings, normalize_customer_id
from taglinc_google_ads_mcp.models import AccountContext, CustomerId
from taglinc_google_ads_mcp.safety import Approver, AuditLog, ConfirmationManager, DialogApprover
from taglinc_google_ads_mcp.services.dates import DateRange, DateRangeError, make_range, today_in
from taglinc_google_ads_mcp.services.gaql import GaqlError
from taglinc_google_ads_mcp.services.mutations import InputError
from taglinc_google_ads_mcp.services.setup_check import CustomerFacts, customer_facts

T = TypeVar("T")

READ_ONLY: Final = ToolAnnotations(
    read_only_hint=True,
    destructive_hint=False,
    idempotent_hint=True,
    open_world_hint=True,  # talks to the Google Ads API
)


CustomerArg = Annotated[
    CustomerId | None,
    Field(
        default=None,
        description="Google Ads account (10 digits, 123-456-7890 accepted). Defaults to "
        "TAGLINC_GOOGLE_ADS_DEFAULT_CUSTOMER_ID.",
    ),
]
LoginArg = Annotated[
    CustomerId | None,
    Field(
        default=None,
        description="Manager (MCC) account to act through, if the account is managed by one. "
        "Defaults to TAGLINC_GOOGLE_ADS_LOGIN_CUSTOMER_ID.",
    ),
]
IdArg = Annotated[int | None, Field(default=None, ge=1, description="Numeric ID filter.")]
Limit = Annotated[int, Field(default=100, ge=1, le=1000, description="Maximum items returned.")]
IncludeRemoved = Annotated[
    bool, Field(default=False, description="Also return REMOVED items (hidden by default).")
]
DateRangeLiteral = Literal[
    "TODAY",
    "YESTERDAY",
    "LAST_7_DAYS",
    "LAST_14_DAYS",
    "LAST_30_DAYS",
    "LAST_BUSINESS_WEEK",
    "LAST_MONTH",
    "LAST_WEEK_MON_SUN",
    "LAST_WEEK_SUN_SAT",
    "THIS_MONTH",
    "THIS_WEEK_MON_TODAY",
    "THIS_WEEK_SUN_TODAY",
]
DateRangeArg = Annotated[
    DateRangeLiteral | None,
    Field(
        default=None,
        description="Predefined range in the account's time zone (default LAST_30_DAYS, "
        "which ends yesterday). Or use start_date and end_date.",
    ),
]
StartDate = Annotated[date | None, Field(default=None, description="YYYY-MM-DD, inclusive.")]
EndDate = Annotated[date | None, Field(default=None, description="YYYY-MM-DD, inclusive.")]


@dataclass
class ToolContext:
    settings: Settings
    client: AdsClient
    auth: AuthManager | None = None
    confirm: ConfirmationManager = field(default_factory=ConfirmationManager)
    audit: AuditLog | None = None
    approver: Approver = field(default_factory=DialogApprover)
    _accounts: dict[tuple[str, str | None], CustomerFacts] = field(default_factory=dict)

    def login(self, login_customer_id: str | None) -> str | None:
        return login_customer_id or self.settings.login_customer_id

    def account(self, customer_id: str, login_customer_id: str | None) -> AccountContext:
        """Currency and time zone of an account (fetched once per server run). Blocking."""
        key = (customer_id, login_customer_id)
        facts = self._accounts.get(key)
        if facts is None:
            facts = customer_facts(self.client, customer_id, login_customer_id=login_customer_id)
            self._accounts[key] = facts
        return AccountContext(
            customer_id=customer_id,
            currency_code=facts.currency_code,
            time_zone=facts.time_zone,
        )

    def date_range(
        self,
        account: AccountContext,
        date_range: str | None,
        start_date: date | None,
        end_date: date | None,
    ) -> DateRange:
        return make_range(date_range, start_date, end_date, today=today_in(account.time_zone))

    def customer_id(self, customer_id: str | None) -> str:
        """Explicit customer ID, else the configured default (10 digits, no hyphens)."""
        raw = customer_id or self.settings.default_customer_id
        if not raw:
            raise AdsApiError(
                "invalid_argument",
                "No customer_id given and no default customer configured.",
                hint="Pass customer_id (10 digits, e.g. 123-456-7890; "
                "ads_list_accessible_customers shows the accounts you can open) or set "
                "TAGLINC_GOOGLE_ADS_DEFAULT_CUSTOMER_ID in your MCP client config.",
            )
        try:
            return normalize_customer_id(str(raw))
        except ConfigError as exc:
            raise AdsApiError("invalid_argument", str(exc)) from None


def tool_error(error: AdsApiError) -> ToolError:
    """A ToolError whose message is structured, secret-free JSON."""
    return ToolError(json.dumps({"error": error.to_info().model_dump()}))


def invalid(message: str) -> ToolError:
    return tool_error(AdsApiError("invalid_argument", message))


async def run_api(fn: Callable[..., T], *args: Any, **kwargs: Any) -> T:
    """Run a blocking API call in a worker thread; map failures to ToolError."""
    try:
        return await anyio.to_thread.run_sync(functools.partial(fn, *args, **kwargs))
    except AdsApiError as exc:
        raise tool_error(exc) from None
    except (GaqlError, DateRangeError, InputError) as exc:
        raise invalid(str(exc)) from None
