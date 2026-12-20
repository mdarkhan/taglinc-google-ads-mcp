"""Write safety pipeline shared by the CREATE / UPDATE / BUDGET / ACTIVATE / DELETE tools.

Every change follows the same flow:

1. Call without ``confirmation_token`` → a preview (what will change, warnings) and a
   single-use token valid for 10 minutes. Nothing changes. Google Ads previews also run
   the mutation with ``validateOnly`` so Google checks it first (ADS-6).
2. Call again with the same parameters and the token → a *person* approves, then the
   change is applied.
   - Budget changes, status changes (enable/pause) and removals also need
     ``acknowledge_risk=true``.
   - The token alone isn't enough: the agent receives it, and live testing showed an
     agent confirming its own preview without asking. A person approves through the
     client's own form (MCP elicitation) or a native dialog on their computer
     (``safety/approval.py``). If neither is possible the change is refused, unless the
     user deliberately set ``TAGLINC_GOOGLE_ADS_WRITE_APPROVAL=agent``.
   - Tokens are bound to the item's current state (e.g. budget amount, status): if
     anything changes after the preview, the token no longer matches.
3. A ``pending`` audit entry is written before the change; the outcome is recorded after.

The Google Ads write tools themselves live in ``tools/write_tools.py``.

This module deliberately does not use ``from __future__ import annotations``: tool
factories build parameter annotations at runtime.
"""

import json
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Annotated, Any, Final, Literal

import anyio.to_thread
from mcp.server.mcpserver import Context, Elicit, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.mcpserver.resolve import Resolve
from mcp.types import ToolAnnotations
from pydantic import BaseModel, Field

from taglinc_google_ads_mcp.api import AdsApiError
from taglinc_google_ads_mcp.models import WriteOutput
from taglinc_google_ads_mcp.safety import AuditError, ConfirmationError
from taglinc_google_ads_mcp.tools._common import ToolContext, invalid, run_api, tool_error

CREATE: Final = ToolAnnotations(
    read_only_hint=False, destructive_hint=False, idempotent_hint=False, open_world_hint=True
)
UPDATE: Final = ToolAnnotations(
    read_only_hint=False, destructive_hint=True, idempotent_hint=True, open_world_hint=True
)
DELETE: Final = ToolAnnotations(
    read_only_hint=False, destructive_hint=True, idempotent_hint=False, open_world_hint=True
)
ACTIVATE: Final = ToolAnnotations(
    read_only_hint=False, destructive_hint=True, idempotent_hint=True, open_world_hint=True
)

Token = Annotated[
    str | None,
    Field(
        default=None,
        description="Omit to get a preview. Show the preview to the user and wait for their "
        "reply; never pass the token in the same turn as the preview. If they approve, pass "
        "the confirmation_token with exactly the same other parameters. The user is then "
        "asked to approve once more, outside the chat.",
    ),
]
Acknowledge = Annotated[
    bool,
    Field(default=False, description="Must be true to apply a change the preview marks risky."),
]


@dataclass
class Plan:
    target: str
    changes: dict[str, Any]
    warnings: list[str] = field(default_factory=list)
    irreversible: bool = False
    needs_ack: bool = False
    no_change: bool = False
    bind: dict[str, Any] = field(default_factory=dict)  # state the token is tied to


class HumanConfirmation(BaseModel):
    confirm: bool = Field(description="Approve this change to your Google Ads account?")


def ask_human(
    mcp_ctx: Context, confirmation_token: str | None = None
) -> Elicit[HumanConfirmation] | None:
    """Resolver: ask the person only when a change is being applied and the client can.

    Returns None (no question) for previews and for clients without elicitation. If the
    person declines, the SDK aborts the call before the tool body runs, so nothing changes.
    """
    if confirmation_token is None:
        return None
    caps = mcp_ctx.client_capabilities
    if caps is None or caps.elicitation is None:
        return None
    return Elicit(
        "TagLinc Google Ads MCP: an AI agent wants to change your Google Ads account. Approve it?",
        HumanConfirmation,
    )


Human = Annotated[HumanConfirmation | None, Resolve(ask_human)]
HumanStatus = Literal["elicitation", "dialog", "agent_only"]


def _expires(unix: int) -> str:
    return datetime.fromtimestamp(unix, UTC).isoformat(timespec="seconds")


def approval_message(tool: str, plan: Plan, *, demo: bool) -> str:
    """Plain-text summary for the native dialog. Values come from the agent, so it says so."""
    lines = [
        "An AI agent asks to change your Google Ads account.",
        "",
        f"Action: {tool}",
        f"Target: {plan.target}",
    ]
    lines.extend(f"Warning: {w}" for w in plan.warnings)
    if plan.irreversible:
        lines.append("This can't be undone.")
    if demo:
        lines.append("(Demo mode: only in-memory demo data changes.)")
    lines.append("Change: " + json.dumps(plan.changes, ensure_ascii=False, default=str))
    lines += ["", "Approve only if you asked for this change."]
    return "\n".join(lines)


