"""Normalize Google Ads API failures into one structured, secret-free error type.

Google Ads puts its own error codes in ``error.details[]`` as a ``GoogleAdsFailure``
(``errors[].errorCode`` such as ``{"authorizationError": "USER_PERMISSION_DENIED"}``, plus
``requestId``). Known codes get a specific kind and hint; everything else is mapped by HTTP
status and Google's standard error body.
"""

from __future__ import annotations

import re
from typing import Any, Final, Literal

import google.auth.exceptions as auth_exc
import httpx
from pydantic import BaseModel

from taglinc_google_ads_mcp._logging import redact
from taglinc_google_ads_mcp.auth.google_creds import explain_refresh_error
from taglinc_google_ads_mcp.auth.manager import LOGIN_HINT, NotAuthenticatedError

ErrorKind = Literal[
    "not_authenticated",
    "auth",
    "permission",
    "api_disabled",
    "not_found",
    "invalid_argument",
    "conflict",
    "quota_exhausted",
    "rate_limited",
    "unavailable",
    "timeout",
    "internal",
]

MAX_MESSAGE_CHARS: Final = 600

_API_DISABLED_RE: Final = re.compile(
    r"has not been used in project|is disabled|SERVICE_DISABLED|accessNotConfigured",
    re.IGNORECASE,
)
_QUOTA_RE: Final = re.compile(r"quota|rate ?limit", re.IGNORECASE)
_DAILY_RE: Final = re.compile(r"per day|daily", re.IGNORECASE)
_RATE_REASONS: Final = frozenset(
    {"rateLimitExceeded", "userRateLimitExceeded", "RATE_LIMIT_EXCEEDED", "RESOURCE_EXHAUSTED"}
)
_QUOTA_REASONS: Final = frozenset({"quotaExceeded", "dailyLimitExceeded"})

_RETRYABLE: Final = frozenset({"rate_limited", "unavailable", "timeout"})

QUOTA_HINT: Final = (
    "Google Ads limits requests per customer and per Google Cloud project, and the "
    "project's access level caps operations per day (Test and Basic: 15,000; Explorer: "
    "2,880 on production accounts). Wait a minute and retry, or ask for a smaller report."
)
ACCESS_HINT: Final = (
    "Check that the Google account you connected can open this Google Ads account, that "
    "login_customer_id is the Manager account above it (if you go through one), and that "
    "your Google Cloud project's Google Ads API access level allows it: Test access only "
    "reaches test accounts."
)


TEST_ACCESS_HINT: Final = (
    "Your Google Cloud project's Google Ads API access level only reaches test accounts. "
    "Apply for Explorer (or Basic/Standard) access on the Google Ads API page of your Cloud "
    "project (APIs & Services). If you were upgraded recently, Google has reported that "
    "newly upgraded projects can still be refused for a while; wait and retry, and check "
    "that the project shown there is the one that owns your OAuth client."
)
AUTHORIZATION_HINT: Final = (
    "Google refused this request for your Google Cloud project. Check the project's Google "
    "Ads API access level (Test only reaches test accounts) and that the OAuth client you "
    "logged in with belongs to that project. Google has reported that recently upgraded "
    "projects can get this error for a while."
)
MANAGER_HINT: Final = (
    "The connected Google account can't open this account directly. If you manage it "
    "through a Manager (MCC) account, pass that Manager's ID as login_customer_id or set "
    "TAGLINC_GOOGLE_ADS_LOGIN_CUSTOMER_ID."
)
_CODE_RULES: Final[dict[str, tuple[ErrorKind, str]]] = {
    "authorizationError.CLOUD_PROJECT_NOT_APPROVED_FOR_PRODUCTION": (
        "permission",
        TEST_ACCESS_HINT,
    ),
    "authorizationError.DEVELOPER_TOKEN_NOT_APPROVED": ("permission", TEST_ACCESS_HINT),
    "authorizationError.AUTHORIZATION_ERROR": ("permission", AUTHORIZATION_HINT),
    "authorizationError.USER_PERMISSION_DENIED": ("permission", MANAGER_HINT),
    "authorizationError.INVALID_LOGIN_CUSTOMER_ID_SERVING_CUSTOMER_ID_COMBINATION": (
        "permission",
        "login_customer_id must be a Manager account that manages this account. "
        "ads_list_accessible_customers shows the accounts you can open.",
    ),
    "authorizationError.CUSTOMER_NOT_ENABLED": (
        "permission",
        "This Google Ads account isn't enabled yet or was deactivated, so the API can't "
        "open it. Finish its setup in the Google Ads UI.",
    ),
    "authorizationError.ACTION_NOT_PERMITTED": (
        "permission",
        "Your Google Ads user role doesn't allow this action. Ask an admin for a role that "
        "allows it (e.g. Standard instead of Read only).",
    ),
    "authorizationError.ACTION_NOT_PERMITTED_FOR_SUSPENDED_ACCOUNT": (
        "permission",
        "This Google Ads account is suspended; changes aren't possible.",
    ),
    "authorizationError.MISSING_TOS": (
        "permission",
        "Accept the Google Ads API terms of service for your Cloud project at "
        "https://console.cloud.google.com/google/ads-apis/overview.",
    ),
    "authorizationError.PROJECT_DISABLED": (
        "api_disabled",
        "Your Google Cloud project can't use the Google Ads API. Enable the API in Google "
        "Cloud Console (APIs & Services → Library) and check the project's status.",
    ),
    "authenticationError.NOT_ADS_USER": (
        "auth",
        "The Google account you logged in with has no Google Ads access. Log in with an "
        "account that can open Google Ads: `taglinc-google-ads-mcp auth login`.",
    ),
    "authenticationError.CUSTOMER_NOT_FOUND": (
        "not_found",
        "No Google Ads account has this ID. Check the 10-digit customer ID.",
    ),
    "authenticationError.TWO_STEP_VERIFICATION_NOT_ENROLLED": (
        "auth",
        "An admin of this Google Ads account requires 2-Step Verification. Turn it on for "
        "your Google account, then log in again.",
    ),
    "authenticationError.ADVANCED_PROTECTION_NOT_ENROLLED": (
        "auth",
        "An admin of this Google Ads account requires Advanced Protection for your Google account.",
    ),
    "quotaError.RESOURCE_TEMPORARILY_EXHAUSTED": ("rate_limited", QUOTA_HINT),
    "quotaError.RESOURCE_EXHAUSTED": ("quota_exhausted", QUOTA_HINT),
    "quotaError.EXCESSIVE_SHORT_TERM_QUERY_RESOURCE_CONSUMPTION": ("rate_limited", QUOTA_HINT),
    "quotaError.EXCESSIVE_LONG_TERM_QUERY_RESOURCE_CONSUMPTION": ("quota_exhausted", QUOTA_HINT),
    "internalError.TRANSIENT_ERROR": ("unavailable", "A temporary Google error. Retry shortly."),
    "internalError.INTERNAL_ERROR": ("unavailable", "A temporary Google error. Retry shortly."),
}
MAX_DETAILS: Final = 20


