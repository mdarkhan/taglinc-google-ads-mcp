"""The shared write-safety pipeline (guarded_write), exercised through a toy tool.

The Google Ads write tools arrive in ADS-6; this keeps the pipeline itself tested now:
preview → single-use token bound to params and current state → acknowledgement → a
person's approval → audit log.

No ``from __future__ import annotations`` here: the toy tool's parameter annotations are
resolved at runtime by the MCP SDK, as in ``tools/write.py``.
"""

from pathlib import Path
from typing import Any

import mcp.types as mt
import pytest
from mcp.server.mcpserver import MCPServer
from pydantic import SecretStr

from taglinc_google_ads_mcp.api import AdsApiError
from taglinc_google_ads_mcp.auth import AuthManager
from taglinc_google_ads_mcp.auth.store import CredentialStore, MemoryBackend, StoredCredential
from taglinc_google_ads_mcp.config import load_settings
from taglinc_google_ads_mcp.models import WriteOutput
from taglinc_google_ads_mcp.safety import AuditLog
from taglinc_google_ads_mcp.tools._common import ToolContext
from taglinc_google_ads_mcp.tools.write import (
    Acknowledge,
    Human,
    Plan,
    Token,
    approval_message,
    guarded_write,
)
from tests.ads_helpers import audit_outcomes, call, error_of, fake_client, preview_then_apply

TOOL = "toy_set_budget"


def toy_server(
    config_dir: Path,
    state: dict[str, Any],
    *,
    env: dict[str, str] | None = None,
    auth: AuthManager | None = None,
    needs_ack: bool = False,
    fail_with: AdsApiError | None = None,
) -> MCPServer:
    settings = load_settings({"TAGLINC_GOOGLE_ADS_CONFIG_DIR": str(config_dir), **(env or {})})
    ctx = ToolContext(
        settings=settings, client=fake_client(), auth=auth, audit=AuditLog(config_dir)
    )
    server = MCPServer(name="toy")

    @server.tool(name=TOOL)
    async def toy_set_budget(
        amount: int,
        confirmation_token: Token = None,
        acknowledge_risk: Acknowledge = False,
        human: Human = None,
    ) -> WriteOutput:
        def plan() -> Plan:
            current = state["amount"]
            if amount == current:
                return Plan(target="budgets/1", changes={}, no_change=True)
            return Plan(
                target="budgets/1",
                changes={"amount": {"before": current, "after": amount}},
                warnings=["Spend changes."],
                needs_ack=needs_ack,
                bind={"amount": current},
            )

        def apply() -> dict[str, Any]:
            if fail_with is not None:
                raise fail_with
            state["amount"] = amount
            return {"amount": amount}

        return await guarded_write(
            ctx,
            human,
            tool=TOOL,
            params={"amount": amount},
            plan_fn=plan,
            apply_fn=apply,
            token=confirmation_token,
            acknowledge=acknowledge_risk,
        )

    return server


async def test_preview_then_apply_with_dialog_approval(tmp_path: Path, dialog: Any) -> None:
    state = {"amount": 10}
    preview, applied = await preview_then_apply(toy_server(tmp_path, state), TOOL, {"amount": 20})
    assert preview["status"] == "preview"
    assert preview["changes"] == {"amount": {"before": 10, "after": 20}}
    assert preview["source"] == "google_ads"
    assert applied.structured_content["status"] == "applied"
    assert applied.structured_content["human_confirmation"] == "dialog"
    assert state["amount"] == 20
    assert len(dialog.asked) == 1
    assert "Google Ads account" in dialog.asked[0][1]
    assert audit_outcomes(tmp_path) == ["pending", "applied"]


async def test_preview_alone_changes_nothing(tmp_path: Path) -> None:
    state = {"amount": 10}
    out = (await call(toy_server(tmp_path, state), TOOL, {"amount": 20})).structured_content
    assert out["confirmation_token"]
    assert "end your turn" in out["next_step"]
    assert state["amount"] == 10
    assert audit_outcomes(tmp_path) == []


async def test_no_change(tmp_path: Path) -> None:
    out = await call(toy_server(tmp_path, {"amount": 10}), TOOL, {"amount": 10})
    assert out.structured_content["status"] == "no_change"


async def test_token_is_single_use_and_bound_to_params(tmp_path: Path) -> None:
    state = {"amount": 10}
    server = toy_server(tmp_path, state)
    preview = (await call(server, TOOL, {"amount": 20})).structured_content
    token = preview["confirmation_token"]
    other = await call(server, TOOL, {"amount": 30, "confirmation_token": token})
    assert "doesn't match" in error_of(other)["message"]
    assert state["amount"] == 10


async def test_token_reuse_is_refused(tmp_path: Path) -> None:
    state = {"amount": 10}
    server = toy_server(tmp_path, state)
    preview = (await call(server, TOOL, {"amount": 20})).structured_content
    args = {"amount": 20, "confirmation_token": preview["confirmation_token"]}
    assert (await call(server, TOOL, args)).is_error is False
    state["amount"] = 10  # same state again, but the token was already used
    assert "already used" in error_of(await call(server, TOOL, args))["message"]


async def test_state_change_after_preview_invalidates_token(tmp_path: Path) -> None:
    state = {"amount": 10}
    server = toy_server(tmp_path, state)
    preview = (await call(server, TOOL, {"amount": 20})).structured_content
    state["amount"] = 15  # someone changed the budget in Google Ads meanwhile
    result = await call(
        server, TOOL, {"amount": 20, "confirmation_token": preview["confirmation_token"]}
    )
    assert "doesn't match" in error_of(result)["message"]
    assert state["amount"] == 15


