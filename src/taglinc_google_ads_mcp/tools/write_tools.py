"""CREATE / UPDATE / BUDGET / ACTIVATE / DELETE tools for Google Ads.

Each tool reads the current state, builds the mutate operations, asks Google to check
them (``validateOnly``) and returns a preview; nothing changes until the same call is
repeated with the confirmation token and a person approves (``tools/write.guarded_write``).

- New campaigns are always created PAUSED.
- Budget changes show old → new daily amount in the account currency, the change in % and
  the estimated monthly effect; increases above 50 % need ``confirm_large_increase``.
- Enabling or pausing is its own group (``activate``) and needs ``acknowledge_risk``.
- REMOVED can't be undone in Google Ads: removals need the item's exact name or text and
  ``acknowledge_risk``.

No ``from __future__ import annotations``: the MCP SDK resolves these annotations at runtime.
"""

from collections.abc import Callable
from decimal import Decimal
from typing import Annotated, Any

from mcp.server.mcpserver import MCPServer
from pydantic import Field

from taglinc_google_ads_mcp.api import AdsApiError
from taglinc_google_ads_mcp.api.encoding import money
from taglinc_google_ads_mcp.config import Capability
from taglinc_google_ads_mcp.models import AccountContext, WriteOutput
from taglinc_google_ads_mcp.services import gaql
from taglinc_google_ads_mcp.services import mutations as M
from taglinc_google_ads_mcp.services.gaql import Gaql
from taglinc_google_ads_mcp.services.reports import get, text
from taglinc_google_ads_mcp.tools._common import CustomerArg, LoginArg, ToolContext
from taglinc_google_ads_mcp.tools.write import (
    ACTIVATE,
    CREATE,
    DELETE,
    UPDATE,
    Acknowledge,
    Human,
    Plan,
    Token,
    guarded_write,
)

Id = Annotated[int, Field(ge=1)]
Amount = Annotated[
    Decimal,
    Field(gt=0, le=10_000_000, description="Daily amount in the account currency, e.g. 25.50."),
]
Bid = Annotated[Decimal, Field(gt=0, le=100_000, description="Bid in the account currency.")]
Name = Annotated[str, Field(min_length=1, max_length=255)]
Confirm = Annotated[str, Field(min_length=1, max_length=255)]
NewStatus = Annotated[M.Status, Field(description="ENABLED or PAUSED.")]
PAUSED_NOTE = "Created PAUSED: it won't serve or spend until you enable it."
REMOVED_WARNING = (
    "REMOVED can't be undone in Google Ads: a removed item can't be enabled again (its "
    "history stays in reports)."
)
# (resource name, current status, label for the preview, extra warnings)
StatusRead = tuple[str, Any, str, list[str]]
# (resource name, current status, current name/text, label, extra warnings)
RemoveRead = tuple[str, Any, Any, str, list[str]]


class Target:
    """Account, Manager and reads/mutates for one write call (blocking; worker thread)."""

    def __init__(self, ctx: ToolContext, customer_id: str | None, login: str | None) -> None:
        self.ctx = ctx
        self.cid = ctx.customer_id(customer_id)
        self.login = ctx.login(login)
        self.account: AccountContext = ctx.account(self.cid, self.login)

    @property
    def currency(self) -> str | None:
        return self.account.currency_code

    def rows(self, query: str) -> list[dict[str, Any]]:
        page = self.ctx.client.search_all(
            self.cid, query, max_pages=1, login_customer_id=self.login
        )
        return page.items

    def one(self, query: str, what: str) -> dict[str, Any]:
        rows = self.rows(query)
        if not rows:
            raise AdsApiError("not_found", f"{what} was not found in account {self.cid}.")
        return rows[0]

    def validate(self, service: str, operations: list[dict[str, Any]]) -> None:
        """Ask Google to check the operations without applying them."""
        self.ctx.client.mutate(
            self.cid, service, operations, validate_only=True, login_customer_id=self.login
        )

    def validate_each(
        self, service: str, operations: list[dict[str, Any]], labels: list[str]
    ) -> tuple[list[int], list[str]]:
        """Check each operation on its own (validateOnly + partialFailure).

        Returns the indexes Google accepts and a warning per rejected operation. If Google
        rejects all of them, or a failure can't be tied to an operation, raises
        ``invalid_argument`` with Google's reasons.
        """
        result = self.ctx.client.mutate(
            self.cid,
            service,
            operations,
            validate_only=True,
            partial_failure=True,
            login_customer_id=self.login,
        )
        rejected: dict[int, str] = {}
        reasons: list[str] = []
        for failure in result.failures:
            index = failure.operation_index
            label = labels[index] if index is not None and index < len(labels) else "?"
            reason = f"{label}: {failure.error.message} ({failure.error.code})"
            reasons.append(reason)
            if index is None:
                raise AdsApiError("invalid_argument", "Google rejected the change: " + reason)
            rejected[index] = reason
        kept = [i for i in range(len(operations)) if i not in rejected]
        if not kept:
            raise AdsApiError(
                "invalid_argument", "Google would reject all of them: " + "; ".join(reasons)
            )
        warnings = [f"Google would reject {r}. It is left out." for r in rejected.values()]
        return kept, warnings

    def apply(
        self, service: str, operations: list[dict[str, Any]], *, partial: bool = False
    ) -> dict[str, Any]:
        result = self.ctx.client.mutate(
            self.cid,
            service,
            operations,
            validate_only=False,
            partial_failure=partial,
            login_customer_id=self.login,
        )
        names = [str(r.get("resourceName")) for r in result.items if r.get("resourceName")]
        out: dict[str, Any] = {"resource_names": names, "ids": [_last_id(n) for n in names]}
        if result.failures:
            out["failed_operations"] = [
                {"operation_index": f.operation_index, **f.error.model_dump()}
                for f in result.failures
            ]
        return out

    def money(self, micros: Any) -> dict[str, Any] | None:
        value = money(micros, self.currency)
        return value.model_dump() if value else None


def _last_id(resource_name: str) -> str:
    return resource_name.rsplit("/", 1)[-1].rsplit("~", 1)[-1]


# ---- reads used by previews ------------------------------------------------------------------
def campaign_query(campaign_id: int) -> str:
    return Gaql(
        select=[
            "campaign.id",
            "campaign.name",
            "campaign.status",
            "campaign.network_settings.target_search_network",
            "campaign.network_settings.target_content_network",
            "campaign_budget.id",
            "campaign_budget.amount_micros",
        ],
        resource="campaign",
        where=[gaql.id_in("campaign.id", [campaign_id])],
        limit=1,
    ).build()


