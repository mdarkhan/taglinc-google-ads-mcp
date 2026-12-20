"""Write tools over MCP against the demo fake: previews, Google-side validation, approval,
and the Google Ads-specific safety rules (paused campaigns, budget confirmation, REMOVED).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from mcp import Client

from taglinc_google_ads_mcp.demo import DEMO_CUSTOMER_IDS, FakeAdsServer
from tests.ads_helpers import audit_outcomes, call, error_of, make_server, preview_then_apply

SHOES = DEMO_CUSTOMER_IDS[0]
ACK = {"acknowledge_risk": True}


def store(fake: FakeAdsServer) -> Any:
    return fake.accounts[SHOES]


def applied_mutations(fake: FakeAdsServer) -> list[dict[str, Any]]:
    return [m for m in fake.mutations if not m.get("validateOnly")]


async def apply(
    tmp_path: Path, fake: FakeAdsServer, tool: str, args: dict[str, Any], **extra: Any
) -> tuple[dict[str, Any], dict[str, Any]]:
    preview, applied = await preview_then_apply(make_server(tmp_path, fake), tool, args, **extra)
    assert applied.is_error is False, applied.content
    return preview, applied.structured_content


async def preview_of(
    tmp_path: Path, tool: str, args: dict[str, Any], fake: FakeAdsServer | None = None
) -> dict[str, Any]:
    result = await call(make_server(tmp_path, fake), tool, args)
    assert result.is_error is False, result.content
    out: dict[str, Any] = result.structured_content
    return out


# ---- create ---------------------------------------------------------------------------------
async def test_preview_changes_nothing_and_is_validated_by_google(tmp_path: Path) -> None:
    fake = FakeAdsServer()
    out = await preview_of(
        tmp_path, "ads_create_budget", {"name": "Test budget", "daily_amount": "12.5"}, fake
    )
    assert out["status"] == "preview"
    assert out["changes"]["create_budget"]["daily_amount"] == {
        "amount_micros": 12_500_000,
        "amount": "12.5",
        "currency": "USD",
    }
    assert out["changes"]["create_budget"]["estimated_monthly_maximum"]["amount"] == "380"
    assert [m.get("validateOnly") for m in fake.mutations] == [True]
    assert applied_mutations(fake) == []


async def test_create_budget_campaign_ad_group_keywords(tmp_path: Path, dialog: Any) -> None:
    fake = FakeAdsServer()
    _, budget = await apply(
        tmp_path, fake, "ads_create_budget", {"name": "Spring budget", "daily_amount": 20}
    )
    budget_id = int(budget["result"]["budget_id"])
    preview, campaign = await apply(
        tmp_path,
        fake,
        "ads_create_campaign",
        {"name": "Spring Search", "budget_id": budget_id, "bidding": "MAXIMIZE_CLICKS"},
    )
    assert preview["changes"]["create_campaign"]["status"] == "PAUSED"
    assert any("PAUSED" in w for w in preview["warnings"])
    created = applied_mutations(fake)[-1]["operations"][0]["create"]
    assert created["status"] == "PAUSED"
    assert created["containsEuPoliticalAdvertising"] == "DOES_NOT_CONTAIN_EU_POLITICAL_ADVERTISING"
    assert "targetSpend" in created
    campaign_id = int(campaign["result"]["campaign_id"])
    assert next(c for c in store(fake).campaigns if c.id == str(campaign_id)).status == "PAUSED"

    _, group = await apply(
        tmp_path,
        fake,
        "ads_create_ad_group",
        {"campaign_id": campaign_id, "name": "Running", "cpc_bid": "1.20"},
    )
    group_id = int(group["result"]["ad_group_id"])
    new_group = next(g for g in store(fake).ad_groups if g["id"] == str(group_id))
    assert new_group["status"] == "PAUSED"

    _, keywords = await apply(
        tmp_path,
        fake,
        "ads_add_keywords",
        {
            "ad_group_id": group_id,
            "keywords": [
                {"text": "spring  running shoes", "match_type": "PHRASE"},
                {"text": "buy trainers", "match_type": "EXACT", "cpc_bid": 2},
            ],
        },
    )
    assert len(keywords["result"]["ids"]) == 2
    texts = {k["text"] for k in store(fake).keywords if k["adGroup"] == str(group_id)}
    assert texts == {"spring running shoes", "buy trainers"}
    assert len(dialog.asked) == 4  # a person approved every change
    assert audit_outcomes(tmp_path).count("applied") == 4


async def test_duplicate_campaign_name_is_rejected_at_preview(tmp_path: Path) -> None:
    fake = FakeAdsServer()
    result = await call(
        make_server(tmp_path, fake),
        "ads_create_campaign",
        {"name": "Brand Search", "budget_id": 5001},
    )
    error = error_of(result)
    assert error["kind"] == "invalid_argument"
    assert error["google_ads_errors"][0]["code"] == "campaignError.DUPLICATE_CAMPAIGN_NAME"
    assert applied_mutations(fake) == []


async def test_campaign_on_used_budget_warns_and_unknown_budget_fails(tmp_path: Path) -> None:
    shared = await preview_of(tmp_path, "ads_create_campaign", {"name": "New", "budget_id": 5003})
    assert any("already used by" in w for w in shared["warnings"])
    missing = await call(
        make_server(tmp_path), "ads_create_campaign", {"name": "New", "budget_id": 999}
    )
    assert error_of(missing)["kind"] == "not_found"


async def test_add_keywords_skips_duplicates(tmp_path: Path) -> None:
    out = await preview_of(
        tmp_path,
        "ads_add_keywords",
        {
            "ad_group_id": 2021,
            "keywords": [
                {"text": "Running Shoes", "match_type": "BROAD"},
                {"text": "marathon shoes", "match_type": "PHRASE"},
            ],
        },
    )
    assert out["changes"]["add_keywords"] == ["marathon shoes [PHRASE]"]
    assert any("skipped" in w for w in out["warnings"])
    assert any("start serving right away" in w for w in out["warnings"])
    only_dupes = await preview_of(
        tmp_path,
        "ads_add_keywords",
        {"ad_group_id": 2021, "keywords": [{"text": "shoes", "match_type": "BROAD"}]},
    )
    assert only_dupes["status"] == "no_change"


async def test_add_keywords_leaves_out_keywords_google_rejects(tmp_path: Path) -> None:
    # Found in the live test (ADS-11): one bad keyword used to fail the whole preview.
    fake = FakeAdsServer()
    keywords = [
        {"text": "trail shoes", "match_type": "PHRASE"},
        {"text": "bad keyword @#!", "match_type": "BROAD"},
    ]
    preview, applied = await apply(
        tmp_path, fake, "ads_add_keywords", {"ad_group_id": 2021, "keywords": keywords}
    )
    assert preview["changes"]["add_keywords"] == ["trail shoes [PHRASE]"]
    assert any("KEYWORD_HAS_INVALID_CHARS" in w for w in preview["warnings"])
    assert len(applied["result"]["ids"]) == 1
    assert applied["result"].get("failed_operations") is None
    all_bad = await call(
        make_server(tmp_path, fake),
        "ads_add_keywords",
        {"ad_group_id": 2021, "keywords": [{"text": "only @bad"}]},
    )
    error = error_of(all_bad)
    assert error["kind"] == "invalid_argument"
    assert "only @bad" in error["message"]


async def test_keyword_input_validation(tmp_path: Path) -> None:
    server = make_server(tmp_path)
    too_many_words = await call(
        server,
        "ads_add_keywords",
        {"ad_group_id": 2021, "keywords": [{"text": " ".join(["w"] * 11)}]},
    )
    assert too_many_words.is_error is True
    unknown_field = await call(
        server, "ads_add_keywords", {"ad_group_id": 2021, "keywords": [{"text": "x", "bid": 1}]}
    )
    assert unknown_field.is_error is True


async def test_negative_keywords_warn_about_blocking_own_keywords(tmp_path: Path) -> None:
    fake = FakeAdsServer()
    preview, applied = await apply(
        tmp_path,
        fake,
        "ads_add_negative_keywords",
        {
            "campaign_id": 102,
            "keywords": [
                {"text": "shoes", "match_type": "BROAD"},
                {"text": "repair", "match_type": "PHRASE"},
                {"text": "jobs", "match_type": "BROAD"},
            ],
        },
    )
    assert preview["changes"]["add_negative_keywords"] == ["shoes [BROAD]", "repair [PHRASE]"]
    assert any(
        "would block your own keyword" in w and "running shoes" in w for w in preview["warnings"]
    )
    assert any("Already negative" in w for w in preview["warnings"])
    assert {n["text"] for n in store(fake).campaign_negatives} == {"jobs", "shoes", "repair"}
    assert len(applied["result"]["ids"]) == 2


async def test_ad_group_negatives_and_target_choice(tmp_path: Path) -> None:
    fake = FakeAdsServer()
    await apply(
        tmp_path,
        fake,
        "ads_add_negative_keywords",
        {"ad_group_id": 2022, "keywords": [{"text": "size guide", "match_type": "PHRASE"}]},
    )
    negatives = [k for k in store(fake).keywords if k["adGroup"] == "2022" and k["negative"]]
    assert [k["text"] for k in negatives] == ["size guide"]
    both = await call(
        make_server(tmp_path, fake),
        "ads_add_negative_keywords",
        {"campaign_id": 102, "ad_group_id": 2022, "keywords": [{"text": "x"}]},
    )
    assert "either campaign_id or ad_group_id" in error_of(both)["message"]


# ---- update -----------------------------------------------------------------------------------
async def test_update_campaign_shows_before_after(tmp_path: Path) -> None:
    fake = FakeAdsServer()
    preview, _ = await apply(
        tmp_path,
        fake,
        "ads_update_campaign",
        {"campaign_id": 101, "name": "Brand Search 2026", "search_partners": False},
    )
    assert preview["changes"] == {
        "name": {"before": "Brand Search", "after": "Brand Search 2026"},
        "search_partners": {"before": True, "after": False},
    }
    update = applied_mutations(fake)[-1]["operations"][0]
    assert update["updateMask"] == "name,networkSettings.targetSearchNetwork"
    assert next(c for c in store(fake).campaigns if c.id == "101").name == "Brand Search 2026"
    same = await preview_of(
        tmp_path, "ads_update_campaign", {"campaign_id": 101, "name": "Brand Search 2026"}, fake
    )
    assert same["status"] == "no_change"


async def test_update_ad_group_and_keyword_bids(tmp_path: Path) -> None:
    fake = FakeAdsServer()
    preview, _ = await apply(
        tmp_path, fake, "ads_update_ad_group", {"ad_group_id": 2021, "cpc_bid": "1.75"}
    )
    assert preview["changes"]["cpc_bid"]["before"]["amount"] == "1.5"
    assert preview["changes"]["cpc_bid"]["after"]["amount"] == "1.75"
    preview, _ = await apply(
        tmp_path,
        fake,
        "ads_update_keyword",
        {"ad_group_id": 2021, "criterion_id": 4021, "cpc_bid": 1.6},
    )
    assert preview["changes"]["cpc_bid"]["after"]["currency"] == "USD"
    negative = await call(
        make_server(tmp_path, fake),
        "ads_update_keyword",
        {"ad_group_id": 2021, "criterion_id": 4024, "cpc_bid": 1},
    )
    assert "no bid" in error_of(negative)["message"]


# ---- budget -----------------------------------------------------------------------------------
async def test_budget_change_preview_and_acknowledgement(tmp_path: Path) -> None:
    fake = FakeAdsServer()
    args: dict[str, Any] = {"budget_id": 5002, "daily_amount": 50}
    async with Client(make_server(tmp_path, fake)) as client:
        preview = (await client.call_tool("ads_update_budget", args)).structured_content
        change = preview["changes"]["budget"]
        assert change["daily_budget_before"]["amount"] == "40"
        assert change["daily_budget_after"]["amount"] == "50"
        assert change["change_percent"] == 25.0
        assert change["estimated_monthly_change"]["amount"] == "304"
        assert preview["requires_acknowledgement"] is True
        args["confirmation_token"] = preview["confirmation_token"]
        missing_ack = await client.call_tool("ads_update_budget", args)
        assert "acknowledge_risk=true" in error_of(missing_ack)["message"]
        applied = await client.call_tool("ads_update_budget", {**args, **ACK})
    assert applied.structured_content["status"] == "applied"
    budget = next(b for b in store(fake).budgets if b["id"] == "5002")
    assert budget["amountMicros"] == "50000000"


async def test_shared_budget_lists_every_campaign(tmp_path: Path) -> None:
    out = await preview_of(tmp_path, "ads_update_budget", {"budget_id": 5003, "daily_amount": 25})
    assert set(out["changes"]["campaigns_using_it"]) == {
        "Display Remarketing",
        "Competitor Search",
    }
    assert any("Shared budget: this changes 2 campaigns" in w for w in out["warnings"])


async def test_large_budget_increase_needs_extra_confirmation(tmp_path: Path) -> None:
    fake = FakeAdsServer()
    args: dict[str, Any] = {"budget_id": 5001, "daily_amount": 100}
    async with Client(make_server(tmp_path, fake)) as client:
        preview = (await client.call_tool("ads_update_budget", args)).structured_content
        assert preview["changes"]["budget"]["is_large_increase"] is True
        token = {"confirmation_token": preview["confirmation_token"], **ACK}
        refused = await client.call_tool("ads_update_budget", {**args, **token})
        assert "confirm_large_increase=true" in error_of(refused)["message"]
        assert applied_mutations(fake) == []
        confirmed = {**args, "confirm_large_increase": True}
        preview = (await client.call_tool("ads_update_budget", confirmed)).structured_content
        applied = await client.call_tool(
            "ads_update_budget",
            {**confirmed, "confirmation_token": preview["confirmation_token"], **ACK},
        )
    assert applied.is_error is False


async def test_budget_changed_elsewhere_invalidates_token(tmp_path: Path) -> None:
    fake = FakeAdsServer()
    args: dict[str, Any] = {"budget_id": 5002, "daily_amount": 45}
    async with Client(make_server(tmp_path, fake)) as client:
        preview = (await client.call_tool("ads_update_budget", args)).structured_content
        next(b for b in store(fake).budgets if b["id"] == "5002")["amountMicros"] = "41000000"
        result = await client.call_tool(
            "ads_update_budget",
            {**args, "confirmation_token": preview["confirmation_token"], **ACK},
        )
    assert "doesn't match" in error_of(result)["message"]
    assert applied_mutations(fake) == []


# ---- activate ---------------------------------------------------------------------------------
async def test_enable_paused_campaign_warns_about_spend(tmp_path: Path) -> None:
    fake = FakeAdsServer()
    preview, _ = await apply(
        tmp_path,
        fake,
        "ads_set_campaign_status",
        {"campaign_id": 105, "status": "ENABLED"},
        **ACK,
    )
    assert preview["changes"]["status"] == {"before": "PAUSED", "after": "ENABLED"}
    assert any("spending: daily budget 20 USD" in w for w in preview["warnings"])
    assert next(c for c in store(fake).campaigns if c.id == "105").status == "ENABLED"


async def test_pause_and_no_change(tmp_path: Path) -> None:
    fake = FakeAdsServer()
    args = {"campaign_id": 101, "status": "PAUSED"}
    preview, _ = await apply(tmp_path, fake, "ads_set_campaign_status", args, **ACK)
    assert preview["warnings"] == ["The campaign stops serving and spending."]
    again = await preview_of(tmp_path, "ads_set_campaign_status", args, fake)
    assert again["status"] == "no_change"


async def test_status_of_ad_group_ad_and_keyword(tmp_path: Path) -> None:
    fake = FakeAdsServer()
    preview, _ = await apply(
        tmp_path,
        fake,
        "ads_set_ad_group_status",
        {"ad_group_id": 2051, "status": "ENABLED"},
        **ACK,
    )
    assert any("campaign is not enabled" in w for w in preview["warnings"])
    await apply(
        tmp_path,
        fake,
        "ads_set_ad_status",
        {"ad_group_id": 2021, "ad_id": 3022, "status": "PAUSED"},
        **ACK,
    )
    assert next(a for a in store(fake).ads if a["id"] == "3022")["status"] == "PAUSED"
    await apply(
        tmp_path,
        fake,
        "ads_set_keyword_status",
        {"ad_group_id": 2021, "criterion_id": 4022, "status": "PAUSED"},
        **ACK,
    )
    assert next(k for k in store(fake).keywords if k["id"] == "4022")["status"] == "PAUSED"


# ---- delete -----------------------------------------------------------------------------------
async def test_remove_campaign_needs_exact_name(tmp_path: Path) -> None:
    fake = FakeAdsServer()
    wrong = await call(
        make_server(tmp_path, fake),
        "ads_remove_campaign",
        {"campaign_id": 105, "confirm_name": "old promo"},
    )
    assert "confirm_name must be exactly" in error_of(wrong)["message"]
    args = {"campaign_id": 105, "confirm_name": "Old Promo (paused)"}
    preview, applied = await apply(tmp_path, fake, "ads_remove_campaign", args, **ACK)
    assert preview["irreversible"] is True
    assert preview["requires_acknowledgement"] is True
    assert "can't be undone" in preview["warnings"][0]
    assert applied["status"] == "applied"
    assert next(c for c in store(fake).campaigns if c.id == "105").status == "REMOVED"
    again = await preview_of(tmp_path, "ads_remove_campaign", args, fake)
    assert again["status"] == "no_change"
    enable = await call(
        make_server(tmp_path, fake),
        "ads_set_campaign_status",
        {"campaign_id": 105, "status": "ENABLED"},
    )
    assert "REMOVED" in error_of(enable)["message"]


async def test_remove_ad_group_keyword_and_campaign_negative(tmp_path: Path) -> None:
    fake = FakeAdsServer()
    await apply(
        tmp_path,
        fake,
        "ads_remove_ad_group",
        {"ad_group_id": 2051, "confirm_name": "Summer Sale"},
        **ACK,
    )
    await apply(
        tmp_path,
        fake,
        "ads_remove_keyword",
        {"ad_group_id": 2021, "criterion_id": 4022, "confirm_text": "shoes"},
        **ACK,
    )
    preview, _ = await apply(
        tmp_path,
        fake,
        "ads_remove_negative_keyword",
        {"campaign_id": 102, "criterion_id": 4091, "confirm_text": "jobs"},
        **ACK,
    )
    assert any("can show your ads again" in w for w in preview["warnings"])
    assert store(fake).campaign_negatives == []
    assert next(k for k in store(fake).keywords if k["id"] == "4022")["status"] == "REMOVED"
    missing = await call(
        make_server(tmp_path, fake),
        "ads_remove_negative_keyword",
        {"campaign_id": 102, "criterion_id": 4091, "confirm_text": "jobs"},
    )
    assert error_of(missing)["kind"] == "not_found"


async def test_declined_approval_changes_nothing(tmp_path: Path, dialog: Any) -> None:
    dialog.answer = "declined"
    fake = FakeAdsServer()
    _, applied = await preview_then_apply(
        make_server(tmp_path, fake),
        "ads_remove_campaign",
        {"campaign_id": 105, "confirm_name": "Old Promo (paused)"},
        **ACK,
    )
    assert applied.is_error is True
    assert applied_mutations(fake) == []
    assert "Approve only if you asked" in dialog.asked[0][1]
    assert "can't be undone" in dialog.asked[0][1]


async def test_list_negative_keywords_read_tool(tmp_path: Path) -> None:
    out = await preview_of(tmp_path, "ads_list_negative_keywords", {"campaign_id": 102})
    assert [(i["criterion_id"], i["text"]) for i in out["items"]] == [("4091", "jobs")]


async def test_demo_mode_labels_write_previews(tmp_path: Path) -> None:
    from taglinc_google_ads_mcp.config import load_settings
    from taglinc_google_ads_mcp.server import build_server

    settings = load_settings(
        {
            "TAGLINC_GOOGLE_ADS_DEMO": "1",
            "TAGLINC_GOOGLE_ADS_CAPABILITIES": "read,budget",
            "TAGLINC_GOOGLE_ADS_CONFIG_DIR": str(tmp_path),
        }
    )
    result = await call(
        build_server(settings), "ads_update_budget", {"budget_id": 5002, "daily_amount": 41}
    )
    assert result.structured_content["warnings"][0].startswith("DEMO MODE")
