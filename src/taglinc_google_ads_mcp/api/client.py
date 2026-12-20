"""Google Ads API client over plain REST (httpx).

- The API version is one constant (``API_VERSION``); Google keeps each major version for
  about 12 months and ships non-breaking minor versions on the same path.
- No developer token: Google retired them on 2026-09-09. The Google Cloud project that
  owns the OAuth client decides the access level (Test, Explorer, Basic, Standard).
- ``login-customer-id`` is sent when acting through a Manager account.
- Every request passes a client-side rate limiter, so tools wait briefly instead of
  hammering Google; Google's own limits still apply.
- Successful reads are cached briefly (one minute); any change clears the cache.
- Reads retry on temporary failures. Writes never retry: a write that timed out may
  still have happened.
- An ``OperationCounter`` counts Google Ads "operations" (one per search or other request,
  one per mutate operation; further pages of a search are free) over a sliding 24 hours,
  so tools can report usage and an optional user-set cap can stop runaway agents.
"""

from __future__ import annotations

import re
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Final

import google.auth.transport.requests
import httpx
from google.auth.credentials import Credentials
from pydantic import Field

from taglinc_google_ads_mcp import __version__
from taglinc_google_ads_mcp._logging import get_logger
from taglinc_google_ads_mcp.api.encoding import OperationError, partial_failures
from taglinc_google_ads_mcp.api.errors import QUOTA_HINT, AdsApiError, from_response, map_exception
from taglinc_google_ads_mcp.api.pagination import Page
from taglinc_google_ads_mcp.api.retry import NO_RETRY, RetryPolicy, call_with_retry
from taglinc_google_ads_mcp.config import DEFAULT_REQUESTS_PER_MINUTE

API_VERSION: Final = "v26"
BASE_URL: Final = f"https://googleads.googleapis.com/{API_VERSION}/"
CACHE_TTL_S: Final = 60.0
CACHE_MAX_ENTRIES: Final = 256
MAX_WAIT_S: Final = 30.0
MAX_PAGES: Final = 10  # 10 pages of 10,000 rows
MAX_MUTATE_OPERATIONS: Final = 1_000  # Google allows 10,000; tools use far fewer
DAY_S: Final = 86_400.0

_CUSTOMER_ID: Final = re.compile(r"^[0-9]{10}$")
_RESOURCE_NAME: Final = re.compile(r"^customers/([0-9]{10})$")

_log = get_logger("api.client")

CredentialsProvider = Callable[[], Credentials]


def check_customer_id(customer_id: str) -> str:
    """Only 10-digit IDs may reach a URL or header."""
    if not _CUSTOMER_ID.fullmatch(customer_id):
        raise AdsApiError(
            "invalid_argument", f"Not a valid Google Ads customer ID: {customer_id!r}"
        )
    return customer_id


def customer_id_from_resource(resource_name: str) -> str:
    """``customers/1234567890`` → ``1234567890``."""
    match = _RESOURCE_NAME.fullmatch(resource_name)
    if not match:
        raise AdsApiError("internal", f"Unexpected customer resource name: {resource_name!r}")
    return match.group(1)


@dataclass
class RateLimiter:
    """Sliding-window limiter: at most ``limit`` requests in any ``window_s`` seconds."""

    limit: int = DEFAULT_REQUESTS_PER_MINUTE
    window_s: float = 60.0
    max_wait_s: float = MAX_WAIT_S
    clock: Callable[[], float] = time.monotonic
    sleep: Callable[[float], None] = time.sleep
    _stamps: deque[float] = field(default_factory=deque, init=False, repr=False)
    _lock: threading.Lock = field(default_factory=threading.Lock, init=False, repr=False)

    def _drop_old(self, now: float) -> None:
        while self._stamps and now - self._stamps[0] >= self.window_s:
            self._stamps.popleft()

    def acquire(self) -> None:
        with self._lock:
            now = self.clock()
            self._drop_old(now)
            if len(self._stamps) >= self.limit:
                wait = self.window_s - (now - self._stamps[0])
                if wait > self.max_wait_s:
                    raise AdsApiError(
                        "rate_limited",
                        "This server paused requests to stay within its request limit. "
                        f"Try again in about {int(wait) + 1} seconds.",
                        hint=QUOTA_HINT,
                    )
                _log.info("rate limit: waiting %.1fs before the next request", wait)
                self.sleep(wait)
                now = self.clock()
                self._drop_old(now)
            self._stamps.append(now)