def ad_group_query(ad_group_id: int) -> str:
    return Gaql(
        select=[
            "ad_group.id",
            "ad_group.name",
            "ad_group.status",
            "ad_group.cpc_bid_micros",
            "campaign.id",
            "campaign.name",
            "campaign.status",
        ],
        resource="ad_group",
        where=[gaql.id_in("ad_group.id", [ad_group_id])],
        limit=1,
    ).build()


def budget_query(budget_id: int) -> str:
    return Gaql(
        select=[
            "campaign_budget.id",
            "campaign_budget.name",
            "campaign_budget.amount_micros",
            "campaign_budget.status",
            "campaign_budget.explicitly_shared",
        ],
        resource="campaign_budget",
        where=[gaql.id_in("campaign_budget.id", [budget_id])],
        limit=1,
    ).build()


def budget_users_query(budget_id: int) -> str:
    return Gaql(
        select=["campaign.id", "campaign.name", "campaign.status"],
        resource="campaign",
        where=[
            gaql.id_in("campaign_budget.id", [budget_id]),
            gaql.enum_in("campaign.status", ["REMOVED"], negate=True),
        ],
        limit=1000,
    ).build()


def keywords_in_query(ad_group_id: int, *, negative: bool) -> str:
    return Gaql(
        select=[
            "ad_group_criterion.criterion_id",
            "ad_group_criterion.keyword.text",
            "ad_group_criterion.keyword.match_type",
            "ad_group_criterion.status",
        ],
        resource="ad_group_criterion",
        where=[
            gaql.id_in("ad_group.id", [ad_group_id]),
            gaql.enum_eq("ad_group_criterion.type", "KEYWORD"),
            gaql.eq("ad_group_criterion.negative", negative),
            gaql.enum_in("ad_group_criterion.status", ["REMOVED"], negate=True),
        ],
        limit=10_000,
    ).build()


def campaign_keywords_query(campaign_id: int) -> str:
    """Positive keywords of a campaign (to warn when a negative would block them)."""
    return Gaql(
        select=["ad_group_criterion.keyword.text", "ad_group_criterion.keyword.match_type"],
        resource="ad_group_criterion",
        where=[
            gaql.id_in("campaign.id", [campaign_id]),
            gaql.enum_eq("ad_group_criterion.type", "KEYWORD"),
            gaql.eq("ad_group_criterion.negative", False),
            gaql.enum_eq("ad_group_criterion.status", "ENABLED"),
        ],
        limit=10_000,
    ).build()


def campaign_negatives_query(campaign_id: int) -> str:
    return Gaql(
        select=[
            "campaign_criterion.criterion_id",
            "campaign_criterion.keyword.text",
            "campaign_criterion.keyword.match_type",
        ],
        resource="campaign_criterion",
        where=[
            gaql.id_in("campaign.id", [campaign_id]),
            gaql.enum_eq("campaign_criterion.type", "KEYWORD"),
            gaql.eq("campaign_criterion.negative", True),
        ],
        limit=10_000,
    ).build()


def ad_query(ad_group_id: int, ad_id: int) -> str:
    return Gaql(
        select=["ad_group_ad.ad.id", "ad_group_ad.status", "ad_group.id", "campaign.status"],
        resource="ad_group_ad",
        where=[gaql.id_in("ad_group.id", [ad_group_id]), gaql.id_in("ad_group_ad.ad.id", [ad_id])],
        limit=1,
    ).build()


def keyword_query(ad_group_id: int, criterion_id: int) -> str:
    return Gaql(
        select=[
            "ad_group_criterion.criterion_id",
            "ad_group_criterion.keyword.text",
            "ad_group_criterion.keyword.match_type",
            "ad_group_criterion.status",
            "ad_group_criterion.negative",
            "ad_group_criterion.cpc_bid_micros",
            "campaign.status",
            "ad_group.status",
        ],
        resource="ad_group_criterion",
        where=[
            gaql.id_in("ad_group.id", [ad_group_id]),
            gaql.id_in("ad_group_criterion.criterion_id", [criterion_id]),
        ],
        limit=1,
    ).build()


# ---- helpers -----------------------------------------------------------------------------------
def _keyword_rows(rows: list[dict[str, Any]], prefix: str) -> list[dict[str, Any]]:
    return [
        {
            "criterion_id": str(get(r, f"{prefix}.criterionId") or ""),
            "text": get(r, f"{prefix}.keyword.text"),
            "match_type": get(r, f"{prefix}.keyword.matchType"),
        }
        for r in rows
    ]


def blocked_by_negative(negative: M.NegativeKeywordInput, positive: str) -> bool:
    """Would this negative keyword stop the positive keyword's own searches?"""
    neg = negative.text.lower().split()
    pos = positive.lower().split()
    if negative.match_type == "EXACT":
        return neg == pos
    if negative.match_type == "PHRASE":
        return any(pos[i : i + len(neg)] == neg for i in range(len(pos) - len(neg) + 1))
    return set(neg) <= set(pos)


def _not_removed(status: Any, what: str) -> None:
    if status == "REMOVED":
        raise M.InputError(f"This {what} is REMOVED and can't be changed.")


def _confirm_text(given: str, actual: Any, what: str) -> None:
    if given != (actual or ""):
        raise M.InputError(
            f"confirm_{what} must be exactly the current {what} ({text(actual)!r}). "
            "Nothing was changed."
        )


def _money_text(value: dict[str, Any] | None) -> str:
    if not value:
        return "unknown"
    return f"{value['amount']} {value.get('currency') or ''}".strip()


def _skipped(dupes: list[M.Duplicate], what: str) -> list[str]:
    if not dupes:
        return []
    return [f"{what}, skipped: " + ", ".join(f"{d.text} [{d.match_type}]" for d in dupes)]


def _scope(customer_id: str | None, login_customer_id: str | None) -> dict[str, Any]:
    return {"customer_id": customer_id, "login_customer_id": login_customer_id}


def register(server: MCPServer, ctx: ToolContext) -> None:
    caps = ctx.settings.capabilities
    if Capability.CREATE in caps:
        _register_create(server, ctx)
    if Capability.UPDATE in caps:
        _register_update(server, ctx)
    if Capability.BUDGET in caps:
        _register_budget(server, ctx)
    if Capability.ACTIVATE in caps:
        _register_activate(server, ctx)
    if Capability.DELETE in caps:
        _register_delete(server, ctx)


