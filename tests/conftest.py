"""Shared test isolation: no test may touch the real OS keyring or user config dir."""

from __future__ import annotations

import json
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path

import keyring
import keyring.backend
import keyring.errors
import pytest

# Fake values shaped like real Google credentials. They are canaries: tests assert
# they never appear in output, logs or MCP responses. They are not real secrets.
CANARY_REFRESH = "1//0CANARYrefreshTOKENmustNEVERleak-xyz"
CANARY_CLIENT_SECRET = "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eak"
CANARY_CLIENT_ID = "1234567890-canary.apps.googleusercontent.com"

# Tool names per capability group. Groups fill up milestone by milestone (ADS-4 … ADS-6).
READ_TOOLS = frozenset(
    {
        "ads_server_info",
        "ads_list_accessible_customers",
        "ads_list_account_hierarchy",
        "ads_get_customer",
        "ads_list_campaigns",
        "ads_get_campaign",
        "ads_list_budgets",
        "ads_list_ad_groups",
        "ads_list_ads",
        "ads_list_keywords",
        "ads_list_conversion_actions",
        "ads_list_negative_keywords",
        "ads_list_recommendations",
        "ads_gaql_query",
        "ads_list_gaql_fields",
    }
)
ANALYZE_TOOLS = frozenset(
    {
        "ads_performance_report",
        "ads_compare_periods",
        "ads_search_terms_report",
        "ads_search_query_analysis",
        "ads_ad_performance",
        "ads_conversion_report",
        "ads_device_network_report",
        "ads_campaign_diagnostics",
        "ads_account_report",
    }
)
CREATE_TOOLS = frozenset(
    {
        "ads_create_budget",
        "ads_create_campaign",
        "ads_create_ad_group",
        "ads_add_keywords",
        "ads_add_negative_keywords",
    }
)
UPDATE_TOOLS = frozenset({"ads_update_campaign", "ads_update_ad_group", "ads_update_keyword"})
BUDGET_TOOLS = frozenset({"ads_update_budget"})
ACTIVATE_TOOLS = frozenset(
    {
        "ads_set_campaign_status",
        "ads_set_ad_group_status",
        "ads_set_ad_status",
        "ads_set_keyword_status",
    }
)
DELETE_TOOLS = frozenset(
    {
        "ads_remove_campaign",
        "ads_remove_ad_group",
        "ads_remove_keyword",
        "ads_remove_negative_keyword",
    }
)
DEFAULT_TOOLS = READ_TOOLS | ANALYZE_TOOLS


class FakeKeyring(keyring.backend.KeyringBackend):
    priority = 1

    def __init__(self) -> None:
        super().__init__()
        self.items: dict[tuple[str, str], str] = {}

    def get_password(self, service: str, username: str) -> str | None:
        return self.items.get((service, username))

    def set_password(self, service: str, username: str, password: str) -> None:
        self.items[(service, username)] = password

    def delete_password(self, service: str, username: str) -> None:
        try:
            del self.items[(service, username)]
        except KeyError:
            raise keyring.errors.PasswordDeleteError("not found") from None


@pytest.fixture(autouse=True)
def fake_keyring() -> Iterator[FakeKeyring]:
    previous = keyring.get_keyring()
    fake = FakeKeyring()
    keyring.set_keyring(fake)
    try:
        yield fake
    finally:
        keyring.set_keyring(previous)


@dataclass
class FakeDialog:
    """Stands in for the native approval dialog so tests never open a real window."""

    answer: str = "approved"
    asked: list[tuple[str, str]] = field(default_factory=list)

    def ask(self, title: str, message: str) -> str:
        self.asked.append((title, message))
        return self.answer


@pytest.fixture(autouse=True)
def dialog(monkeypatch: pytest.MonkeyPatch) -> FakeDialog:
    fake = FakeDialog()
    monkeypatch.setattr(
        "taglinc_google_ads_mcp.safety.approval.DialogApprover.ask",
        lambda self, title, message: fake.ask(title, message),
    )
    return fake


@pytest.fixture(autouse=True)
def isolated_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    for name in (
        "TAGLINC_GOOGLE_ADS_CAPABILITIES",
        "TAGLINC_GOOGLE_ADS_PROFILE",
        "TAGLINC_GOOGLE_ADS_DEMO",
        "TAGLINC_GOOGLE_ADS_DEFAULT_CUSTOMER_ID",
        "TAGLINC_GOOGLE_ADS_LOGIN_CUSTOMER_ID",
        "TAGLINC_GOOGLE_ADS_REQUESTS_PER_MINUTE",
        "TAGLINC_GOOGLE_ADS_DAILY_OPERATION_LIMIT",
        "TAGLINC_GOOGLE_ADS_DEVELOPER_TOKEN",
        "GOOGLE_ADS_DEVELOPER_TOKEN",
        "TAGLINC_GOOGLE_ADS_CREDENTIAL_STORE",
        "TAGLINC_LOG_LEVEL",
        "TAGLINC_GOOGLE_ADS_WRITE_APPROVAL",
    ):
        monkeypatch.delenv(name, raising=False)
    config_dir = tmp_path / "config"
    monkeypatch.setenv("TAGLINC_GOOGLE_ADS_CONFIG_DIR", str(config_dir))
    # Make sure no real Google ADC is picked up by accident.
    monkeypatch.setenv("GOOGLE_APPLICATION_CREDENTIALS", str(tmp_path / "no-adc.json"))
    return config_dir


@pytest.fixture
def client_secrets_file(tmp_path: Path) -> Path:
    path = tmp_path / "client_secret.json"
    installed = {
        "client_id": CANARY_CLIENT_ID,
        "client_secret": CANARY_CLIENT_SECRET,
        "auth_uri": "https://accounts.google.com/o/oauth2/auth",
        "token_uri": "https://oauth2.googleapis.com/token",
        "redirect_uris": ["http://localhost"],
    }
    path.write_text(json.dumps({"installed": installed}), encoding="utf-8")
    return path