async def test_risky_change_needs_acknowledgement(tmp_path: Path) -> None:
    state = {"amount": 10}
    server = toy_server(tmp_path, state, needs_ack=True)
    preview = (await call(server, TOOL, {"amount": 20})).structured_content
    assert preview["requires_acknowledgement"] is True
    args = {"amount": 20, "confirmation_token": preview["confirmation_token"]}
    assert "acknowledge_risk=true" in error_of(await call(server, TOOL, args))["message"]
    applied = await call(server, TOOL, {**args, "acknowledge_risk": True})
    assert applied.structured_content["status"] == "applied"


async def test_declined_dialog_changes_nothing(tmp_path: Path, dialog: Any) -> None:
    dialog.answer = "declined"
    state = {"amount": 10}
    _, applied = await preview_then_apply(toy_server(tmp_path, state), TOOL, {"amount": 20})
    assert applied.is_error is True
    assert "declined" in applied.content[0].text
    assert state["amount"] == 10
    assert audit_outcomes(tmp_path) == ["declined"]


async def test_no_way_to_ask_a_person_refuses(tmp_path: Path, dialog: Any) -> None:
    dialog.answer = "unavailable"
    state = {"amount": 10}
    _, applied = await preview_then_apply(toy_server(tmp_path, state), TOOL, {"amount": 20})
    error = error_of(applied)
    assert error["kind"] == "permission"
    assert "TAGLINC_GOOGLE_ADS_WRITE_APPROVAL=agent" in error["hint"]
    assert state["amount"] == 10


async def test_agent_mode_skips_the_dialog(tmp_path: Path, dialog: Any) -> None:
    server = toy_server(
        tmp_path, {"amount": 10}, env={"TAGLINC_GOOGLE_ADS_WRITE_APPROVAL": "agent"}
    )
    _, applied = await preview_then_apply(server, TOOL, {"amount": 20})
    assert applied.structured_content["human_confirmation"] == "agent_only"
    assert dialog.asked == []


async def test_elicitation_approves(tmp_path: Path, dialog: Any) -> None:
    asked: list[str] = []

    async def approve(context: Any, params: mt.ElicitRequestParams) -> mt.ElicitResult:
        asked.append(params.message)
        return mt.ElicitResult(action="accept", content={"confirm": True})

    _, applied = await preview_then_apply(
        toy_server(tmp_path, {"amount": 10}),
        TOOL,
        {"amount": 20},
        client_kw={"elicitation_callback": approve},
    )
    assert len(asked) == 1
    assert "Google Ads account" in asked[0]
    assert applied.structured_content["human_confirmation"] == "elicitation"
    assert dialog.asked == []


async def test_elicitation_declined_by_answer(tmp_path: Path) -> None:
    async def answer(context: Any, params: mt.ElicitRequestParams) -> mt.ElicitResult:
        return mt.ElicitResult(action="accept", content={"confirm": False})

    state = {"amount": 10}
    _, applied = await preview_then_apply(
        toy_server(tmp_path, state),
        TOOL,
        {"amount": 20},
        client_kw={"elicitation_callback": answer},
    )
    assert applied.is_error is True
    assert state["amount"] == 10


@pytest.mark.parametrize("kind", ["timeout", "invalid_argument"])
async def test_failed_apply_is_audited(tmp_path: Path, kind: str) -> None:
    server = toy_server(tmp_path, {"amount": 10}, fail_with=AdsApiError(kind, "boom"))  # type: ignore[arg-type]
    _, applied = await preview_then_apply(server, TOOL, {"amount": 20})
    error = error_of(applied)
    assert error["kind"] == kind
    if kind == "timeout":
        assert "may or may not have been applied" in error["hint"]
    assert audit_outcomes(tmp_path) == ["pending", "failed"]


async def test_missing_scope_requires_relogin(tmp_path: Path) -> None:
    settings = load_settings({"TAGLINC_GOOGLE_ADS_CONFIG_DIR": str(tmp_path)})
    store = CredentialStore(MemoryBackend(), tmp_path)
    store.put(
        "default",
        StoredCredential(
            kind="oauth_user",
            scopes=["https://www.googleapis.com/auth/analytics.readonly"],
            client_id="cid",
            client_secret=SecretStr("s"),
            refresh_token=SecretStr("r"),
        ),
    )
    server = toy_server(tmp_path, {"amount": 10}, auth=AuthManager(settings, store=store))
    error = error_of(await call(server, TOOL, {"amount": 20}))
    assert error["kind"] == "auth"
    assert "adwords" in error["message"]


async def test_unwritable_audit_log_blocks_the_change(tmp_path: Path) -> None:
    config_file = tmp_path / "config-is-a-file"
    config_file.write_text("x", encoding="utf-8")
    state = {"amount": 10}
    _, applied = await preview_then_apply(toy_server(config_file, state), TOOL, {"amount": 20})
    assert "change was not made" in error_of(applied)["message"]
    assert state["amount"] == 10


async def test_demo_mode_labels_writes(tmp_path: Path) -> None:
    server = toy_server(tmp_path, {"amount": 10}, env={"TAGLINC_GOOGLE_ADS_DEMO": "1"})
    out = (await call(server, TOOL, {"amount": 20})).structured_content
    assert out["warnings"][0].startswith("DEMO MODE")
    assert "not Google Ads" in out["warnings"][0]


def test_approval_message_lists_change_and_irreversibility() -> None:
    plan = Plan(
        target="campaigns/1",
        changes={"status": {"before": "PAUSED", "after": "REMOVED"}},
        warnings=["Removed campaigns can't be re-enabled."],
        irreversible=True,
    )
    text = approval_message("ads_remove_campaign", plan, demo=True)
    assert "Google Ads account" in text
    assert "can't be undone" in text
    assert "Demo mode" in text
    assert "REMOVED" in text