# ---- create ------------------------------------------------------------------------------------
def _register_create(server: MCPServer, ctx: ToolContext) -> None:  # noqa: PLR0915
    @server.tool(
        name="ads_create_budget",
        title="Create a campaign budget",
        description=(
            "Create a daily campaign budget (account currency). Preview first; a person "
            "approves before anything is created. Use its budget_id in ads_create_campaign."
        ),
        annotations=CREATE,
    )
    async def ads_create_budget(
        name: Name,
        daily_amount: Amount,
        shared: Annotated[
            bool, Field(default=False, description="Allow several campaigns to use it.")
        ] = False,
        customer_id: CustomerArg = None,
        login_customer_id: LoginArg = None,
        confirmation_token: Token = None,
        human: Human = None,
    ) -> WriteOutput:
        state: dict[str, Any] = {}

        def plan() -> Plan:
            t = Target(ctx, customer_id, login_customer_id)
            micros = M.amount_micros(daily_amount)
            op = M.create(M.budget_body(name, micros, shared=shared))
            t.validate("campaignBudgets", [op])
            state.update(t=t, op=op)
            change = M.budget_change(0, micros, t.currency)
            return Plan(
                target=f"account {t.cid}",
                changes={
                    "create_budget": {
                        "name": M.check_name(name),
                        "daily_amount": change["daily_budget_after"],
                        "shared": shared,
                        "estimated_monthly_maximum": change["estimated_monthly_change"],
                    }
                },
                warnings=["A budget spends nothing until a campaign uses it and is enabled."],
            )

        def apply() -> dict[str, Any]:
            result: dict[str, Any] = state["t"].apply("campaignBudgets", [state["op"]])
            result["budget_id"] = (result["ids"] or [None])[0]
            return result

        return await guarded_write(
            ctx,
            human,
            tool="ads_create_budget",
            params={
                "name": name,
                "daily_amount": str(daily_amount),
                "shared": shared,
                **_scope(customer_id, login_customer_id),
            },
            plan_fn=plan,
            apply_fn=apply,
            token=confirmation_token,
            acknowledge=False,
        )

    @server.tool(
        name="ads_create_campaign",
        title="Create a Search campaign (paused)",
        description=(
            "Create a Search campaign on an existing budget (ads_create_budget). It is always "
            "created PAUSED and only targets Google Search unless search_partners / "
            "display_network are set. Then add ad groups and keywords, and enable it with "
            "ads_set_campaign_status. Ads (RSA) are created in the Google Ads UI."
        ),
        annotations=CREATE,
    )
    async def ads_create_campaign(
        name: Name,
        budget_id: Id,
        bidding: Annotated[
            M.Bidding,
            Field(
                default="MANUAL_CPC",
                description="MANUAL_CPC, MAXIMIZE_CLICKS or MAXIMIZE_CONVERSIONS.",
            ),
        ] = "MANUAL_CPC",
        search_partners: Annotated[bool, Field(default=False)] = False,
        display_network: Annotated[bool, Field(default=False)] = False,
        customer_id: CustomerArg = None,
        login_customer_id: LoginArg = None,
        confirmation_token: Token = None,
        human: Human = None,
    ) -> WriteOutput:
        state: dict[str, Any] = {}

        def plan() -> Plan:
            t = Target(ctx, customer_id, login_customer_id)
            budget = t.one(budget_query(budget_id), f"Budget {budget_id}")
            _not_removed(get(budget, "campaignBudget.status"), "budget")
            body = M.campaign_body(
                name=name,
                budget_resource=M.resource(t.cid, "campaignBudgets", budget_id),
                bidding=bidding,
                search_partners=search_partners,
                display_network=display_network,
            )
            op = M.create(body)
            t.validate("campaigns", [op])
            state.update(t=t, op=op)
            warnings = [PAUSED_NOTE]
            users = t.rows(budget_users_query(budget_id))
            if users:
                warnings.append(
                    "This budget is already used by "
                    + ", ".join(text(get(u, "campaign.name")) or "?" for u in users)
                    + "; the campaigns will share it."
                )
            if display_network:
                warnings.append("Display network is on: ads can also show on websites.")
            return Plan(
                target=f"account {t.cid}",
                changes={
                    "create_campaign": {
                        "name": body["name"],
                        "status": "PAUSED",
                        "channel": "SEARCH",
                        "bidding": bidding,
                        "budget_id": str(budget_id),
                        "daily_budget": t.money(get(budget, "campaignBudget.amountMicros")),
                        "networks": body["networkSettings"],
                        "eu_political_advertising": "does not contain",
                    }
                },
                warnings=warnings,
                bind={"budget": get(budget, "campaignBudget.amountMicros")},
            )

        def apply() -> dict[str, Any]:
            result: dict[str, Any] = state["t"].apply("campaigns", [state["op"]])
            result["campaign_id"] = (result["ids"] or [None])[0]
            return result

        return await guarded_write(
            ctx,
            human,
            tool="ads_create_campaign",
            params={
                "name": name,
                "budget_id": budget_id,
                "bidding": bidding,
                "search_partners": search_partners,
                "display_network": display_network,
                **_scope(customer_id, login_customer_id),
            },
            plan_fn=plan,
            apply_fn=apply,
            token=confirmation_token,
            acknowledge=False,
        )

    @server.tool(
        name="ads_create_ad_group",
        title="Create an ad group",
        description="Create a Search ad group in a campaign, PAUSED by default.",
        annotations=CREATE,
    )
    async def ads_create_ad_group(
        campaign_id: Id,
        name: Name,
        cpc_bid: Annotated[Bid | None, Field(default=None)] = None,
        status: Annotated[M.Status, Field(default="PAUSED")] = "PAUSED",
        customer_id: CustomerArg = None,
        login_customer_id: LoginArg = None,
        confirmation_token: Token = None,
        human: Human = None,
    ) -> WriteOutput:
        state: dict[str, Any] = {}

        def plan() -> Plan:
            t = Target(ctx, customer_id, login_customer_id)
            campaign = t.one(campaign_query(campaign_id), f"Campaign {campaign_id}")
            _not_removed(get(campaign, "campaign.status"), "campaign")
            body: dict[str, Any] = {
                "name": M.check_name(name, "ad group name"),
                "campaign": M.resource(t.cid, "campaigns", campaign_id),
                "status": status,
                "type": "SEARCH_STANDARD",
            }
            if cpc_bid is not None:
                body["cpcBidMicros"] = str(M.amount_micros(cpc_bid))
            op = M.create(body)
            t.validate("adGroups", [op])
            state.update(t=t, op=op)
            warnings = []
            if status == "ENABLED" and get(campaign, "campaign.status") == "ENABLED":
                warnings.append(
                    "The campaign is enabled: this ad group can serve once it has ads and keywords."
                )
            return Plan(
                target=f"campaign {campaign_id} ({text(get(campaign, 'campaign.name'))})",
                changes={
                    "create_ad_group": {
                        "name": body["name"],
                        "status": status,
                        "cpc_bid": t.money(body.get("cpcBidMicros")),
                    }
                },
                warnings=warnings,
                bind={"campaign_status": get(campaign, "campaign.status")},
            )

        def apply() -> dict[str, Any]:
            result: dict[str, Any] = state["t"].apply("adGroups", [state["op"]])
            result["ad_group_id"] = (result["ids"] or [None])[0]
            return result

        return await guarded_write(
            ctx,
            human,
            tool="ads_create_ad_group",
            params={
                "campaign_id": campaign_id,
                "name": name,
                "cpc_bid": None if cpc_bid is None else str(cpc_bid),
                "status": status,
                **_scope(customer_id, login_customer_id),
            },
            plan_fn=plan,
            apply_fn=apply,
            token=confirmation_token,
            acknowledge=False,
        )

    @server.tool(
        name="ads_add_keywords",
        title="Add keywords",
        description=(
            "Add keywords (text, match_type EXACT/PHRASE/BROAD, optional cpc_bid) to an ad "
            "group. Keywords that already exist are skipped. Each keyword is applied on its "
            "own: if Google rejects one, the others are still added and the failure is "
            "reported."
        ),
        annotations=CREATE,
    )
    async def ads_add_keywords(
        ad_group_id: Id,
        keywords: Annotated[list[M.KeywordInput], Field(min_length=1, max_length=M.MAX_KEYWORDS)],
        customer_id: CustomerArg = None,
        login_customer_id: LoginArg = None,
        confirmation_token: Token = None,
        human: Human = None,
    ) -> WriteOutput:
        state: dict[str, Any] = {}

        def plan() -> Plan:
            t = Target(ctx, customer_id, login_customer_id)
            group = t.one(ad_group_query(ad_group_id), f"Ad group {ad_group_id}")
            _not_removed(get(group, "adGroup.status"), "ad group")
            label = f"ad group {ad_group_id} ({text(get(group, 'adGroup.name'))})"
            existing = _keyword_rows(
                t.rows(keywords_in_query(ad_group_id, negative=False)), "adGroupCriterion"
            )
            dupes = M.duplicates(keywords, existing)
            skip = {(d.text.lower(), d.match_type) for d in dupes}
            new = [k for k in keywords if (k.text.lower(), k.match_type) not in skip]
            warnings = _skipped(dupes, "Already in this ad group")
            if not new:
                return Plan(target=label, changes={}, no_change=True, warnings=warnings)
            group_rn = M.resource(t.cid, "adGroups", ad_group_id)
            ops = [M.create(M.keyword_body(group_rn, k, negative=False)) for k in new]
            kept, rejected = t.validate_each("adGroupCriteria", ops, M.keyword_texts(new))
            ops = [ops[i] for i in kept]
            new = [new[i] for i in kept]
            warnings += rejected
            state.update(t=t, ops=ops)
            live = get(group, "campaign.status") == "ENABLED"
            if live and get(group, "adGroup.status") == "ENABLED":
                warnings.append("The ad group is live: new keywords start serving right away.")
            return Plan(
                target=label,
                changes={"add_keywords": M.keyword_texts(new)},
                warnings=warnings,
                bind={"existing": sorted(k["criterion_id"] for k in existing)},
            )

        def apply() -> dict[str, Any]:
            return dict(state["t"].apply("adGroupCriteria", state["ops"], partial=True))

        return await guarded_write(
            ctx,
            human,
            tool="ads_add_keywords",
            params={
                "ad_group_id": ad_group_id,
                "keywords": [k.model_dump(mode="json") for k in keywords],
                **_scope(customer_id, login_customer_id),
            },
            plan_fn=plan,
            apply_fn=apply,
            token=confirmation_token,
            acknowledge=False,
        )

    @server.tool(
        name="ads_add_negative_keywords",
        title="Add negative keywords",
        description=(
            "Add negative keywords to a campaign (campaign_id) or an ad group (ad_group_id) so "
            "matching searches no longer show your ads. The preview warns when a negative "
            "would block one of your own keywords. Existing negatives are skipped."
        ),
        annotations=CREATE,
    )
    async def ads_add_negative_keywords(
        keywords: Annotated[
            list[M.NegativeKeywordInput], Field(min_length=1, max_length=M.MAX_KEYWORDS)
        ],
        campaign_id: Annotated[int | None, Field(default=None, ge=1)] = None,
        ad_group_id: Annotated[int | None, Field(default=None, ge=1)] = None,
        customer_id: CustomerArg = None,
        login_customer_id: LoginArg = None,
        confirmation_token: Token = None,
        human: Human = None,
    ) -> WriteOutput:
        state: dict[str, Any] = {}

        def plan() -> Plan:
            if (campaign_id is None) == (ad_group_id is None):
                raise M.InputError("Give either campaign_id or ad_group_id.")
            t = Target(ctx, customer_id, login_customer_id)
            if ad_group_id is not None:
                group = t.one(ad_group_query(ad_group_id), f"Ad group {ad_group_id}")
                _not_removed(get(group, "adGroup.status"), "ad group")
                owner = int(get(group, "campaign.id"))
                existing = _keyword_rows(
                    t.rows(keywords_in_query(ad_group_id, negative=True)), "adGroupCriterion"
                )
                label = f"ad group {ad_group_id} ({text(get(group, 'adGroup.name'))})"
                service = "adGroupCriteria"
            else:
                owner = int(campaign_id or 0)
                camp = t.one(campaign_query(owner), f"Campaign {owner}")
                _not_removed(get(camp, "campaign.status"), "campaign")
                existing = _keyword_rows(
                    t.rows(campaign_negatives_query(owner)), "campaignCriterion"
                )
                label = f"campaign {owner} ({text(get(camp, 'campaign.name'))})"
                service = "campaignCriteria"
            dupes = M.duplicates(keywords, existing)
            skip = {(d.text.lower(), d.match_type) for d in dupes}
            new = [k for k in keywords if (k.text.lower(), k.match_type) not in skip]
            warnings = _skipped(dupes, "Already negative")
            if not new:
                return Plan(target=label, changes={}, no_change=True, warnings=warnings)
            positives = [
                str(get(r, "adGroupCriterion.keyword.text") or "")
                for r in t.rows(campaign_keywords_query(owner))
            ]
            for negative in new:
                blocked = [p for p in positives if blocked_by_negative(negative, p)]
                if blocked:
                    warnings.append(
                        f"'{negative.text}' [{negative.match_type}] would block your own "
                        f"keyword(s): {', '.join(blocked[:10])}."
                    )
            if ad_group_id is not None:
                rn = M.resource(t.cid, "adGroups", ad_group_id)
                ops = [M.create(M.keyword_body(rn, k, negative=True)) for k in new]
            else:
                rn = M.resource(t.cid, "campaigns", owner)
                ops = [M.create(M.campaign_negative_body(rn, k)) for k in new]
            kept, rejected = t.validate_each(service, ops, M.keyword_texts(new))
            ops = [ops[i] for i in kept]
            new = [new[i] for i in kept]
            warnings += rejected
            state.update(t=t, ops=ops, service=service)
            return Plan(
                target=label,
                changes={"add_negative_keywords": M.keyword_texts(new)},
                warnings=warnings,
                bind={"existing": sorted(k["criterion_id"] for k in existing)},
            )

        def apply() -> dict[str, Any]:
            return dict(state["t"].apply(state["service"], state["ops"], partial=True))

        return await guarded_write(
            ctx,
            human,
            tool="ads_add_negative_keywords",
            params={
                "keywords": [k.model_dump(mode="json") for k in keywords],
                "campaign_id": campaign_id,
                "ad_group_id": ad_group_id,
                **_scope(customer_id, login_customer_id),
            },
            plan_fn=plan,
            apply_fn=apply,
            token=confirmation_token,
            acknowledge=False,
        )


