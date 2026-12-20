"""AdsClient plumbing and error mapping against fake HTTP responses (no network)."""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

import google.auth.exceptions as auth_exc
import httpx
import pytest

from taglinc_google_ads_mcp.api import (
    API_VERSION,
    AdsApiError,
    AdsClient,
    RateLimiter,
    RetryPolicy,
    check_customer_id,
    map_exception,
)
from taglinc_google_ads_mcp.api.client import customer_id_from_resource
from taglinc_google_ads_mcp.api.errors import ACCESS_HINT
from taglinc_google_ads_mcp.auth.manager import NotAuthenticatedError
from taglinc_google_ads_mcp.demo import DEMO_CUSTOMER_IDS, DEMO_MANAGER_ID, FakeAdsServer
from tests.ads_helpers import fake_client

Handler = Callable[[httpx.Request], httpx.Response]


def _client(
    handler: Handler, *, login: str | None = None, attempts: int = 1, **kw: Any
) -> AdsClient:
    return AdsClient(
        None,
        login_customer_id=login,
        transport=httpx.MockTransport(handler),
        limiter=RateLimiter(limit=100_000),
        retry=RetryPolicy(max_attempts=attempts, sleep=lambda _s: None),
        **kw,
    )


def _error(status: int, message: str, code: str = "", **extra: Any) -> httpx.Response:
    err: dict[str, Any] = {"code": status, "message": message, **extra}
    if code:
        err["status"] = code
    return httpx.Response(status, json={"error": err})


# ---- requests ---------------------------------------------------------------------
def test_lists_accessible_customers_from_demo_fake() -> None:
    fake = FakeAdsServer()
    ids = fake_client(fake).list_accessible_customers()
    assert ids == [DEMO_MANAGER_ID, *DEMO_CUSTOMER_IDS]
    assert fake.requests[0].url.path == f"/{API_VERSION}/customers:listAccessibleCustomers"


def test_login_customer_id_header_and_per_call_override() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"ok": True})

    client = _client(handler, login="1111111111")
    client.read("GET", "customers:listAccessibleCustomers")
    client.read("GET", "customers/2222222222", login_customer_id="3333333333")
    assert seen[0].headers["login-customer-id"] == "1111111111"
    assert seen[1].headers["login-customer-id"] == "3333333333"
    assert "authorization" not in seen[0].headers  # demo/fake mode sends no token
    assert "developer-token" not in seen[0].headers  # retired by Google on 2026-09-09


def test_no_login_header_without_manager() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={})

    _client(handler).read("GET", "customers:listAccessibleCustomers")
    assert "login-customer-id" not in seen[0].headers


class _Creds:
    def __init__(self) -> None:
        self.valid = False
        self.token: str | None = None
        self.refreshed = 0

    def refresh(self, request: Any) -> None:
        self.refreshed += 1
        self.valid = True
        self.token = "ya29.fake-access-token"


def test_bearer_token_from_credentials_is_refreshed_once() -> None:
    creds = _Creds()
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={})

    client = AdsClient(
        lambda: creds,  # type: ignore[arg-type,return-value]
        transport=httpx.MockTransport(handler),
        limiter=RateLimiter(limit=100_000),
    )
    client.read("GET", "a")
    client.read("GET", "b")
    assert creds.refreshed == 1
    assert seen[1].headers["authorization"] == "Bearer ya29.fake-access-token"


def test_reads_are_cached_and_writes_clear_the_cache() -> None:
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.method)
        return httpx.Response(200, json={"n": len(calls)})

    client = _client(handler)
    first = client.read("POST", "customers/1234567890/googleAds:search", body={"query": "q"})
    again = client.read("POST", "customers/1234567890/googleAds:search", body={"query": "q"})
    assert first == again
    client.write("customers/1234567890/campaigns:mutate", {"operations": []})
    client.read("POST", "customers/1234567890/googleAds:search", body={"query": "q"})
    assert calls == ["POST", "POST", "POST"]


def test_empty_body_is_an_empty_dict() -> None:
    assert _client(lambda r: httpx.Response(200)).read("GET", "x") == {}


