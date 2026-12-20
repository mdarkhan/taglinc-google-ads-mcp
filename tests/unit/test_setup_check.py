"""ADS-2: Google Ads error codes, the online setup check and `doctor --online`."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx
import pytest

from taglinc_google_ads_mcp import cli
from taglinc_google_ads_mcp.api import AdsApiError, AdsClient, RateLimiter, RetryPolicy
from taglinc_google_ads_mcp.api.errors import (
    MANAGER_HINT,
    MAX_DETAILS,
    TEST_ACCESS_HINT,
    from_response,
    google_ads_failure,
)
from taglinc_google_ads_mcp.auth.manager import AuthManager
from taglinc_google_ads_mcp.cli import EXIT_ERROR, EXIT_OK, main
from taglinc_google_ads_mcp.demo import DEMO_CUSTOMER_IDS, DEMO_MANAGER_ID, FakeAdsServer
from taglinc_google_ads_mcp.services.setup_check import (
    CustomerFacts,
    customer_facts,
    run_online_check,
)
from tests.ads_helpers import fake_client
from tests.conftest import CANARY_CLIENT_SECRET, CANARY_REFRESH

FAILURE_TYPE = "type.googleapis.com/google.ads.googleads.v26.errors.GoogleAdsFailure"


def ads_error_body(*errors: dict[str, Any], request_id: str = "req-123") -> dict[str, Any]:
    return {
        "error": {
            "code": 403,
            "message": "The caller does not have permission",
            "status": "PERMISSION_DENIED",
            "details": [{"@type": FAILURE_TYPE, "errors": list(errors), "requestId": request_id}],
        }
    }


def ads_error(category: str, value: str, message: str = "msg", **extra: Any) -> dict[str, Any]:
    return {"errorCode": {category: value}, "message": message, **extra}


def mapped(status: int, body: dict[str, Any]) -> AdsApiError:
    return from_response(httpx.Response(status, json=body))


# ---- GoogleAdsFailure parsing ------------------------------------------------------
def test_failure_codes_field_path_and_request_id() -> None:
    body = ads_error_body(
        ads_error(
            "requestError",
            "REQUIRED_FIELD_MISSING",
            "The required field was not present.",
            location={
                "fieldPathElements": [
                    {"fieldName": "operations", "index": 0},
                    {"fieldName": "name"},
                ]
            },
        )
    )
    details, request_id = google_ads_failure(body)
    assert request_id == "req-123"
    assert details[0].code == "requestError.REQUIRED_FIELD_MISSING"
    assert details[0].field_path == "operations[0].name"
    error = mapped(400, body)
    assert error.kind == "invalid_argument"
    assert "REQUIRED_FIELD_MISSING" in error.message
    info = error.to_info()
    assert info.request_id == "req-123"
    assert info.google_ads_errors[0].field_path == "operations[0].name"


@pytest.mark.parametrize(
    ("category", "value", "kind", "hint"),
    [
        (
            "authorizationError",
            "CLOUD_PROJECT_NOT_APPROVED_FOR_PRODUCTION",
            "permission",
            TEST_ACCESS_HINT,
        ),
        ("authorizationError", "DEVELOPER_TOKEN_NOT_APPROVED", "permission", TEST_ACCESS_HINT),
        ("authorizationError", "USER_PERMISSION_DENIED", "permission", MANAGER_HINT),
        ("authenticationError", "NOT_ADS_USER", "auth", None),
        ("authenticationError", "CUSTOMER_NOT_FOUND", "not_found", None),
        ("authorizationError", "PROJECT_DISABLED", "api_disabled", None),
        ("quotaError", "RESOURCE_EXHAUSTED", "quota_exhausted", None),
        ("quotaError", "RESOURCE_TEMPORARILY_EXHAUSTED", "rate_limited", None),
        ("internalError", "TRANSIENT_ERROR", "unavailable", None),
    ],
)
def test_known_codes_get_kind_and_hint(
    category: str, value: str, kind: str, hint: str | None
) -> None:
    error = mapped(403, ads_error_body(ads_error(category, value)))
    assert error.kind == kind
    assert error.codes == [f"{category}.{value}"]
    assert error.hint
    if hint is not None:
        assert error.hint == hint


def test_test_access_hint_mentions_explorer_and_upgrade_delay() -> None:
    assert "Explorer" in TEST_ACCESS_HINT
    assert "recently" in TEST_ACCESS_HINT


def test_known_code_after_unknown_one_still_matches() -> None:
    body = ads_error_body(
        ads_error("fieldError", "SOMETHING_NEW"),
        ads_error("authorizationError", "USER_PERMISSION_DENIED"),
    )
    assert mapped(403, body).hint == MANAGER_HINT


def test_unknown_code_falls_back_to_http_status() -> None:
    error = mapped(400, ads_error_body(ads_error("campaignError", "DUPLICATE_CAMPAIGN_NAME")))
    assert error.kind == "invalid_argument"
    assert error.codes == ["campaignError.DUPLICATE_CAMPAIGN_NAME"]


def test_failure_parsing_ignores_junk_and_caps_details() -> None:
    errors = [ads_error("requestError", f"E{i}") for i in range(MAX_DETAILS + 5)]
    body = ads_error_body(*errors)
    body["error"]["details"].insert(0, "not-a-dict")
    body["error"]["details"].append({"@type": "type.googleapis.com/google.rpc.Other"})
    details, _ = google_ads_failure(body)
    assert len(details) == MAX_DETAILS
    assert google_ads_failure({"error": "x"}) == ([], None)
    assert google_ads_failure(None) == ([], None)
    no_code = ads_error_body({"message": "no code", "location": {"fieldPathElements": "bad"}})
    (detail,), _ = google_ads_failure(no_code)
    assert detail.code == "unknown"
    assert detail.field_path is None


def test_failure_messages_are_redacted() -> None:
    body = ads_error_body(ads_error("requestError", "X", f"token {CANARY_REFRESH} ya29.SECRET"))
    error = mapped(400, body)
    text = str(error.to_info().model_dump())
    assert CANARY_REFRESH not in text
    assert "ya29.SECRET" not in text


# ---- online check --------------------------------------------------------------------
def test_online_check_with_demo_accounts() -> None:
    lines = run_online_check(
        fake_client(), default_customer_id=DEMO_CUSTOMER_IDS[1], login_customer_id=DEMO_MANAGER_ID
    )
    assert [line.level for line in lines] == ["ok", "ok"]
    assert "3 account(s)" in lines[0].text
    assert lines[1].text == f"{DEMO_CUSTOMER_IDS[1]}, test account, EUR, Europe/Berlin"


def test_online_check_warns_about_unreachable_manager_and_reports_refusal() -> None:
    lines = run_online_check(
        fake_client(), default_customer_id="9999999999", login_customer_id="8888888888"
    )
    assert [line.level for line in lines] == ["ok", "warning", "error"]
    assert "8888888888" in lines[1].text
    assert lines[2].hint == MANAGER_HINT


def test_online_check_without_default_customer_stops_after_listing() -> None:
    lines = run_online_check(fake_client(), default_customer_id=None, login_customer_id=None)
    assert len(lines) == 1


def test_online_check_with_no_accounts() -> None:
    fake = FakeAdsServer()
    fake.accessible = []
    lines = run_online_check(fake_client(fake), default_customer_id=None, login_customer_id=None)
    assert lines[0].level == "warning"


def test_online_check_reports_api_failure() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            403,
            json={
                "error": {"code": 403, "message": "Google Ads API has not been used in project 1"}
            },
        )

    client = AdsClient(
        None,
        transport=httpx.MockTransport(handler),
        limiter=RateLimiter(limit=1000),
        retry=RetryPolicy(max_attempts=1),
    )
    (line,) = run_online_check(client, default_customer_id="1234567890", login_customer_id=None)
    assert line.level == "error"
    assert line.hint is not None and "Enable the Google Ads API" in line.hint


def test_customer_facts_handles_missing_fields() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"results": [{"customer": {"manager": "yes"}}]})

    client = AdsClient(None, transport=httpx.MockTransport(handler))
    facts = customer_facts(client, "1234567890")
    assert facts.manager is None
    assert facts.describe() == "1234567890, account type unknown"
    production = CustomerFacts(customer_id="1", test_account=False, manager=True)
    assert production.describe() == "1, production account, Manager"


# ---- doctor --online ----------------------------------------------------------------
def test_doctor_online_in_demo_mode(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["--demo", "doctor", "--online"]) == EXIT_OK
    out = capsys.readouterr().out
    assert "API reachable; 3 account(s)" in out
    assert f"{DEMO_CUSTOMER_IDS[0]}, test account, USD" in out


def test_doctor_online_with_real_login_uses_ads_client(
    client_secrets_file: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from tests.unit.test_auth_oauth import FakeFlow, FakeGoogleCreds

    flow = FakeFlow(FakeGoogleCreds(granted_scopes=["https://www.googleapis.com/auth/adwords"]))
    monkeypatch.setattr(
        "taglinc_google_ads_mcp.auth.oauth._default_flow_factory", lambda config, scopes: flow
    )
    assert main(["auth", "login", "--client-secrets", str(client_secrets_file)]) == EXIT_OK
    capsys.readouterr()

    monkeypatch.setattr(AuthManager, "verify_online", lambda self: None)
    fake = FakeAdsServer()
    fake.accounts.pop(DEMO_CUSTOMER_IDS[0])  # the default account refuses access
    made: list[dict[str, Any]] = []

    def client_factory(credentials: Any, **kw: Any) -> AdsClient:
        made.append(kw)
        return fake_client(fake)

    monkeypatch.setattr(cli, "AdsClient", client_factory)
    monkeypatch.setenv("TAGLINC_GOOGLE_ADS_DEFAULT_CUSTOMER_ID", DEMO_CUSTOMER_IDS[0])
    monkeypatch.setenv("TAGLINC_GOOGLE_ADS_LOGIN_CUSTOMER_ID", DEMO_MANAGER_ID)
    assert main(["doctor", "--online"]) == EXIT_ERROR
    out = capsys.readouterr().out
    assert "refresh OK" in out
    assert "FAILED" in out and "login_customer_id" in out
    assert made == [{"login_customer_id": DEMO_MANAGER_ID}]
    assert CANARY_CLIENT_SECRET not in out
    assert CANARY_REFRESH not in out