# ---- update ------------------------------------------------------------------------------------
def _register_update(server: MCPServer, ctx: ToolContext) -> None:  # noqa: PLR0915
    @server.tool(
        name="ads_update_campaign",
        title="Update a campaign",
        description=(
            "Rename a campaign or change its networks (search partners, display network). "
            "Budgets and status have their own tools."
        ),
        annotations=UPDATE,
    )
    async def ads_update_campaign(
        campaign_id: Id,
        name: Annotated[str | None, Field(default=None, min_length=1, max_length=255)] = None,
        search_partners: Annotated[bool | None, Field(default=None)] = None,
        display_network: Annotated[bool | None, Field(default=None)] = None,
        customer_id: CustomerArg = None,
        login_customer_id: LoginArg = None,
        confirmation_token: Token = None,
        human: Human = None,
    ) -> WriteOutput:
        state: dict[str, Any] = {}

        def plan() -> Plan:
            if name is None and search_partners is None and display_network is None:
                raise M.InputError("Give at least one of name, search_partners, display_network.")
            t = Target(ctx, customer_id, login_customer_id)
            camp = t.one(campaign_query(campaign_id), f"Campaign {campaign_id}")
            _not_removed(get(camp, "campaign.status"), "campaign")
            body: dict[str, Any] = {"resourceName": M.resource(t.cid, "campaigns", campaign_id)}
            changes: dict[str, Any] = {}
            current_name = get(camp, "campaign.name")
            if name is not None and M.check_name(name) != current_name:
                body["name"] = M.check_name(name)
                changes["name"] = {"before": text(current_name), "after": body["name"]}
            networks: dict[str, Any] = {}
            for flag, field, label in (
                (search_partners, "targetSearchNetwork", "search_partners"),
                (display_network, "targetContentNetwork", "display_network"),
            ):
                now = bool(get(camp, f"campaign.networkSettings.{field}"))
                if flag is not None and flag != now:
                    networks[field] = flag
                    changes[label] = {"before": now, "after": flag}
            if networks:
                body["networkSettings"] = networks
            target = f"campaign {campaign_id} ({text(current_name)})"
            if not changes:
                return Plan(target=target, changes={}, no_change=True)
            op = M.update(body)
            t.validate("campaigns", [op])
            state.update(t=t, op=op)
            warnings = []
            if changes.get("display_network", {}).get("after"):
                warnings.append("Display network on: ads can also show on websites.")
            return Plan(
                target=target,
                changes=changes,
                warnings=warnings,
                bind={"name": current_name, "networks": get(camp, "campaign.networkSettings")},
            )

        def apply() -> dict[str, Any]:
            return dict(state["t"].apply("campaigns", [state["op"]]))

        return await guarded_write(
            ctx,
            human,
            tool="ads_update_campaign",
            params={
                "campaign_id": campaign_id,
                "name": name,
                "search_partners": search_partners,
                "display_network": display_network,
                **_scope(customer_id, login_customer_id),
            },
            plan_fn=plan,
            apply_fn=apply,
            token=confirmation_token,
            acknowledge=False,
        )

    @server.tool(
        name="ads_update_ad_group",
        title="Update an ad group",
        description="Rename an ad group or change its default CPC bid. Status has its own tool.",
        annotations=UPDATE,
    )
    async def ads_update_ad_group(
        ad_group_id: Id,
        name: Annotated[str | None, Field(default=None, min_length=1, max_length=255)] = None,
        cpc_bid: Annotated[Bid | None, Field(default=None)] = None,
        customer_id: CustomerArg = None,
        login_customer_id: LoginArg = None,
        confirmation_token: Token = None,
        human: Human = None,
    ) -> WriteOutput:
        state: dict[str, Any] = {}

        def plan() -> Plan:
            if name is None and cpc_bid is None:
                raise M.InputError("Give name and/or cpc_bid.")
            t = Target(ctx, customer_id, login_customer_id)
            group = t.one(ad_group_query(ad_group_id), f"Ad group {ad_group_id}")
            _not_removed(get(group, "adGroup.status"), "ad group")
            body: dict[str, Any] = {"resourceName": M.resource(t.cid, "adGroups", ad_group_id)}
            changes: dict[str, Any] = {}
            current_name = get(group, "adGroup.name")
            if name is not None and M.check_name(name) != current_name:
                body["name"] = M.check_name(name)
                changes["name"] = {"before": text(current_name), "after": body["name"]}
            current_bid = get(group, "adGroup.cpcBidMicros")
            if cpc_bid is not None and str(M.amount_micros(cpc_bid)) != str(current_bid):
                body["cpcBidMicros"] = str(M.amount_micros(cpc_bid))
                changes["cpc_bid"] = {
                    "before": t.money(current_bid),
                    "after": t.money(body["cpcBidMicros"]),
                }
            target = f"ad group {ad_group_id} ({text(current_name)})"
            if not changes:
                return Plan(target=target, changes={}, no_change=True)
            op = M.update(body)
            t.validate("adGroups", [op])
            state.update(t=t, op=op)
            return Plan(
                target=target, changes=changes, bind={"name": current_name, "bid": current_bid}
            )

        def apply() -> dict[str, Any]:
            return dict(state["t"].apply("adGroups", [state["op"]]))

        return await guarded_write(
            ctx,
            human,
            tool="ads_update_ad_group",
            params={
                "ad_group_id": ad_group_id,
                "name": name,
                "cpc_bid": None if cpc_bid is None else str(cpc_bid),
                **_scope(customer_id, login_customer_id),
            },
            plan_fn=plan,
            apply_fn=apply,
            token=confirmation_token,
            acknowledge=False,
        )

    @server.tool(
        name="ads_update_keyword",
        title="Change a keyword's bid",
        description="Set a keyword's CPC bid (account currency). Status has its own tool.",
        annotations=UPDATE,
    )
    async def ads_update_keyword(
        ad_group_id: Id,
        criterion_id: Id,
        cpc_bid: Bid,
        customer_id: CustomerArg = None,
        login_customer_id: LoginArg = None,
        confirmation_token: Token = None,
        human: Human = None,
    ) -> WriteOutput:
        state: dict[str, Any] = {}

        def plan() -> Plan:
            t = Target(ctx, customer_id, login_customer_id)
            kw = t.one(keyword_query(ad_group_id, criterion_id), f"Keyword {criterion_id}")
            _not_removed(get(kw, "adGroupCriterion.status"), "keyword")
            if get(kw, "adGroupCriterion.negative"):
                raise M.InputError("Negative keywords have no bid.")
            current = get(kw, "adGroupCriterion.cpcBidMicros")
            new = str(M.amount_micros(cpc_bid))
            label = f"keyword {text(get(kw, 'adGroupCriterion.keyword.text'))!r}"
            if new == str(current):
                return Plan(target=label, changes={}, no_change=True)
            rn = M.resource(t.cid, "adGroupCriteria", ad_group_id, criterion_id)
            op = M.update({"resourceName": rn, "cpcBidMicros": new})
            t.validate("adGroupCriteria", [op])
            state.update(t=t, op=op)
            return Plan(
                target=label,
                changes={"cpc_bid": {"before": t.money(current), "after": t.money(new)}},
                bind={"bid": current},
            )

        def apply() -> dict[str, Any]:
            return dict(state["t"].apply("adGroupCriteria", [state["op"]]))

        return await guarded_write(
            ctx,
            human,
            tool="ads_update_keyword",
            params={
                "ad_group_id": ad_group_id,
                "criterion_id": criterion_id,
                "cpc_bid": str(cpc_bid),
                **_scope(customer_id, login_customer_id),
            },
            plan_fn=plan,
            apply_fn=apply,
            token=confirmation_token,
            acknowledge=False,
        )