def test_reads_retry_temporary_failures() -> None:
    answers = iter([_error(503, "busy", "UNAVAILABLE"), httpx.Response(200, json={"ok": 1})])
    client = _client(lambda r: next(answers), attempts=3)
    assert client.read("GET", "x") == {"ok": 1}


def test_writes_are_never_retried() -> None:
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        return _error(503, "busy", "UNAVAILABLE")

    with pytest.raises(AdsApiError) as exc:
        _client(handler, attempts=3).write("customers/1234567890/campaigns:mutate", {})
    assert exc.value.kind == "unavailable"
    assert calls == [1]


# ---- IDs --------------------------------------------------------------------------
@pytest.mark.parametrize("bad", ["123", "12345678901", "../1234567", "123-456-7890", ""])
def test_check_customer_id_rejects_bad_values(bad: str) -> None:
    with pytest.raises(AdsApiError):
        check_customer_id(bad)


def test_invalid_login_customer_id_is_refused() -> None:
    with pytest.raises(AdsApiError):
        _client(lambda r: httpx.Response(200), login="12-34")


def test_customer_resource_name() -> None:
    assert customer_id_from_resource("customers/1234567890") == "1234567890"
    with pytest.raises(AdsApiError):
        customer_id_from_resource("customers/1234567890/campaigns/1")


# ---- errors -----------------------------------------------------------------------
@pytest.mark.parametrize(
    ("response", "kind"),
    [
        (_error(401, "Request had invalid authentication credentials.", "UNAUTHENTICATED"), "auth"),
        (
            _error(403, "Google Ads API has not been used in project 1 before or it is disabled."),
            "api_disabled",
        ),
        (_error(403, "The caller does not have permission", "PERMISSION_DENIED"), "permission"),
        (_error(429, "Too many requests.", "RESOURCE_EXHAUSTED"), "rate_limited"),
        (
            _error(429, "Quota exceeded: too many operations per day", "RESOURCE_EXHAUSTED"),
            "quota_exhausted",
        ),
        (_error(404, "Not found", "NOT_FOUND"), "not_found"),
        (_error(409, "Concurrent modification", "ABORTED"), "conflict"),
        (
            _error(400, "Request contains an invalid argument.", "INVALID_ARGUMENT"),
            "invalid_argument",
        ),
        (_error(500, "Internal error", "INTERNAL"), "unavailable"),
    ],
)
def test_http_errors_are_mapped(response: httpx.Response, kind: str) -> None:
    client = _client(lambda r: response)
    with pytest.raises(AdsApiError) as exc:
        client.read("GET", "x")
    assert exc.value.kind == kind
    assert exc.value.http_status == response.status_code


def test_permission_error_explains_access_levels() -> None:
    client = _client(lambda r: _error(403, "The caller does not have permission"))
    with pytest.raises(AdsApiError) as exc:
        client.read("GET", "x")
    assert exc.value.hint == ACCESS_HINT
    assert "Test access only reaches test accounts" in ACCESS_HINT


def test_error_reasons_from_details_are_used() -> None:
    body = {
        "error": {
            "code": 403,
            "message": "blocked",
            "details": [{"reason": "SERVICE_DISABLED"}],
        }
    }
    client = _client(lambda r: httpx.Response(403, content=json.dumps(body).encode()))
    with pytest.raises(AdsApiError) as exc:
        client.read("GET", "x")
    assert exc.value.kind == "api_disabled"


def test_non_json_error_body() -> None:
    client = _client(lambda r: httpx.Response(502, text="<html>bad gateway</html>"))
    with pytest.raises(AdsApiError) as exc:
        client.read("GET", "x")
    assert exc.value.kind == "unavailable"


def test_error_messages_are_redacted_and_short() -> None:
    message = "token ya29.SECRETaccessTOKEN leaked " + "x" * 2000
    client = _client(lambda r: _error(400, message))
    with pytest.raises(AdsApiError) as exc:
        client.read("GET", "x")
    assert "ya29.SECRET" not in str(exc.value)
    assert len(str(exc.value)) <= 600
    info = exc.value.to_info()
    assert info.kind == "invalid_argument"
    assert info.retryable is False