class AdsErrorDetail(BaseModel):
    """One Google Ads error from a GoogleAdsFailure."""

    code: str  # e.g. "authorizationError.USER_PERMISSION_DENIED"
    message: str = ""
    field_path: str | None = None  # e.g. "operations[0].create.name"


class ErrorInfo(BaseModel):
    """JSON-able error payload for MCP tool results."""

    kind: ErrorKind
    message: str
    retryable: bool
    http_status: int | None = None
    hint: str | None = None
    google_ads_errors: list[AdsErrorDetail] = []
    request_id: str | None = None


class AdsApiError(Exception):
    """A Google Ads API call failed. ``str()`` is safe to show to users."""

    def __init__(
        self,
        kind: ErrorKind,
        message: str,
        *,
        http_status: int | None = None,
        hint: str | None = None,
        details: list[AdsErrorDetail] | None = None,
        request_id: str | None = None,
    ) -> None:
        clean = _clean(message)
        super().__init__(clean)
        self.kind: ErrorKind = kind
        self.message = clean
        self.http_status = http_status
        self.hint = hint
        self.details = details or []
        self.request_id = request_id

    @property
    def codes(self) -> list[str]:
        return [d.code for d in self.details]

    @property
    def retryable(self) -> bool:
        return self.kind in _RETRYABLE

    def to_info(self) -> ErrorInfo:
        return ErrorInfo(
            kind=self.kind,
            message=self.message,
            retryable=self.retryable,
            http_status=self.http_status,
            hint=self.hint,
            google_ads_errors=self.details,
            request_id=self.request_id,
        )


def _clean(message: str) -> str:
    text = redact(" ".join(message.split()))
    if len(text) > MAX_MESSAGE_CHARS:
        text = text[: MAX_MESSAGE_CHARS - 1] + "…"
    return text


def map_exception(exc: BaseException) -> AdsApiError:  # noqa: PLR0911 - one return per case
    """Translate anything raised while calling the API into ``AdsApiError``."""
    if isinstance(exc, AdsApiError):
        return exc
    if isinstance(exc, NotAuthenticatedError):
        return AdsApiError("not_authenticated", str(exc), hint=LOGIN_HINT)
    if isinstance(exc, auth_exc.RefreshError):
        return AdsApiError(
            "auth", explain_refresh_error(exc), hint="Run `taglinc-google-ads-mcp doctor --online`."
        )
    if isinstance(exc, auth_exc.TransportError):
        return AdsApiError("unavailable", "Could not reach Google's authentication service.")
    if isinstance(exc, auth_exc.DefaultCredentialsError):
        return AdsApiError("not_authenticated", "No Google credentials found.", hint=LOGIN_HINT)
    if isinstance(exc, httpx.TimeoutException):
        return AdsApiError("timeout", "The request to the Google Ads API timed out.")
    if isinstance(exc, httpx.TransportError):
        return AdsApiError("unavailable", "Could not reach the Google Ads API.")
    return AdsApiError(
        "internal", f"Unexpected error calling the Google Ads API ({type(exc).__name__})."
    )