# ---- budget ------------------------------------------------------------------------------------
def _register_budget(server: MCPServer, ctx: ToolContext) -> None:
    @server.tool(
        name="ads_update_budget",
        title="Change a campaign budget",
        description=(
            "Change a budget's daily amount (account currency). The preview shows old → new "
            "amount, the change in %, the estimated monthly effect and every campaign that "
            "uses the budget. Needs acknowledge_risk=true; increases above 50% also need "
            "confirm_large_increase=true."
        ),
        annotations=UPDATE,
    )
    async def ads_update_budget(
        budget_id: Id,
        daily_amount: Amount,
        confirm_large_increase: Annotated[
            bool, Field(default=False, description="Required for increases above 50%.")
        ] = False,
        customer_id: CustomerArg = None,
        login_customer_id: LoginArg = None,
        confirmation_token: Token = None,
        acknowledge_risk: Acknowledge = False,
        human: Human = None,
    ) -> WriteOutput:
        state: dict[str, Any] = {}

        def plan() -> Plan:
            t = Target(ctx, customer_id, login_customer_id)
            budget = t.one(budget_query(budget_id), f"Budget {budget_id}")
            _not_removed(get(budget, "campaignBudget.status"), "budget")
            current = get(budget, "campaignBudget.amountMicros")
            micros = M.amount_micros(daily_amount)
            change = M.budget_change(current, micros, t.currency)
            label = f"budget {budget_id} ({text(get(budget, 'campaignBudget.name'))})"
            if str(micros) == str(current):
                return Plan(target=label, changes={}, no_change=True)
            if change["is_large_increase"] and confirmation_token and not confirm_large_increase:
                raise M.InputError(
                    "This increases the budget by more than 50%; it also needs "
                    "confirm_large_increase=true. Your confirmation token is still valid."
                )
            users = t.rows(budget_users_query(budget_id))
            op = M.update(
                {
                    "resourceName": M.resource(t.cid, "campaignBudgets", budget_id),
                    "amountMicros": str(micros),
                }
            )
            t.validate("campaignBudgets", [op])
            state.update(t=t, op=op)
            names = [text(get(u, "campaign.name")) or "?" for u in users]
            warnings = [
                "Google may spend up to 2x the daily budget on a single day; over a month it "
                "charges at most 30.4x the daily budget."
            ]
            if len(users) > 1:
                warnings.append(
                    f"Shared budget: this changes {len(users)} campaigns: {', '.join(names)}."
                )
            if change["is_large_increase"]:
                warnings.append("Large increase (> 50%): needs confirm_large_increase=true.")
            return Plan(
                target=label,
                changes={"budget": change, "campaigns_using_it": names},
                warnings=warnings,
                needs_ack=True,
                bind={"amount_micros": current},
            )

        def apply() -> dict[str, Any]:
            return dict(state["t"].apply("campaignBudgets", [state["op"]]))

        return await guarded_write(
            ctx,
            human,
            tool="ads_update_budget",
            params={
                "budget_id": budget_id,
                "daily_amount": str(daily_amount),
                "confirm_large_increase": confirm_large_increase,
                **_scope(customer_id, login_customer_id),
            },
            plan_fn=plan,
            apply_fn=apply,
            token=confirmation_token,
            acknowledge=acknowledge_risk,
        )