@pytest.mark.parametrize(
    ("raw", "kind"),
    [
        (NotAuthenticatedError("no login"), "not_authenticated"),
        (auth_exc.RefreshError("invalid_grant"), "auth"),
        (auth_exc.TransportError("down"), "unavailable"),
        (auth_exc.DefaultCredentialsError("none"), "not_authenticated"),
        (httpx.ReadTimeout("slow"), "timeout"),
        (httpx.ConnectError("refused"), "unavailable"),
        (RuntimeError("boom"), "internal"),
    ],
)
def test_exceptions_are_mapped(raw: BaseException, kind: str) -> None:
    error = map_exception(raw)
    assert error.kind == kind
    assert map_exception(error) is error


def test_transport_failure_while_sending() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused")

    with pytest.raises(AdsApiError) as exc:
        _client(handler).read("GET", "x")
    assert exc.value.kind == "unavailable"


# ---- rate limiter -----------------------------------------------------------------
def test_rate_limiter_waits_when_full() -> None:
    now = [0.0]
    slept: list[float] = []

    def sleep(seconds: float) -> None:
        slept.append(seconds)
        now[0] += seconds

    limiter = RateLimiter(limit=2, window_s=10, clock=lambda: now[0], sleep=sleep)
    limiter.acquire()
    limiter.acquire()
    limiter.acquire()
    assert slept == [10.0]


def test_rate_limiter_refuses_long_waits() -> None:
    limiter = RateLimiter(limit=1, window_s=60, max_wait_s=5, clock=lambda: 0.0)
    limiter.acquire()
    with pytest.raises(AdsApiError) as exc:
        limiter.acquire()
    assert exc.value.kind == "rate_limited"
    assert "61 seconds" in exc.value.message


# ---- search paging, stream, fields (ADS-3) --------------------------------------------
def _recorder(
    answers: list[httpx.Response],
) -> tuple[Handler, list[httpx.Request]]:
    seen: list[httpx.Request] = []
    queue = iter(answers)

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return next(queue)

    return handler, seen


def test_search_all_follows_page_tokens_and_counts_one_operation() -> None:
    handler, seen = _recorder(
        [
            httpx.Response(200, json={"results": [{"n": 1}], "nextPageToken": "t2"}),
            httpx.Response(200, json={"results": [{"n": 2}]}),
        ]
    )
    client = _client(handler)
    page = client.search_all("1234567890", "SELECT campaign.id FROM campaign")
    assert [r["n"] for r in page.items] == [1, 2]
    assert page.next_page_token is None
    assert page.pages_fetched == 2
    assert json.loads(seen[1].content) == {
        "query": "SELECT campaign.id FROM campaign",
        "pageToken": "t2",
    }
    assert seen[0].url.path.endswith("/customers/1234567890/googleAds:search")
    assert client.operations.used == 1  # further pages are free


def test_search_all_stops_at_max_pages() -> None:
    handler, _ = _recorder(
        [httpx.Response(200, json={"results": [{}], "nextPageToken": f"t{i}"}) for i in range(3)]
    )
    page = _client(handler).search_all("1234567890", "q", max_pages=2)
    assert page.pages_fetched == 2
    assert page.next_page_token == "t1"
    assert page.has_more


def test_search_stream_flattens_batches_and_truncates() -> None:
    batches = [{"results": [{"n": 1}, {"n": 2}]}, {"results": [{"n": 3}]}, {}]
    handler, seen = _recorder([httpx.Response(200, json=batches)])
    client = _client(handler)
    stream = client.search_stream("1234567890", "q", max_rows=2)
    assert [r["n"] for r in stream.items] == [1, 2]
    assert stream.truncated is True
    assert stream.pages_fetched == 3
    assert seen[0].url.path.endswith("/googleAds:searchStream")
    assert client.operations.used == 1


def test_search_stream_accepts_a_single_object() -> None:
    handler, _ = _recorder([httpx.Response(200, json={"results": [{"n": 1}]})])
    stream = _client(handler).search_stream("1234567890", "q")
    assert len(stream.items) == 1
    assert stream.truncated is False


