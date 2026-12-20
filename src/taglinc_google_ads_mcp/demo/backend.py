"""Offline demo: an in-memory fake of the Google Ads REST API, served via httpx.

``AdsClient`` talks to it through ``httpx.MockTransport``, so demo mode and tests run the
exact same client and tools as real use, with no Google account. All IDs are synthetic.

The fake serves ``customers:listAccessibleCustomers``, ``googleAds:search`` /
``searchStream`` (answered by a small GAQL engine over synthetic accounts, see
``demo/engine.py``) and ``googleAdsFields:search``. Its response shapes follow what the
real API returned in live tests (lowerCamelCase, int64 as strings).
"""

from __future__ import annotations

import json
import re
from typing import Any, Final

import httpx

from taglinc_google_ads_mcp.demo.data import Account, demo_accounts
from taglinc_google_ads_mcp.demo.engine import (
    DemoAccountData,
    DemoQueryError,
    run_query,
    search_fields,
)
from taglinc_google_ads_mcp.demo.mutate import run_mutate
from taglinc_google_ads_mcp.services.dates import today_in

DEMO_MANAGER_ID: Final = "1000000001"
DEMO_CUSTOMER_IDS: Final = ("1000000002", "1000000003")
DEMO_DEFAULT_CUSTOMER: Final = DEMO_CUSTOMER_IDS[0]
DEMO_NOTE: Final = "Demo data: synthetic Google Ads accounts, not a real Google account."
_PREFIX: Final = "/v26/"
_SEARCH_RE: Final = re.compile(r"^customers/([0-9]{10})/googleAds:(search|searchStream)$")
_MUTATE_RE: Final = re.compile(r"^customers/([0-9]{10})/([A-Za-z]+):mutate$")
FAILURE_TYPE: Final = "type.googleapis.com/google.ads.googleads.v26.errors.GoogleAdsFailure"


def _json(status: int, body: Any) -> httpx.Response:
    return httpx.Response(
        status, content=json.dumps(body).encode(), headers={"content-type": "application/json"}
    )


def _error(status: int, code: str, message: str) -> httpx.Response:
    return _json(status, {"error": {"code": status, "message": message, "status": code}})


def _ads_error(status: int, category: str, value: str, message: str) -> httpx.Response:
    """An error shaped like Google's, with a GoogleAdsFailure in ``details``."""
    failure = {
        "@type": FAILURE_TYPE,
        "errors": [{"errorCode": {category: value}, "message": message}],
        "requestId": "demo-request",
    }
    top = "PERMISSION_DENIED" if status == 403 else "INVALID_ARGUMENT"
    return _json(
        status,
        {"error": {"code": status, "message": message, "status": top, "details": [failure]}},
    )


class FakeAdsServer:
    """Answers the Google Ads REST calls this server makes, from in-memory data."""

    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        self.accessible = [DEMO_MANAGER_ID, *DEMO_CUSTOMER_IDS]
        self.accounts: dict[str, Account] = demo_accounts(DEMO_MANAGER_ID, DEMO_CUSTOMER_IDS)
        self.mutations: list[dict[str, Any]] = []  # every mutate body received (for tests)

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        path = request.url.path
        if not path.startswith(_PREFIX):
            return _error(404, "NOT_FOUND", f"Unknown API version in {path}")
        route = path.removeprefix(_PREFIX)
        if request.method == "GET" and route == "customers:listAccessibleCustomers":
            return _json(200, {"resourceNames": [f"customers/{cid}" for cid in self.accessible]})
        body: dict[str, Any] = json.loads(request.content or b"{}")
        if request.method == "POST" and route == "googleAdsFields:search":
            return _json(200, {"results": search_fields(str(body.get("query", "")))})
        match = _SEARCH_RE.fullmatch(route)
        if request.method == "POST" and match:
            return self._search(match.group(1), str(body.get("query", "")), match.group(2))
        mutate = _MUTATE_RE.fullmatch(route)
        if request.method == "POST" and mutate:
            return self._mutate(mutate.group(1), mutate.group(2), body)
        return _error(404, "NOT_FOUND", f"The demo does not serve {request.method} {route}.")

    def _mutate(self, customer_id: str, service: str, body: dict[str, Any]) -> httpx.Response:
        account = self.accounts.get(customer_id)
        if account is None:
            return _ads_error(
                403, "authorizationError", "USER_PERMISSION_DENIED", "No access to customer."
            )
        self.mutations.append(body)
        status, payload = run_mutate(account, service, body)
        return _json(status, payload)

    def _search(self, customer_id: str, query: str, method: str) -> httpx.Response:
        account = self.accounts.get(customer_id)
        if account is None:
            return _ads_error(
                403, "authorizationError", "USER_PERMISSION_DENIED", "No access to customer."
            )
        data = DemoAccountData(account, self.accounts, today_in(account.time_zone))
        try:
            rows = run_query(data, query)
        except DemoQueryError as exc:
            return _ads_error(400, "queryError", "UNSUPPORTED_IN_DEMO", str(exc))
        page = {"results": rows, "fieldMask": "", "queryResourceConsumption": str(len(rows))}
        if method == "searchStream":
            return _json(200, [{**page, "requestId": "demo-request"}])
        return _json(200, page)


def demo_transport(server: FakeAdsServer | None = None) -> httpx.MockTransport:
    return httpx.MockTransport(server or FakeAdsServer())