# ---- activate ----------------------------------------------------------------------------------
async def _set_status(
    ctx: ToolContext,
    human: Any,
    *,
    tool: str,
    what: str,
    service: str,
    read: Callable[["Target"], StatusRead],
    ids: dict[str, Any],
    status: str,
    customer_id: str | None,
    login_customer_id: str | None,
    confirmation_token: str | None,
    acknowledge_risk: bool,
) -> WriteOutput:
    state: dict[str, Any] = {}

    def plan() -> Plan:
        t = Target(ctx, customer_id, login_customer_id)
        rn, current, label, warnings = read(t)
        _not_removed(current, what)
        if current == status:
            return Plan(target=label, changes={}, no_change=True)
        op = M.update({"resourceName": rn, "status": status})
        t.validate(service, [op])
        state.update(t=t, op=op)
        if status == "PAUSED":
            warnings = [f"The {what} stops serving and spending."]
        return Plan(
            target=label,
            changes={"status": {"before": current, "after": status}},
            warnings=warnings,
            needs_ack=True,
            bind={"status": current},
        )

    def apply() -> dict[str, Any]:
        return dict(state["t"].apply(service, [state["op"]]))

    return await guarded_write(
        ctx,
        human,
        tool=tool,
        params={**ids, "status": status, **_scope(customer_id, login_customer_id)},
        plan_fn=plan,
        apply_fn=apply,
        token=confirmation_token,
        acknowledge=acknowledge_risk,
    )