def test_search_fields_path() -> None:
    handler, seen = _recorder(
        [httpx.Response(200, json={"results": [{"name": "campaign.status"}]})]
    )
    assert _client(handler).search_fields("SELECT name WHERE name = 'campaign.status'") == [
        {"name": "campaign.status"}
    ]
    assert seen[0].url.path == f"/{API_VERSION}/googleAdsFields:search"


# ---- mutate (ADS-3) ----------------------------------------------------------------------
def test_validate_only_mutate_keeps_the_cache() -> None:
    handler, seen = _recorder(
        [
            httpx.Response(200, json={"results": [{"n": 1}]}),
            httpx.Response(200, json={}),
        ]
    )
    client = _client(handler)
    client.search("1234567890", "q")
    result = client.mutate("1234567890", "campaignBudgets", [{"update": {}}], validate_only=True)
    client.search("1234567890", "q")  # served from cache: no third request
    assert len(seen) == 2
    assert json.loads(seen[1].content) == {"operations": [{"update": {}}], "validateOnly": True}
    assert seen[1].url.path.endswith("/customers/1234567890/campaignBudgets:mutate")
    assert result.validate_only is True
    assert result.items == []
    assert client.operations.used == 2


def test_real_mutate_clears_cache_and_reports_partial_failures() -> None:
    failure = {
        "code": 3,
        "message": "x",
        "details": [
            {
                "@type": "type.googleapis.com/google.ads.googleads.v26.errors.GoogleAdsFailure",
                "errors": [
                    {
                        "errorCode": {"criterionError": "KEYWORD_TEXT_TOO_LONG"},
                        "message": "too long",
                        "location": {
                            "fieldPathElements": [{"fieldName": "operations", "index": 1}]
                        },
                    }
                ],
            }
        ],
    }
    handler, seen = _recorder(
        [
            httpx.Response(200, json={"results": []}),
            httpx.Response(
                200,
                json={"results": [{"resourceName": "a"}, {}], "partialFailureError": failure},
            ),
            httpx.Response(200, json={"results": []}),
        ]
    )
    client = _client(handler, login="1111111111")
    client.search("1234567890", "q")
    result = client.mutate(
        "1234567890",
        "adGroupCriteria",
        [{"create": {}}, {"create": {}}],
        validate_only=False,
        partial_failure=True,
    )
    client.search("1234567890", "q")  # cache was cleared: a new request
    assert len(seen) == 3
    assert json.loads(seen[1].content) == {
        "operations": [{"create": {}}, {"create": {}}],
        "partialFailure": True,
    }
    assert seen[1].headers["login-customer-id"] == "1111111111"
    assert result.failures[0].operation_index == 1
    assert result.failures[0].error.code == "criterionError.KEYWORD_TEXT_TOO_LONG"
    assert client.operations.used == 1 + 2 + 1


@pytest.mark.parametrize(
    ("service", "count", "message"),
    [
        ("campaign/../x", 1, "Not a mutate service"),
        ("campaigns", 0, "between 1"),
        ("campaigns", 1001, "between 1"),
    ],
)
def test_mutate_input_checks(service: str, count: int, message: str) -> None:
    client = _client(lambda r: httpx.Response(200, json={}))
    with pytest.raises(AdsApiError, match=message):
        client.mutate("1234567890", service, [{}] * count, validate_only=True)


# ---- operation counter -------------------------------------------------------------------
def test_operation_counter_window_and_cap() -> None:
    from taglinc_google_ads_mcp.api.client import OperationCounter

    now = [1000.0]
    counter = OperationCounter(limit=5, clock=lambda: now[0])
    counter.reserve(3)
    with pytest.raises(AdsApiError) as exc:
        counter.reserve(3)
    assert exc.value.kind == "quota_exhausted"
    assert "TAGLINC_GOOGLE_ADS_DAILY_OPERATION_LIMIT" in (exc.value.hint or "")
    assert counter.used == 3
    now[0] += 86_400
    assert counter.used == 0
    counter.reserve(5)


def test_capped_client_sends_nothing_over_the_limit() -> None:
    from taglinc_google_ads_mcp.api.client import OperationCounter

    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(200, json={})

    client = _client(handler, operations=OperationCounter(limit=1))
    client.search("1234567890", "q1")
    with pytest.raises(AdsApiError):
        client.search("1234567890", "q2")
    assert calls == [1]