def _error_parts(body: Any) -> tuple[str, set[str]]:
    """Message and machine-readable reasons from Google's JSON error body."""
    if not isinstance(body, dict) or not isinstance(body.get("error"), dict):
        return "", set()
    err = body["error"]
    message = str(err.get("message") or "")
    reasons: set[str] = set()
    for key in ("errors", "details"):
        for item in err.get(key) or []:
            if isinstance(item, dict) and item.get("reason"):
                reasons.add(str(item["reason"]))
    if err.get("status"):
        reasons.add(str(err["status"]))
    return message, reasons


def _field_path(location: Any) -> str | None:
    elements = location.get("fieldPathElements") if isinstance(location, dict) else None
    if not isinstance(elements, list) or not elements:
        return None
    parts: list[str] = []
    for element in elements:
        if not isinstance(element, dict):
            continue
        name = str(element.get("fieldName") or "?")
        index = element.get("index")
        parts.append(f"{name}[{index}]" if isinstance(index, int) else name)
    return ".".join(parts) or None


def google_ads_failure(body: Any) -> tuple[list[AdsErrorDetail], str | None]:
    """Error codes and request ID from a GoogleAdsFailure in ``error.details``."""
    if not isinstance(body, dict) or not isinstance(body.get("error"), dict):
        return [], None
    found: list[AdsErrorDetail] = []
    request_id: str | None = None
    for item in body["error"].get("details") or []:
        if not isinstance(item, dict) or "GoogleAdsFailure" not in str(item.get("@type", "")):
            continue
        if item.get("requestId"):
            request_id = _clean(str(item["requestId"]))[:100]
        for err in item.get("errors") or []:
            if not isinstance(err, dict) or len(found) >= MAX_DETAILS:
                continue
            code_obj = err.get("errorCode")
            if isinstance(code_obj, dict) and code_obj:
                category, value = next(iter(code_obj.items()))
                code = f"{category}.{value}"
            else:
                code = "unknown"
            found.append(
                AdsErrorDetail(
                    code=_clean(code)[:120],
                    message=_clean(str(err.get("message") or ""))[:300],
                    field_path=_field_path(err.get("location")),
                )
            )
    return found, request_id


def from_response(response: httpx.Response) -> AdsApiError:
    """Map a non-2xx Google Ads API response to ``AdsApiError``."""
    status = response.status_code
    try:
        body: Any = response.json()
    except ValueError:
        body = None
    message, reasons = _error_parts(body)
    text = message or response.reason_phrase or f"HTTP {status}"
    details, request_id = google_ads_failure(body)
    if details:
        # Google's top-level message is generic; the first specific error says more.
        first = details[0]
        text = f"{first.message or text} ({first.code})"
        for detail in details:
            rule = _CODE_RULES.get(detail.code)
            if rule is not None:
                kind, hint = rule
                return AdsApiError(
                    kind,
                    text,
                    http_status=status,
                    hint=hint,
                    details=details,
                    request_id=request_id,
                )
    error = _by_status(status, text, reasons)
    error.details = details
    error.request_id = request_id
    return error


def _by_status(status: int, text: str, reasons: set[str]) -> AdsApiError:  # noqa: PLR0911
    """Fallback mapping by HTTP status and Google's standard error reasons."""
    joined = " ".join([text, *sorted(reasons)])

    if status == 401:
        return AdsApiError(
            "auth",
            f"Google rejected the credentials: {text}",
            http_status=status,
            hint="Run `taglinc-google-ads-mcp doctor --online`, then `auth login` if needed.",
        )
    if status in (403, 429):
        if _API_DISABLED_RE.search(joined):
            return AdsApiError(
                "api_disabled",
                f"The Google Ads API is not enabled for your Google Cloud project: {text}",
                http_status=status,
                hint="Enable the Google Ads API in Google Cloud Console (APIs & Services → "
                "Library), wait a few minutes, then retry.",
            )
        if status == 429 or reasons & (_RATE_REASONS | _QUOTA_REASONS) or _QUOTA_RE.search(text):
            daily = "dailyLimitExceeded" in reasons or bool(_DAILY_RE.search(text))
            return AdsApiError(
                "quota_exhausted" if daily else "rate_limited",
                f"Google Ads API limit reached: {text}",
                http_status=status,
                hint=QUOTA_HINT,
            )
        return AdsApiError(
            "permission",
            f"The connected Google account can't do this: {text}",
            http_status=status,
            hint=ACCESS_HINT,
        )
    if status == 404:
        return AdsApiError(
            "not_found",
            f"Not found: {text}",
            http_status=status,
            hint="Check the IDs. ads_list_accessible_customers shows which accounts the "
            "connected Google account can open.",
        )
    if status in (409, 412):
        return AdsApiError(
            "conflict",
            f"This item changed in Google Ads after it was read: {text}",
            http_status=status,
            hint="Read it again and make a new preview.",
        )
    if 400 <= status < 500:
        return AdsApiError("invalid_argument", text, http_status=status)
    if status >= 500:
        return AdsApiError(
            "unavailable",
            f"The Google Ads API is temporarily unavailable: {text}",
            http_status=status,
        )
    return AdsApiError("internal", text, http_status=status)