def _register_activate(server: MCPServer, ctx: ToolContext) -> None:
    @server.tool(
        name="ads_set_campaign_status",
        title="Enable or pause a campaign",
        description=(
            "Enable (start serving and spending) or pause a campaign. The preview shows the "
            "daily budget. Needs acknowledge_risk=true and a person's approval."
        ),
        annotations=ACTIVATE,
    )
    async def ads_set_campaign_status(
        campaign_id: Id,
        status: NewStatus,
        customer_id: CustomerArg = None,
        login_customer_id: LoginArg = None,
        confirmation_token: Token = None,
        acknowledge_risk: Acknowledge = False,
        human: Human = None,
    ) -> WriteOutput:
        def read(t: Target) -> StatusRead:
            camp = t.one(campaign_query(campaign_id), f"Campaign {campaign_id}")
            budget = _money_text(t.money(get(camp, "campaignBudget.amountMicros")))
            return (
                M.resource(t.cid, "campaigns", campaign_id),
                get(camp, "campaign.status"),
                f"campaign {campaign_id} ({text(get(camp, 'campaign.name'))})",
                [f"Enabling starts serving ads and spending: daily budget {budget}."],
            )

        return await _set_status(
            ctx, human, tool="ads_set_campaign_status", what="campaign", service="campaigns",
            read=read, ids={"campaign_id": campaign_id}, status=status,
            customer_id=customer_id, login_customer_id=login_customer_id,
            confirmation_token=confirmation_token, acknowledge_risk=acknowledge_risk,
        )  # fmt: skip

    @server.tool(
        name="ads_set_ad_group_status",
        title="Enable or pause an ad group",
        description="Enable or pause an ad group. Needs acknowledge_risk=true and approval.",
        annotations=ACTIVATE,
    )
    async def ads_set_ad_group_status(
        ad_group_id: Id,
        status: NewStatus,
        customer_id: CustomerArg = None,
        login_customer_id: LoginArg = None,
        confirmation_token: Token = None,
        acknowledge_risk: Acknowledge = False,
        human: Human = None,
    ) -> WriteOutput:
        def read(t: Target) -> StatusRead:
            group = t.one(ad_group_query(ad_group_id), f"Ad group {ad_group_id}")
            warnings = []
            if get(group, "campaign.status") != "ENABLED":
                warnings.append("Its campaign is not enabled, so it won't serve yet.")
            return (
                M.resource(t.cid, "adGroups", ad_group_id),
                get(group, "adGroup.status"),
                f"ad group {ad_group_id} ({text(get(group, 'adGroup.name'))})",
                warnings,
            )

        return await _set_status(
            ctx, human, tool="ads_set_ad_group_status", what="ad group", service="adGroups",
            read=read, ids={"ad_group_id": ad_group_id}, status=status,
            customer_id=customer_id, login_customer_id=login_customer_id,
            confirmation_token=confirmation_token, acknowledge_risk=acknowledge_risk,
        )  # fmt: skip

    @server.tool(
        name="ads_set_ad_status",
        title="Enable or pause an ad",
        description="Enable or pause an ad. Needs acknowledge_risk=true and approval.",
        annotations=ACTIVATE,
    )
    async def ads_set_ad_status(
        ad_group_id: Id,
        ad_id: Id,
        status: NewStatus,
        customer_id: CustomerArg = None,
        login_customer_id: LoginArg = None,
        confirmation_token: Token = None,
        acknowledge_risk: Acknowledge = False,
        human: Human = None,
    ) -> WriteOutput:
        def read(t: Target) -> StatusRead:
            ad = t.one(ad_query(ad_group_id, ad_id), f"Ad {ad_id}")
            return (
                M.resource(t.cid, "adGroupAds", ad_group_id, ad_id),
                get(ad, "adGroupAd.status"),
                f"ad {ad_id} in ad group {ad_group_id}",
                [],
            )

        return await _set_status(
            ctx, human, tool="ads_set_ad_status", what="ad", service="adGroupAds", read=read,
            ids={"ad_group_id": ad_group_id, "ad_id": ad_id}, status=status,
            customer_id=customer_id, login_customer_id=login_customer_id,
            confirmation_token=confirmation_token, acknowledge_risk=acknowledge_risk,
        )  # fmt: skip

    @server.tool(
        name="ads_set_keyword_status",
        title="Enable or pause a keyword",
        description="Enable or pause a keyword. Needs acknowledge_risk=true and approval.",
        annotations=ACTIVATE,
    )
    async def ads_set_keyword_status(
        ad_group_id: Id,
        criterion_id: Id,
        status: NewStatus,
        customer_id: CustomerArg = None,
        login_customer_id: LoginArg = None,
        confirmation_token: Token = None,
        acknowledge_risk: Acknowledge = False,
        human: Human = None,
    ) -> WriteOutput:
        def read(t: Target) -> StatusRead:
            kw = t.one(keyword_query(ad_group_id, criterion_id), f"Keyword {criterion_id}")
            return (
                M.resource(t.cid, "adGroupCriteria", ad_group_id, criterion_id),
                get(kw, "adGroupCriterion.status"),
                f"keyword {text(get(kw, 'adGroupCriterion.keyword.text'))!r}",
                [],
            )

        return await _set_status(
            ctx, human, tool="ads_set_keyword_status", what="keyword",
            service="adGroupCriteria", read=read,
            ids={"ad_group_id": ad_group_id, "criterion_id": criterion_id}, status=status,
            customer_id=customer_id, login_customer_id=login_customer_id,
            confirmation_token=confirmation_token, acknowledge_risk=acknowledge_risk,
        )  # fmt: skip


# ---- delete ------------------------------------------------------------------------------------
async def _remove(
    ctx: ToolContext,
    human: Any,
    *,
    tool: str,
    service: str,
    read: Callable[["Target"], RemoveRead],
    ids: dict[str, Any],
    confirm: str,
    confirm_what: str,
    customer_id: str | None,
    login_customer_id: str | None,
    confirmation_token: str | None,
    acknowledge_risk: bool,
) -> WriteOutput:
    state: dict[str, Any] = {}

    def plan() -> Plan:
        t = Target(ctx, customer_id, login_customer_id)
        rn, status, actual, label, warnings = read(t)
        if status == "REMOVED":
            return Plan(target=label, changes={}, no_change=True)
        _confirm_text(confirm, actual, confirm_what)
        op = M.remove(rn)
        t.validate(service, [op])
        state.update(t=t, op=op)
        return Plan(
            target=label,
            changes={"status": {"before": status, "after": "REMOVED"}},
            warnings=[REMOVED_WARNING, *warnings],
            irreversible=True,
            needs_ack=True,
            bind={"status": status, "name": actual},
        )

    def apply() -> dict[str, Any]:
        return dict(state["t"].apply(service, [state["op"]]))

    return await guarded_write(
        ctx,
        human,
        tool=tool,
        params={
            **ids,
            f"confirm_{confirm_what}": confirm,
            **_scope(customer_id, login_customer_id),
        },
        plan_fn=plan,
        apply_fn=apply,
        token=confirmation_token,
        acknowledge=acknowledge_risk,
    )


