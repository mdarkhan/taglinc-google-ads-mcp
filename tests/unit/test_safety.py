from __future__ import annotations

import stat
import sys
from pathlib import Path

import pytest

from taglinc_google_ads_mcp.safety import (
    AuditError,
    AuditLog,
    ConfirmationError,
    ConfirmationManager,
)
from tests.conftest import CANARY_REFRESH

PARAMS = {"property": "properties/1", "parameter_name": "plan", "scope": "EVENT"}


class Clock:
    def __init__(self) -> None:
        self.now = 1_000_000.0

    def __call__(self) -> float:
        return self.now


def test_token_roundtrip_and_single_use() -> None:
    manager = ConfirmationManager()
    token, expires = manager.issue("create", PARAMS)
    assert expires > 0
    manager.verify(token, "create", dict(PARAMS))
    with pytest.raises(ConfirmationError, match="already used"):
        manager.verify(token, "create", PARAMS)


def test_token_bound_to_params_and_action() -> None:
    manager = ConfirmationManager()
    token, _ = manager.issue("create", PARAMS)
    with pytest.raises(ConfirmationError, match="doesn't match"):
        manager.verify(token, "create", {**PARAMS, "scope": "USER"})
    with pytest.raises(ConfirmationError, match="doesn't match"):
        manager.verify(token, "archive", PARAMS)
    # The failed attempts didn't consume it.
    manager.verify(token, "create", PARAMS)


def test_param_order_does_not_matter() -> None:
    manager = ConfirmationManager()
    token, _ = manager.issue("create", PARAMS)
    manager.verify(token, "create", dict(reversed(list(PARAMS.items()))))


def test_token_expires() -> None:
    clock = Clock()
    manager = ConfirmationManager(ttl_s=600, clock=clock)
    token, _ = manager.issue("create", PARAMS)
    clock.now += 601
    with pytest.raises(ConfirmationError, match="expired"):
        manager.verify(token, "create", PARAMS)


@pytest.mark.parametrize("token", ["", "abc", "a.b.c", "a.123", "a.12x.sig"])
def test_malformed_tokens(token: str) -> None:
    with pytest.raises(ConfirmationError):
        ConfirmationManager().verify(token, "create", PARAMS)


def test_tokens_do_not_survive_a_new_manager() -> None:
    token, _ = ConfirmationManager().issue("create", PARAMS)
    with pytest.raises(ConfirmationError, match="doesn't match"):
        ConfirmationManager().verify(token, "create", PARAMS)


def test_forged_expiry_is_rejected() -> None:
    clock = Clock()
    manager = ConfirmationManager(clock=clock)
    token, expires = manager.issue("create", PARAMS)
    nonce, _, signature = token.split(".")
    with pytest.raises(ConfirmationError, match="doesn't match"):
        manager.verify(f"{nonce}.{expires + 10_000}.{signature}", "create", PARAMS)


def test_used_nonces_are_pruned_after_expiry() -> None:
    clock = Clock()
    manager = ConfirmationManager(ttl_s=10, clock=clock)
    token, _ = manager.issue("create", PARAMS)
    manager.verify(token, "create", PARAMS)
    clock.now += 11
    manager.issue("create", PARAMS)
    with pytest.raises(ConfirmationError, match="expired"):
        manager.verify(token, "create", PARAMS)


# ---- audit log ------------------------------------------------------------------------
def test_audit_log_appends_jsonl(tmp_path: Path) -> None:
    log = AuditLog(tmp_path)
    entry_id = log.record(
        outcome="pending", profile="default", tool="t", target="x", params={"a": 1}
    )
    log.record(
        outcome="applied", profile="default", tool="t", target="x", params={}, audit_id=entry_id
    )
    entries = log.read()
    assert [e["outcome"] for e in entries] == ["pending", "applied"]
    assert entries[0]["id"] == entries[1]["id"] == entry_id
    assert entries[0]["params"] == {"a": 1}


def test_audit_log_redacts_secrets(tmp_path: Path) -> None:
    log = AuditLog(tmp_path)
    log.record(
        outcome="failed",
        profile="default",
        tool="t",
        target="x",
        params={"note": f"refresh_token={CANARY_REFRESH}"},
    )
    assert CANARY_REFRESH not in log.path.read_text(encoding="utf-8")


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX permissions")
def test_audit_log_is_owner_only(tmp_path: Path) -> None:
    log = AuditLog(tmp_path)
    log.record(outcome="pending", profile="p", tool="t", target="x", params={})
    assert stat.S_IMODE(log.path.stat().st_mode) == 0o600


def test_audit_log_unwritable_raises(tmp_path: Path) -> None:
    blocker = tmp_path / "not-a-dir"
    blocker.write_text("x", encoding="utf-8")
    with pytest.raises(AuditError):
        AuditLog(blocker).record(outcome="pending", profile="p", tool="t", target="x", params={})


def test_audit_read_missing_file(tmp_path: Path) -> None:
    assert AuditLog(tmp_path).read() == []
