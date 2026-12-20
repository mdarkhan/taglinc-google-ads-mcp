"""Google Ads API access: rate limiting, retries, pagination and normalized errors."""

from taglinc_google_ads_mcp.api.client import (
    API_VERSION,
    AdsClient,
    RateLimiter,
    check_customer_id,
)
from taglinc_google_ads_mcp.api.errors import AdsApiError, ErrorInfo, map_exception
from taglinc_google_ads_mcp.api.pagination import Page
from taglinc_google_ads_mcp.api.retry import NO_RETRY, RetryPolicy, call_with_retry

__all__ = [
    "API_VERSION",
    "NO_RETRY",
    "AdsApiError",
    "AdsClient",
    "ErrorInfo",
    "Page",
    "RateLimiter",
    "RetryPolicy",
    "call_with_retry",
    "check_customer_id",
    "map_exception",
]