@dataclass
class OperationCounter:
    """Google Ads operations sent by this process in the last 24 hours.

    Google's own daily cap depends on the Cloud project's access level and counts every
    caller of the project, so this is only this server's share. ``limit`` (0 = none) is an
    optional safety cap the user sets with ``TAGLINC_GOOGLE_ADS_DAILY_OPERATION_LIMIT``.
    """

    limit: int = 0
    clock: Callable[[], float] = time.time
    _events: deque[tuple[float, int]] = field(default_factory=deque, init=False, repr=False)
    _lock: threading.Lock = field(default_factory=threading.Lock, init=False, repr=False)

    def _drop_old(self, now: float) -> None:
        while self._events and now - self._events[0][0] >= DAY_S:
            self._events.popleft()

    @property
    def used(self) -> int:
        with self._lock:
            self._drop_old(self.clock())
            return sum(n for _, n in self._events)

    def reserve(self, count: int) -> None:
        """Count ``count`` operations, or refuse if that would pass the user's cap."""
        with self._lock:
            now = self.clock()
            self._drop_old(now)
            used = sum(n for _, n in self._events)
            if self.limit and used + count > self.limit:
                raise AdsApiError(
                    "quota_exhausted",
                    f"This server reached its own limit of {self.limit} Google Ads operations "
                    f"in 24 hours ({used} used). Nothing was sent.",
                    hint="Raise or unset TAGLINC_GOOGLE_ADS_DAILY_OPERATION_LIMIT in your MCP "
                    "client config if this is expected.",
                )
            self._events.append((now, count))


class SearchStream(Page):
    """All rows of a searchStream call (up to ``max_rows``)."""

    truncated: bool = False


class MutateResult(Page):
    """A mutate response: ``items`` are the results, plus per-operation failures."""

    validate_only: bool = False
    failures: list[OperationError] = Field(default_factory=list)