def _register_delete(server: MCPServer, ctx: ToolContext) -> None:
    @server.tool(
        name="ads_remove_campaign",
        title="Remove a campaign (irreversible)",
        description=(
            "Set a campaign to REMOVED. This can't be undone: it can't be enabled again. Pass "
            "confirm_name with the campaign's exact current name, acknowledge_risk=true, and "
            "a person approves. To stop spending reversibly, pause it instead."
        ),
        annotations=DELETE,
    )
    async def ads_remove_campaign(
        campaign_id: Id,
        confirm_name: Confirm,
        customer_id: CustomerArg = None,
        login_customer_id: LoginArg = None,
        confirmation_token: Token = None,
        acknowledge_risk: Acknowledge = False,
        human: Human = None,
    ) -> WriteOutput:
        def read(t: Target) -> RemoveRead:
            camp = t.one(campaign_query(campaign_id), f"Campaign {campaign_id}")
            name = get(camp, "campaign.name")
            return (
                M.resource(t.cid, "campaigns", campaign_id),
                get(camp, "campaign.status"),
                name,
                f"campaign {campaign_id} ({text(name)})",
                ["Its ad groups, ads and keywords stop serving with it."],
            )

        return await _remove(
            ctx, human, tool="ads_remove_campaign", service="campaigns", read=read,
            ids={"campaign_id": campaign_id}, confirm=confirm_name, confirm_what="name",
            customer_id=customer_id, login_customer_id=login_customer_id,
            confirmation_token=confirmation_token, acknowledge_risk=acknowledge_risk,
        )  # fmt: skip

    @server.tool(
        name="ads_remove_ad_group",
        title="Remove an ad group (irreversible)",
        description=(
            "Set an ad group to REMOVED (can't be undone). Pass confirm_name with its exact "
            "current name and acknowledge_risk=true; a person approves."
        ),
        annotations=DELETE,
    )
    async def ads_remove_ad_group(
        ad_group_id: Id,
        confirm_name: Confirm,
        customer_id: CustomerArg = None,
        login_customer_id: LoginArg = None,
        confirmation_token: Token = None,
        acknowledge_risk: Acknowledge = False,
        human: Human = None,
    ) -> WriteOutput:
        def read(t: Target) -> RemoveRead:
            group = t.one(ad_group_query(ad_group_id), f"Ad group {ad_group_id}")
            name = get(group, "adGroup.name")
            return (
                M.resource(t.cid, "adGroups", ad_group_id),
                get(group, "adGroup.status"),
                name,
                f"ad group {ad_group_id} ({text(name)})",
                [],
            )

        return await _remove(
            ctx, human, tool="ads_remove_ad_group", service="adGroups", read=read,
            ids={"ad_group_id": ad_group_id}, confirm=confirm_name, confirm_what="name",
            customer_id=customer_id, login_customer_id=login_customer_id,
            confirmation_token=confirmation_token, acknowledge_risk=acknowledge_risk,
        )  # fmt: skip

    @server.tool(
        name="ads_remove_keyword",
        title="Remove a keyword (irreversible)",
        description=(
            "Remove a keyword or ad-group negative keyword (can't be undone; add it again "
            "instead). Pass confirm_text with its exact text and acknowledge_risk=true."
        ),
        annotations=DELETE,
    )
    async def ads_remove_keyword(
        ad_group_id: Id,
        criterion_id: Id,
        confirm_text: Confirm,
        customer_id: CustomerArg = None,
        login_customer_id: LoginArg = None,
        confirmation_token: Token = None,
        acknowledge_risk: Acknowledge = False,
        human: Human = None,
    ) -> WriteOutput:
        def read(t: Target) -> RemoveRead:
            kw = t.one(keyword_query(ad_group_id, criterion_id), f"Keyword {criterion_id}")
            kw_text = get(kw, "adGroupCriterion.keyword.text")
            kind = "negative keyword" if get(kw, "adGroupCriterion.negative") else "keyword"
            return (
                M.resource(t.cid, "adGroupCriteria", ad_group_id, criterion_id),
                get(kw, "adGroupCriterion.status"),
                kw_text,
                f"{kind} {text(kw_text)!r} in ad group {ad_group_id}",
                [],
            )

        return await _remove(
            ctx, human, tool="ads_remove_keyword", service="adGroupCriteria", read=read,
            ids={"ad_group_id": ad_group_id, "criterion_id": criterion_id},
            confirm=confirm_text, confirm_what="text", customer_id=customer_id,
            login_customer_id=login_customer_id, confirmation_token=confirmation_token,
            acknowledge_risk=acknowledge_risk,
        )  # fmt: skip

    @server.tool(
        name="ads_remove_negative_keyword",
        title="Remove a campaign negative keyword",
        description=(
            "Remove a campaign-level negative keyword, so matching searches can show ads "
            "again. Pass confirm_text with its exact text and acknowledge_risk=true. For "
            "ad-group negatives use ads_remove_keyword."
        ),
        annotations=DELETE,
    )
    async def ads_remove_negative_keyword(
        campaign_id: Id,
        criterion_id: Id,
        confirm_text: Confirm,
        customer_id: CustomerArg = None,
        login_customer_id: LoginArg = None,
        confirmation_token: Token = None,
        acknowledge_risk: Acknowledge = False,
        human: Human = None,
    ) -> WriteOutput:
        def read(t: Target) -> RemoveRead:
            rows = _keyword_rows(t.rows(campaign_negatives_query(campaign_id)), "campaignCriterion")
            match = next((r for r in rows if r["criterion_id"] == str(criterion_id)), None)
            if match is None:
                raise AdsApiError(
                    "not_found", f"Negative keyword {criterion_id} not found in the campaign."
                )
            return (
                M.resource(t.cid, "campaignCriteria", campaign_id, criterion_id),
                "ENABLED",
                match["text"],
                f"campaign negative {text(match['text'])!r} in campaign {campaign_id}",
                ["Searches matching it can show your ads again."],
            )

        return await _remove(
            ctx, human, tool="ads_remove_negative_keyword", service="campaignCriteria",
            read=read, ids={"campaign_id": campaign_id, "criterion_id": criterion_id},
            confirm=confirm_text, confirm_what="text", customer_id=customer_id,
            login_customer_id=login_customer_id, confirmation_token=confirmation_token,
            acknowledge_risk=acknowledge_risk,
        )  # fmt: skip