async def _human_approval(
    ctx: ToolContext, human: HumanConfirmation | None, tool: str, plan: Plan
) -> HumanStatus | Literal["declined"]:
    if human is not None:  # the client asked the person (elicitation)
        return "elicitation" if human.confirm else "declined"
    if ctx.settings.write_approval == "agent":
        return "agent_only"
    message = approval_message(tool, plan, demo=ctx.settings.demo)
    decision = await anyio.to_thread.run_sync(ctx.approver.ask, "TagLinc Google Ads MCP", message)
    if decision == "approved":
        return "dialog"
    if decision == "declined":
        return "declined"
    raise tool_error(
        AdsApiError(
            "permission",
            "Changes need a person's approval, but this client can't ask (no MCP "
            "elicitation) and no approval dialog can be shown here. Nothing was modified.",
            hint="Use a client with MCP elicitation, or run the server on a desktop. To "
            "rely on the agent's confirmation alone, the user can set "
            "TAGLINC_GOOGLE_ADS_WRITE_APPROVAL=agent in the client config.",
        )
    )


async def guarded_write(  # noqa: PLR0912 - one branch per safety step, kept linear on purpose
    ctx: ToolContext,
    human: HumanConfirmation | None,
    *,
    tool: str,
    params: dict[str, Any],
    plan_fn: Callable[[], Plan],
    apply_fn: Callable[[], dict[str, Any]],
    token: str | None,
    acknowledge: bool,
) -> WriteOutput:
    if ctx.auth is not None:
        status = ctx.auth.status()
        if status.state == "needs_reauth":
            raise tool_error(
                AdsApiError(
                    "auth",
                    "The stored credential lacks the permission needed for this change "
                    f"({', '.join(status.missing_scopes)}).",
                    hint="Run `taglinc-google-ads-mcp auth login` again to grant it.",
                )
            )

    if token is not None:
        # Re-read live state before applying, so the token is checked against what is in
        # Google Ads now, not against a cached read from the preview.
        ctx.client.clear_cache()
    plan = await run_api(plan_fn)
    if ctx.settings.demo:
        plan.warnings.insert(
            0, "DEMO MODE: this change only affects in-memory demo data, not Google Ads."
        )
    base: dict[str, Any] = {
        "action": tool,
        "target": plan.target,
        "changes": plan.changes,
        "warnings": plan.warnings,
        "irreversible": plan.irreversible,
        "requires_acknowledgement": plan.needs_ack,
    }
    if plan.no_change:
        return WriteOutput(status="no_change", **base)
    bound = {**params, "_state": plan.bind}

    if token is None:
        new_token, expires = ctx.confirm.issue(tool, bound)
        step = (
            "Show this preview to the user and end your turn. Do not apply it until the "
            "user explicitly approves in their own reply. Then call the tool again with the "
            "same parameters and confirmation_token"
        )
        step += " and acknowledge_risk=true." if plan.needs_ack else "."
        return WriteOutput(
            status="preview",
            confirmation_token=new_token,
            expires_at=_expires(expires),
            next_step=step,
            **base,
        )

    if plan.needs_ack and not acknowledge:
        raise invalid(
            "This change needs acknowledge_risk=true (see the preview's warnings). "
            "Your confirmation token is still valid."
        )
    try:
        ctx.confirm.verify(token, tool, bound)
    except ConfirmationError as exc:
        raise invalid(
            f"{exc} If the item changed after the preview, request a new preview."
        ) from None

    audit = ctx.audit
    profile = ctx.settings.profile
    approval = await _human_approval(ctx, human, tool, plan)
    if approval == "declined":
        if audit is not None:
            audit.record(
                outcome="declined", profile=profile, tool=tool, target=plan.target, params=params
            )
        raise ToolError("The user declined this change. Nothing was modified.")
    human_status: HumanStatus = approval

    audit_id: str | None = None
    if audit is not None:
        try:
            audit_id = audit.record(
                outcome="pending", profile=profile, tool=tool, target=plan.target, params=params
            )
        except AuditError as exc:
            raise tool_error(AdsApiError("internal", f"{exc} The change was not made.")) from None

    try:
        result = await anyio.to_thread.run_sync(apply_fn)
    except AdsApiError as exc:
        if audit is not None:
            audit.record(
                outcome="failed",
                profile=profile,
                tool=tool,
                target=plan.target,
                params=params,
                audit_id=audit_id,
                error_kind=exc.kind,
            )
        if exc.kind in {"timeout", "unavailable"}:
            exc.hint = (
                "The change may or may not have been applied. Check the current state with a "
                "read tool before trying again."
            )
        raise tool_error(exc) from None

    if audit is not None:
        audit.record(
            outcome="applied",
            profile=profile,
            tool=tool,
            target=plan.target,
            params=params,
            audit_id=audit_id,
        )
    return WriteOutput(
        status="applied",
        result=result,
        audit_id=audit_id,
        human_confirmation=human_status,
        **base,
    )


def register_write_tools(server: MCPServer, ctx: ToolContext) -> None:
    """Register the write tools of the enabled groups (see ``tools/write_tools.py``)."""
    from taglinc_google_ads_mcp.tools import write_tools  # noqa: PLC0415 - avoids an import cycle

    write_tools.register(server, ctx)