class AdsClient:
    """Thin access to the Google Ads API REST interface."""

    def __init__(
        self,
        credentials: CredentialsProvider | None,
        *,
        login_customer_id: str | None = None,
        transport: httpx.BaseTransport | None = None,
        limiter: RateLimiter | None = None,
        retry: RetryPolicy | None = None,
        clock: Callable[[], float] = time.monotonic,
        timeout_s: float = 60.0,
        operations: OperationCounter | None = None,
    ) -> None:
        self._credentials_provider = credentials
        self._credentials: Credentials | None = None
        self.login_customer_id = check_customer_id(login_customer_id) if login_customer_id else None
        self._http = httpx.Client(
            base_url=BASE_URL,
            transport=transport,
            timeout=timeout_s,
            headers={"User-Agent": f"taglinc-google-ads-mcp/{__version__}"},
        )
        self.limiter = limiter or RateLimiter()
        self.operations = operations or OperationCounter()
        self.retry = retry or RetryPolicy(base_delay_s=2.0, max_delay_s=16.0, max_attempts=3)
        self._clock = clock
        self._cache: dict[str, tuple[float, Any]] = {}
        self._lock = threading.Lock()

    # ---- plumbing -------------------------------------------------------------------
    def _headers(self, login_customer_id: str | None) -> dict[str, str]:
        headers: dict[str, str] = {}
        login = login_customer_id or self.login_customer_id
        if login:
            headers["login-customer-id"] = check_customer_id(login)
        if self._credentials_provider is None:  # demo mode: in-memory fake, no Google
            return headers
        with self._lock:
            if self._credentials is None:
                self._credentials = self._credentials_provider()
            creds = self._credentials
            if not creds.valid:
                creds.refresh(google.auth.transport.requests.Request())  # type: ignore[no-untyped-call]
            token = creds.token
        headers["Authorization"] = f"Bearer {token}"
        return headers

    def _send(
        self,
        method: str,
        path: str,
        *,
        body: dict[str, Any] | None = None,
        login_customer_id: str | None = None,
    ) -> Any:
        try:
            headers = self._headers(login_customer_id)
            self.limiter.acquire()
            # A leading "/" is appended to BASE_URL's path by httpx. Without it, a path such
            # as "customers:listAccessibleCustomers" would parse as a URL with the scheme
            # "customers:".
            url = "/" + path.lstrip("/")
            response = self._http.request(method, url, json=body, headers=headers)
        except AdsApiError:
            raise
        except Exception as exc:
            raise map_exception(exc) from None
        if response.status_code >= 400:
            raise from_response(response)
        if not response.content:
            return {}
        return response.json()

    def read(
        self,
        method: str,
        path: str,
        *,
        body: dict[str, Any] | None = None,
        login_customer_id: str | None = None,
        operations: int = 1,
    ) -> Any:
        """A read (GET, or POST for GAQL search): retried and cached briefly.

        ``operations`` is how many Google Ads operations the call counts as (0 for further
        pages of a search). Cached answers count nothing.
        """
        key = f"{method} {path} {login_customer_id or ''} {body!r}"
        now = self._clock()
        cached = self._cache.get(key)
        if cached is not None and now - cached[0] < CACHE_TTL_S:
            return cached[1]
        if operations:
            self.operations.reserve(operations)
        result = call_with_retry(
            lambda: self._send(method, path, body=body, login_customer_id=login_customer_id),
            self.retry,
            operation=f"{method} {path}",
        )
        if len(self._cache) >= CACHE_MAX_ENTRIES:
            self._cache.clear()
        self._cache[key] = (now, result)
        return result

    def write(
        self,
        path: str,
        body: dict[str, Any],
        *,
        login_customer_id: str | None = None,
        operations: int = 1,
    ) -> Any:
        """A change (POST): never retried, and every cached read is dropped afterwards."""
        self.operations.reserve(operations)
        try:
            return call_with_retry(
                lambda: self._send("POST", path, body=body, login_customer_id=login_customer_id),
                NO_RETRY,
                operation=f"POST {path}",
            )
        finally:
            self._cache.clear()

    def clear_cache(self) -> None:
        self._cache.clear()

    # ---- reads ------------------------------------------------------------------------
    def list_accessible_customers(self) -> list[str]:
        """Customer IDs the signed-in Google account can access directly."""
        data = self.read("GET", "customers:listAccessibleCustomers")
        names = data.get("resourceNames") or []
        return [customer_id_from_resource(str(name)) for name in names]

    def search(
        self,
        customer_id: str,
        query: str,
        *,
        page_token: str | None = None,
        login_customer_id: str | None = None,
    ) -> dict[str, Any]:
        """One page of a GAQL search (up to 10,000 rows; ``nextPageToken`` if more).

        ``query`` must come from this package's query builder or validator (ADS-3), never
        straight from user input.
        """
        body: dict[str, Any] = {"query": query}
        if page_token:
            body["pageToken"] = page_token
        result: dict[str, Any] = self.read(
            "POST",
            f"customers/{check_customer_id(customer_id)}/googleAds:search",
            body=body,
            login_customer_id=login_customer_id,
            operations=0 if page_token else 1,  # further pages are free
        )
        return result

    def search_all(
        self,
        customer_id: str,
        query: str,
        *,
        page_token: str | None = None,
        max_pages: int = MAX_PAGES,
        login_customer_id: str | None = None,
    ) -> Page:
        """Rows from up to ``max_pages`` pages; ``next_page_token`` is set if more exist."""
        items: list[dict[str, Any]] = []
        token = page_token
        pages = 0
        while True:
            data = self.search(
                customer_id, query, page_token=token, login_customer_id=login_customer_id
            )
            items.extend(data.get("results") or [])
            pages += 1
            token = data.get("nextPageToken") or None
            if token is None or pages >= max_pages:
                break
        return Page(items=items, next_page_token=token, pages_fetched=pages)

    def search_stream(
        self,
        customer_id: str,
        query: str,
        *,
        max_rows: int = 100_000,
        login_customer_id: str | None = None,
    ) -> SearchStream:
        """All rows in one streamed response (a JSON array of batches), capped at max_rows.

        One request = one operation, however many rows. Use it for full-range reports.
        """
        data = self.read(
            "POST",
            f"customers/{check_customer_id(customer_id)}/googleAds:searchStream",
            body={"query": query},
            login_customer_id=login_customer_id,
        )
        batches = data if isinstance(data, list) else [data]
        rows: list[dict[str, Any]] = []
        truncated = False
        for batch in batches:
            for row in (batch or {}).get("results") or []:
                if len(rows) >= max_rows:
                    truncated = True
                    break
                rows.append(row)
        return SearchStream(items=rows, pages_fetched=len(batches), truncated=truncated)

    def search_fields(self, query: str) -> list[dict[str, Any]]:
        """Field metadata from GoogleAdsFieldService (a GAQL query without FROM)."""
        data = self.read("POST", "googleAdsFields:search", body={"query": query})
        results: list[dict[str, Any]] = data.get("results") or []
        return results

    def mutate(
        self,
        customer_id: str,
        service: str,
        operations: list[dict[str, Any]],
        *,
        validate_only: bool,
        partial_failure: bool = False,
        login_customer_id: str | None = None,
    ) -> MutateResult:
        """``customers/{id}/{service}:mutate`` (e.g. service ``campaignBudgets``).

        ``validate_only=True`` asks Google to check the operations without applying them
        (used for previews). Only real changes clear the read cache.
        """
        if not service.isascii() or not service.isalpha():
            raise AdsApiError("invalid_argument", f"Not a mutate service: {service!r}")
        if not 1 <= len(operations) <= MAX_MUTATE_OPERATIONS:
            raise AdsApiError(
                "invalid_argument",
                f"Send between 1 and {MAX_MUTATE_OPERATIONS} operations at a time.",
            )
        path = f"customers/{check_customer_id(customer_id)}/{service}:mutate"
        body: dict[str, Any] = {"operations": operations}
        if validate_only:
            body["validateOnly"] = True
        if partial_failure:
            body["partialFailure"] = True
        if validate_only:
            self.operations.reserve(len(operations))
            data = call_with_retry(
                lambda: self._send("POST", path, body=body, login_customer_id=login_customer_id),
                NO_RETRY,
                operation=f"POST {path} (validate only)",
            )
        else:
            data = self.write(
                path, body, login_customer_id=login_customer_id, operations=len(operations)
            )
        data = data if isinstance(data, dict) else {}
        return MutateResult(
            items=data.get("results") or [],
            pages_fetched=1,
            validate_only=validate_only,
            failures=partial_failures(data),
        )
