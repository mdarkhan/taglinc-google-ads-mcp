from __future__ import annotations

import io
import logging

import pytest

from taglinc_google_ads_mcp._logging import RedactingFilter, configure_logging, redact

# Fake values shaped like real credentials. None of these are real secrets.
FAKE_ACCESS = "ya29.a0FAKEFAKEFAKEFAKE_token-value"
FAKE_REFRESH = "1//0gFAKEFAKEFAKEFAKEFAKE"


@pytest.mark.parametrize(
    "text",
    [
        f"access_token={FAKE_ACCESS}",
        f'{{"refresh_token": "{FAKE_REFRESH}"}}',
        "client_secret: GOCSPX-fakefakefake",
        "Authorization: Bearer abc.def.ghi",
        f"token leaked inline {FAKE_ACCESS} here",
        f"bare refresh {FAKE_REFRESH}",
        "developer_token=FAKEDEVTOKEN123",
    ],
)
def test_redact_masks_secrets(text: str) -> None:
    cleaned = redact(text)
    assert "[REDACTED]" in cleaned
    for secret in (FAKE_ACCESS, FAKE_REFRESH, "GOCSPX-fakefakefake", "abc.def.ghi", "FAKEDEVTOKEN"):
        assert secret not in cleaned


def test_redact_leaves_normal_text() -> None:
    text = "property properties/123 returned 42 rows"
    assert redact(text) == text


def test_filter_redacts_formatted_args() -> None:
    record = logging.LogRecord("x", logging.INFO, __file__, 1, "got %s", (FAKE_ACCESS,), None)
    assert RedactingFilter().filter(record) is True
    assert FAKE_ACCESS not in record.getMessage()


def test_configure_logging_writes_to_stderr_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_err, fake_out = io.StringIO(), io.StringIO()
    monkeypatch.setattr("sys.stderr", fake_err)
    monkeypatch.setattr("sys.stdout", fake_out)
    logger = logging.getLogger("taglinc_google_ads_mcp")
    for handler in list(logger.handlers):
        logger.removeHandler(handler)

    logger = configure_logging("INFO")
    configure_logging("INFO")  # idempotent: no duplicate handler
    logger.info("hello %s", FAKE_REFRESH)

    assert len(logger.handlers) == 1
    assert fake_out.getvalue() == ""
    assert "hello [REDACTED]" in fake_err.getvalue()
    assert FAKE_REFRESH not in fake_err.getvalue()
    for handler in list(logger.handlers):
        logger.removeHandler(handler)
