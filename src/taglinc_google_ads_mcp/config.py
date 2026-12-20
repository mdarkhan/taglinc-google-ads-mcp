"""Runtime configuration read from environment variables.

Only non-secret settings live here. Credentials are never read from the
environment by this module; they are stored in the OS keyring.
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Final, Literal

from platformdirs import user_config_dir


class Capability(StrEnum):
    """Tool capability groups. Only enabled groups are registered with the server."""

    READ = "read"
    ANALYZE = "analyze"
    CREATE = "create"
    UPDATE = "update"
    BUDGET = "budget"
    ACTIVATE = "activate"
    DELETE = "delete"


DEFAULT_CAPABILITIES: Final = frozenset({Capability.READ, Capability.ANALYZE})
LOG_LEVELS: Final = ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL")

ENV_PROFILE: Final = "TAGLINC_GOOGLE_ADS_PROFILE"
ENV_CAPABILITIES: Final = "TAGLINC_GOOGLE_ADS_CAPABILITIES"
ENV_DEFAULT_CUSTOMER: Final = "TAGLINC_GOOGLE_ADS_DEFAULT_CUSTOMER_ID"
ENV_LOGIN_CUSTOMER: Final = "TAGLINC_GOOGLE_ADS_LOGIN_CUSTOMER_ID"
ENV_REQUESTS_PER_MINUTE: Final = "TAGLINC_GOOGLE_ADS_REQUESTS_PER_MINUTE"
ENV_DAILY_OPERATION_LIMIT: Final = "TAGLINC_GOOGLE_ADS_DAILY_OPERATION_LIMIT"
# Developer tokens were retired by Google on 2026-09-09 (access levels now belong to the
# Google Cloud project). These names are only checked so `doctor` can say they're ignored;
# their values are never read into memory.
DEVELOPER_TOKEN_ENV_NAMES: Final = (
    "TAGLINC_GOOGLE_ADS_DEVELOPER_TOKEN",
    "GOOGLE_ADS_DEVELOPER_TOKEN",
)
ENV_DEMO: Final = "TAGLINC_GOOGLE_ADS_DEMO"
ENV_LOG_LEVEL: Final = "TAGLINC_LOG_LEVEL"
ENV_CREDENTIAL_STORE: Final = "TAGLINC_GOOGLE_ADS_CREDENTIAL_STORE"
ENV_CONFIG_DIR: Final = "TAGLINC_GOOGLE_ADS_CONFIG_DIR"
ENV_WRITE_APPROVAL: Final = "TAGLINC_GOOGLE_ADS_WRITE_APPROVAL"

APP_NAME: Final = "taglinc-google-ads-mcp"
CredentialStoreKind = Literal["keyring", "file"]
# dialog: a person approves each change (client form or native dialog). agent: the agent's
# confirmation token is enough. Only for setups with no screen, chosen deliberately.
WriteApproval = Literal["dialog", "agent"]
_STORE_KINDS: Final = ("keyring", "file")

_PROFILE_RE: Final = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
# Google Ads customer IDs: 10 digits, shown in the UI as 123-456-7890.
_CUSTOMER_ID_RE: Final = re.compile(r"^[0-9]{10}$")
_CUSTOMER_SEPARATORS: Final = re.compile(r"[\s-]")
# Client-side pacing only. Google Ads limits requests per customer and per project with
# its own token buckets and an operations-per-day cap set by the project's access level.
DEFAULT_REQUESTS_PER_MINUTE: Final = 60
MAX_REQUESTS_PER_MINUTE: Final = 6_000
_TRUE: Final = frozenset({"1", "true", "yes", "on"})
_FALSE: Final = frozenset({"0", "false", "no", "off", ""})


def default_config_dir() -> Path:
    """Per-user config directory (non-secret metadata; file credential store if opted in)."""
    return Path(user_config_dir(APP_NAME, appauthor=False))


class ConfigError(ValueError):
    """Raised when a configuration value is invalid. Messages never echo secrets."""


@dataclass(frozen=True, slots=True)
class Settings:
    profile: str = "default"
    capabilities: frozenset[Capability] = DEFAULT_CAPABILITIES
    default_customer_id: str | None = None
    login_customer_id: str | None = None
    requests_per_minute: int = DEFAULT_REQUESTS_PER_MINUTE
    daily_operation_limit: int = 0  # 0 = no cap set by the user
    developer_token_set: bool = False  # only that a name is set; never the value
    demo: bool = False
    log_level: str = "INFO"
    credential_store: CredentialStoreKind = "keyring"
    config_dir: Path = field(default_factory=default_config_dir)
    write_approval: WriteApproval = "dialog"

    @property
    def writes_enabled(self) -> bool:
        return bool(self.capabilities - DEFAULT_CAPABILITIES)


def validate_profile(profile: str) -> str:
    if not _PROFILE_RE.fullmatch(profile):
        raise ConfigError(
            "Profile names may contain letters, digits, '.', '_' and '-' (max 64 characters)."
        )
    return profile


def parse_capabilities(raw: str) -> frozenset[Capability]:
    """Parse a comma-separated capability list such as ``"read,analyze"``."""
    items = [part.strip().lower() for part in raw.split(",") if part.strip()]
    if not items:
        raise ConfigError(f"{ENV_CAPABILITIES} must list at least one capability group.")
    valid = {c.value for c in Capability}
    unknown = sorted(set(items) - valid)
    if unknown:
        raise ConfigError(
            f"Unknown capability group(s) in {ENV_CAPABILITIES}: {', '.join(unknown)}. "
            f"Valid groups: {', '.join(c.value for c in Capability)}."
        )
    caps = frozenset(Capability(i) for i in items)
    if Capability.READ not in caps:
        raise ConfigError(f"{ENV_CAPABILITIES} must include 'read'.")
    return caps


def parse_bool(name: str, raw: str) -> bool:
    value = raw.strip().lower()
    if value in _TRUE:
        return True
    if value in _FALSE:
        return False
    raise ConfigError(f"{name} must be one of 1/0, true/false, yes/no, on/off.")


def normalize_customer_id(raw: str) -> str:
    """Accept ``1234567890``, ``123-456-7890`` or ``customers/1234567890``; return 10 digits."""
    value = raw.strip()
    value = value.removeprefix("customers/")
    value = _CUSTOMER_SEPARATORS.sub("", value)
    if not _CUSTOMER_ID_RE.fullmatch(value):
        raise ConfigError(
            "Google Ads customer IDs have 10 digits, e.g. 123-456-7890 or 1234567890."
        )
    return value


def parse_requests_per_minute(raw: str) -> int:
    try:
        value = int(raw.strip())
    except ValueError:
        raise ConfigError(f"{ENV_REQUESTS_PER_MINUTE} must be a whole number.") from None
    if not 1 <= value <= MAX_REQUESTS_PER_MINUTE:
        raise ConfigError(
            f"{ENV_REQUESTS_PER_MINUTE} must be between 1 and {MAX_REQUESTS_PER_MINUTE}."
        )
    return value


def load_settings(env: Mapping[str, str] | None = None) -> Settings:
    """Build :class:`Settings` from environment variables (``os.environ`` by default)."""
    source = os.environ if env is None else env

    profile = source.get(ENV_PROFILE, "default").strip() or "default"
    try:
        validate_profile(profile)
    except ConfigError as exc:
        raise ConfigError(f"{ENV_PROFILE}: {exc}") from None

    caps_raw = source.get(ENV_CAPABILITIES)
    capabilities = DEFAULT_CAPABILITIES if caps_raw is None else parse_capabilities(caps_raw)

    default_customer_id = _optional_customer(source, ENV_DEFAULT_CUSTOMER)
    login_customer_id = _optional_customer(source, ENV_LOGIN_CUSTOMER)

    rate_raw = source.get(ENV_REQUESTS_PER_MINUTE, "").strip()
    requests_per_minute = (
        parse_requests_per_minute(rate_raw) if rate_raw else DEFAULT_REQUESTS_PER_MINUTE
    )
    limit_raw = source.get(ENV_DAILY_OPERATION_LIMIT, "").strip()
    daily_operation_limit = parse_daily_operation_limit(limit_raw) if limit_raw else 0
    developer_token_set = any(source.get(name, "").strip() for name in DEVELOPER_TOKEN_ENV_NAMES)

    demo = parse_bool(ENV_DEMO, source.get(ENV_DEMO, "0"))

    log_level = source.get(ENV_LOG_LEVEL, "INFO").strip().upper() or "INFO"
    if log_level not in LOG_LEVELS:
        raise ConfigError(f"{ENV_LOG_LEVEL} must be one of {', '.join(LOG_LEVELS)}.")

    store = source.get(ENV_CREDENTIAL_STORE, "keyring").strip().lower() or "keyring"
    if store not in _STORE_KINDS:
        raise ConfigError(f"{ENV_CREDENTIAL_STORE} must be 'keyring' (default) or 'file'.")

    config_dir_raw = source.get(ENV_CONFIG_DIR, "").strip()
    config_dir = Path(config_dir_raw).expanduser() if config_dir_raw else default_config_dir()

    approval = source.get(ENV_WRITE_APPROVAL, "dialog").strip().lower() or "dialog"
    if approval not in ("dialog", "agent"):
        raise ConfigError(f"{ENV_WRITE_APPROVAL} must be 'dialog' (default) or 'agent'.")

    return Settings(
        profile=profile,
        capabilities=capabilities,
        default_customer_id=default_customer_id,
        login_customer_id=login_customer_id,
        requests_per_minute=requests_per_minute,
        daily_operation_limit=daily_operation_limit,
        developer_token_set=developer_token_set,
        demo=demo,
        log_level=log_level,
        credential_store="file" if store == "file" else "keyring",
        config_dir=config_dir,
        write_approval="agent" if approval == "agent" else "dialog",
    )


def parse_daily_operation_limit(raw: str) -> int:
    try:
        value = int(raw)
    except ValueError:
        raise ConfigError(f"{ENV_DAILY_OPERATION_LIMIT} must be a whole number.") from None
    if not 0 <= value <= 10_000_000:
        raise ConfigError(f"{ENV_DAILY_OPERATION_LIMIT} must be between 0 (no cap) and 10000000.")
    return value


def _optional_customer(source: Mapping[str, str], name: str) -> str | None:
    raw = source.get(name, "").strip()
    if not raw:
        return None
    try:
        return normalize_customer_id(raw)
    except ConfigError as exc:
        raise ConfigError(f"{name}: {exc}") from None
