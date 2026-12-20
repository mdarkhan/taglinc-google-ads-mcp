"""Logging for an MCP server: stderr only, with secret redaction.

STDOUT is reserved for the MCP protocol when running over STDIO, so every
handler installed here writes to stderr. A redaction filter masks values that
look like credentials before any record is emitted.
"""

from __future__ import annotations

import logging
import re
import sys
from typing import Final

LOGGER_NAME: Final = "taglinc_google_ads_mcp"

_REDACTED: Final = "[REDACTED]"

# key=value / "key": "value" pairs whose value must never be logged.
_SENSITIVE_KEYS: Final = (
    "access_token",
    "refresh_token",
    "id_token",
    "client_secret",
    "authorization",
    "api_key",
    "password",
    "developer_token",
    "appsecret_proof",
)
_KEY_VALUE_RE: Final = re.compile(
    r"(?P<key>[\"']?(?:" + "|".join(_SENSITIVE_KEYS) + r")[\"']?\s*[:=]\s*)"
    r"(?P<quote>[\"']?)(?P<value>[^\s\"',}]+)",
    re.IGNORECASE,
)
_BEARER_RE: Final = re.compile(r"(?i)\bbearer\s+[A-Za-z0-9\-._~+/]+=*")
# Google OAuth token shapes: ya29.* access tokens, 1//* refresh tokens.
_GOOGLE_TOKEN_RE: Final = re.compile(r"\b(?:ya29\.[A-Za-z0-9\-_]+|1//[A-Za-z0-9\-_]{10,})")


def redact(text: str) -> str:
    """Return ``text`` with credential-looking values replaced by a marker."""
    # Bearer first: otherwise "Authorization: Bearer <tok>" would mask only the
    # word "Bearer" via the key/value rule and leave the token visible.
    text = _BEARER_RE.sub(f"Bearer {_REDACTED}", text)
    text = _KEY_VALUE_RE.sub(lambda m: f"{m['key']}{m['quote']}{_REDACTED}", text)
    return _GOOGLE_TOKEN_RE.sub(_REDACTED, text)


class RedactingFilter(logging.Filter):
    """Masks secrets in the fully formatted message of every record."""

    def filter(self, record: logging.LogRecord) -> bool:
        message = record.getMessage()
        cleaned = redact(message)
        if cleaned != message:
            record.msg = cleaned
            record.args = None
        return True


def configure_logging(level: str = "INFO") -> logging.Logger:
    """Send this package's logs to stderr through the redaction filter.

    Safe to call more than once; handlers are not duplicated.
    """
    logger = logging.getLogger(LOGGER_NAME)
    logger.setLevel(level)
    logger.propagate = False
    if not any(getattr(h, "_taglinc", False) for h in logger.handlers):
        handler = logging.StreamHandler(stream=sys.stderr)
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
        handler.addFilter(RedactingFilter())
        handler._taglinc = True  # type: ignore[attr-defined]
        logger.addHandler(handler)
    # httpx logs every request URL at INFO; keep stderr quiet unless debugging.
    logging.getLogger("httpx").setLevel(logging.DEBUG if level == "DEBUG" else logging.WARNING)
    return logger


def get_logger(name: str | None = None) -> logging.Logger:
    """Return the package logger or a child of it."""
    return logging.getLogger(LOGGER_NAME if name is None else f"{LOGGER_NAME}.{name}")
