from __future__ import annotations

import pytest

from taglinc_google_ads_mcp.config import (
    DEFAULT_CAPABILITIES,
    Capability,
    ConfigError,
    load_settings,
    normalize_customer_id,
    parse_capabilities,
)


def test_defaults_are_read_only() -> None:
    settings = load_settings({})
    assert settings.profile == "default"
    assert settings.capabilities == DEFAULT_CAPABILITIES
    assert settings.writes_enabled is False
    assert settings.demo is False
    assert settings.default_customer_id is None
    assert settings.login_customer_id is None
    assert settings.requests_per_minute == 60
    assert settings.developer_token_set is False
    assert settings.log_level == "INFO"


def test_parse_capabilities_normalizes_case_space_and_duplicates() -> None:
    caps = parse_capabilities(" READ, analyze ,read,create ")
    assert caps == {Capability.READ, Capability.ANALYZE, Capability.CREATE}


@pytest.mark.parametrize("raw", ["", " , ", "read,deploy", "analyze"])
def test_parse_capabilities_rejects_invalid(raw: str) -> None:
    with pytest.raises(ConfigError):
        parse_capabilities(raw)


def test_write_groups_enable_writes() -> None:
    settings = load_settings({"TAGLINC_GOOGLE_ADS_CAPABILITIES": "read,analyze,update"})
    assert settings.writes_enabled is True


@pytest.mark.parametrize("group", ["budget", "activate", "delete"])
def test_risky_groups_are_their_own_groups(group: str) -> None:
    settings = load_settings({"TAGLINC_GOOGLE_ADS_CAPABILITIES": f"read,{group}"})
    assert Capability(group) in settings.capabilities
    assert settings.writes_enabled is True


def test_publish_group_does_not_exist() -> None:
    with pytest.raises(ConfigError, match="publish"):
        parse_capabilities("read,publish")


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("1234567890", "1234567890"),
        (" 123-456-7890 ", "1234567890"),
        ("customers/1234567890", "1234567890"),
        ("123 456 7890", "1234567890"),
    ],
)
def test_normalize_customer_id(raw: str, expected: str) -> None:
    assert normalize_customer_id(raw) == expected


@pytest.mark.parametrize(
    "raw",
    ["abc", "123", "12345678901", "customers/../1234567890", "123-456-789x", ""],
)
def test_normalize_customer_id_rejects_bad_values(raw: str) -> None:
    with pytest.raises(ConfigError):
        normalize_customer_id(raw)


@pytest.mark.parametrize(("raw", "expected"), [("1", True), ("TRUE", True), ("off", False)])
def test_demo_flag(raw: str, expected: bool) -> None:
    assert load_settings({"TAGLINC_GOOGLE_ADS_DEMO": raw}).demo is expected


def test_demo_flag_rejects_garbage() -> None:
    with pytest.raises(ConfigError):
        load_settings({"TAGLINC_GOOGLE_ADS_DEMO": "maybe"})


@pytest.mark.parametrize("profile", ["../etc", "a b", "-leading", "x" * 65])
def test_profile_name_validated(profile: str) -> None:
    with pytest.raises(ConfigError):
        load_settings({"TAGLINC_GOOGLE_ADS_PROFILE": profile})


def test_log_level_validated_and_uppercased() -> None:
    assert load_settings({"TAGLINC_LOG_LEVEL": "debug"}).log_level == "DEBUG"
    with pytest.raises(ConfigError):
        load_settings({"TAGLINC_LOG_LEVEL": "verbose"})


def test_customer_ids_loaded_and_normalized() -> None:
    settings = load_settings(
        {
            "TAGLINC_GOOGLE_ADS_DEFAULT_CUSTOMER_ID": "123-456-7890",
            "TAGLINC_GOOGLE_ADS_LOGIN_CUSTOMER_ID": "9876543210",
        }
    )
    assert settings.default_customer_id == "1234567890"
    assert settings.login_customer_id == "9876543210"


@pytest.mark.parametrize(
    "name", ["TAGLINC_GOOGLE_ADS_DEFAULT_CUSTOMER_ID", "TAGLINC_GOOGLE_ADS_LOGIN_CUSTOMER_ID"]
)
def test_customer_id_error_names_the_variable(name: str) -> None:
    with pytest.raises(ConfigError, match=name):
        load_settings({name: "properties/1"})


@pytest.mark.parametrize(
    "name", ["TAGLINC_GOOGLE_ADS_DEVELOPER_TOKEN", "GOOGLE_ADS_DEVELOPER_TOKEN"]
)
def test_developer_token_is_noticed_but_never_stored(name: str) -> None:
    settings = load_settings({name: "CANARYdevTOKENmustNEVERleak"})
    assert settings.developer_token_set is True
    assert "CANARYdevTOKEN" not in repr(settings)


@pytest.mark.parametrize(
    ("raw", "ok"), [("25", True), ("0", False), ("x", False), ("99999", False)]
)
def test_requests_per_minute(raw: str, ok: bool) -> None:
    env = {"TAGLINC_GOOGLE_ADS_REQUESTS_PER_MINUTE": raw}
    if ok:
        assert load_settings(env).requests_per_minute == int(raw)
    else:
        with pytest.raises(ConfigError):
            load_settings(env)


@pytest.mark.parametrize(("raw", "expected"), [("", 0), ("0", 0), ("2000", 2000)])
def test_daily_operation_limit(raw: str, expected: int) -> None:
    env = {"TAGLINC_GOOGLE_ADS_DAILY_OPERATION_LIMIT": raw}
    assert load_settings(env).daily_operation_limit == expected


@pytest.mark.parametrize("raw", ["-1", "x", "99999999"])
def test_daily_operation_limit_rejects(raw: str) -> None:
    with pytest.raises(ConfigError, match="TAGLINC_GOOGLE_ADS_DAILY_OPERATION_LIMIT"):
        load_settings({"TAGLINC_GOOGLE_ADS_DAILY_OPERATION_LIMIT": raw})
