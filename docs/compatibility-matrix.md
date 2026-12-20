# Compatibility matrix

A status is changed only after a recorded test: client name and version, OS, transport,
protocol version, date, and the steps run. Results for TagLinc's GA4 and GTM servers don't
count here; this server is tested on its own.

| Status | Meaning |
|---|---|
| VERIFIED | Installed, connected, tools listed and called successfully; evidence recorded below |
| PARTIALLY VERIFIED | Connected, but some flow untested or failing; details in notes |
| NOT VERIFIED | Not tested yet |
| NOT SUPPORTED | The client can't run this server in this mode (e.g. no STDIO support) |

| Client | Transport | Status | Evidence |
|---|---|---|---|
| MCP Python SDK client (automated tests) | STDIO | Automated protocol tests pass; not a user-facing client | `tests/protocol/` |
| MCP Inspector (CLI mode) | STDIO | VERIFIED (demo mode): all 41 tools listed with the strict schema check and no warnings; diagnostics, budget preview, not-found and invalid-GAQL calls | [Test 5](#test-5--mcp-inspector-cli-demo-mode-2026-12-20) |
| Claude Desktop (Chat) | STDIO | VERIFIED (demo mode): diagnostics, budget change approved in TagLinc's dialog, campaign pause declined with Cancel. Real Google login not yet tried | [Test 8](#test-8--claude-desktop-chat-demo-mode-2026-12-20) |
| Claude Code | STDIO | VERIFIED (demo mode): Code tab of the Claude desktop app called 4 tools (server info, diagnostics, budget preview, not-found); headless CLI connected and listed tools | [Test 6](#test-6--claude-code-demo-mode-2026-12-20) |
| OpenAI Codex CLI | STDIO | NOT VERIFIED | — |
| ChatGPT (developer mode) | Remote HTTPS (self-hosted) | NOT VERIFIED | — |
| Gemini CLI | STDIO | NOT VERIFIED: 0.73.0 read the workspace config, but Google no longer accepts Gemini CLI sign-in for personal Google accounts; needs a Gemini API key or a Cloud project | [Test 7](#test-7--gemini-cli-2026-12-20) |
| Antigravity (desktop app) | STDIO | VERIFIED (demo mode, read only): 2.42.0 called `ads_server_info`, `ads_list_accessible_customers` and `ads_account_report`; write approval not tried | [Test 9](#test-9--antigravity-demo-mode-2026-12-20) |
| Cursor | STDIO | NOT VERIFIED | — |
| VS Code | STDIO | NOT VERIFIED | — |
| Windsurf | STDIO | NOT VERIFIED | — |
| Cline | STDIO | NOT VERIFIED | — |
| Roo Code | STDIO | NOT VERIFIED | — |
| Continue | STDIO | NOT VERIFIED | — |
| Real Google Ads API | — | PARTIALLY VERIFIED: OAuth login and all read and analyze tools on a production account through a Manager account; all write groups (create, update, budget, activate, delete) in a **test account** through a test Manager, including `validateOnly` previews, partial failures and update masks. Writes on a production account not tested | [Test 1](#test-1--real-google-ads-api-read-only-setup-check-2026-12-11), [Test 2](#test-2--real-google-ads-api-read-and-analyze-tools-2026-12-11), [Test 3](#test-3--real-google-ads-api-diagnostics-2026-12-11), [Test 10](#test-10--real-google-ads-api-writes-in-a-test-account-2026-12-20) |

Test records are added here as each test runs.

## Test 1 — real Google Ads API, read-only setup check (2026-12-11)

- Setup: macOS (arm64), Python 3.12, development build at milestone ADS-2, API v26. Own
  Desktop OAuth client in a Google Cloud project with **Explorer** access; no developer token.
- `auth login --client-secrets …`: consent for the single `adwords` scope in the browser,
  credential stored in the macOS keyring.
- `doctor --online` with a Manager account as `TAGLINC_GOOGLE_ADS_LOGIN_CUSTOMER_ID` and a
  client account as default customer: refresh OK; `customers:listAccessibleCustomers`
  returned the accounts; a `googleAds:search` on `customer` returned currency, time zone and
  `testAccount: false` (a production account). Exit code 0.
- A search on a non-existent customer ID returned HTTP 404 with a `GoogleAdsFailure`; it was
  mapped to `not_found` with code `authenticationError.CUSTOMER_NOT_FOUND` and a request ID.
- Observed response shape (`results`, `fieldMask`, `queryResourceConsumption`; `id` as a
  string, flags as booleans) is mirrored in the demo fake.
- Account IDs and names are deliberately not recorded here.

## Test 2 — real Google Ads API, read and analyze tools (2026-12-11)

- Setup as in Test 1 (milestone ADS-4 build, API v26, Explorer access, Manager account as
  `login-customer-id`, a production client account as default). Read-only: no mutate call.
- Every read and analyze tool was called once in-process through the MCP client; all 20
  returned results. About 30 operations were used.
- Found by this test and fixed: v26 has no `campaign.start_date` / `campaign.end_date`
  (`queryError.UNRECOGNIZED_FIELD`); the fields are now `campaign.start_date_time` /
  `campaign.end_date_time`. The campaign filter of `ads_list_recommendations` now uses
  `recommendation.campaign` and was re-checked live.
- Observed row shapes (int64 values such as `clicks`, `impressions`, `costMicros` and IDs as
  strings; conversions as JSON numbers; empty fields such as `qualityInfo` omitted) are
  mirrored in the demo fake.
- Account IDs, names and metric values are deliberately not recorded here.

## Test 3 — real Google Ads API, diagnostics (2026-12-11)

- Setup as in Test 2, milestone ADS-5 build. Read-only.
- `ads_campaign_diagnostics` and `ads_account_report` both returned results on a production
  account through a Manager account (11 operations in all).
- Checked before building: impression share fields are returned for Search, Shopping and
  Performance Max campaigns with enough data and left out otherwise; primary status reasons
  include `BUDGET_CONSTRAINED`, `HAS_ADS_DISAPPROVED`, `CAMPAIGN_ENDED`, `AD_GROUPS_PAUSED`.
  The rules treat a missing impression share as "not available", never 0.
- Found by the demo tests and fixed before the live run: campaigns without traffic return no
  row from a query with metrics, so their status is now read with a separate query.
- Finding codes, counts, IDs and names are deliberately not recorded here.

## Test 4 — Streamable HTTP, demo mode (2026-12-20)

- The real CLI (`taglinc-google-ads-mcp --demo serve --transport http --auth none`, loopback)
  was started as a subprocess and called with the MCP Python SDK's Streamable HTTP client.
- `tools/list` returned the tools of the enabled groups; `ads_campaign_diagnostics` returned
  results; `ads_update_budget` returned a preview, and applying it was refused with
  `permission` because this client has no MCP elicitation and an HTTP server shows no local
  dialog (intended).
- Found and fixed: uvicorn wrote its access log to stdout; all uvicorn logs now go to stderr.
- Bearer-token and OAuth resource-server modes are covered by the automated tests in
  `tests/integration/test_http.py`; a self-hosted HTTPS deployment hasn't been tried.

## Test 5 — MCP Inspector CLI, demo mode (2026-12-20)

| Field | Value |
|---|---|
| Client | `@modelcontextprotocol/inspector` 2.20.0, `--cli` |
| OS | macOS (arm64), Python 3.12, `mcp` 2.3 |
| Server | local virtual environment (milestone ADS-9 build), `TAGLINC_GOOGLE_ADS_DEMO=1`, all seven capability groups |
| Steps | `tools/list --strict`; `tools/call ads_campaign_diagnostics`; `tools/call ads_update_budget budget_id=5002 daily_amount=60` (no token); `tools/call ads_get_campaign campaign_id=999999`; `tools/call ads_gaql_query` with an `OR` condition |
| Result | 41 tools listed, no strict-schema warnings. Diagnostics returned 3 high, 2 medium and 2 low findings for the demo account. The budget call returned `status: preview` (40 → 60 USD, +50 %, monthly impact) and changed nothing. The unknown campaign returned `isError: true` with `not_found`. The `OR` query was refused with `invalid_argument` before any API call |
| Found | `ads_get_campaign` returned an empty list for an unknown ID; it now returns a `not_found` error (regression test added) |
| Not covered | Real Google login and the real Google Ads API |

## Test 6 — Claude Code, demo mode (2026-12-20)

| Field | Value |
|---|---|
| Client | Claude Code 2.1.353: (a) headless CLI `-p`; (b) the Code tab of the Claude desktop app, macOS (arm64) |
| Server | (a) `--mcp-config` file with the local command and `--strict-mcp-config` (the user's own settings were not read or changed), groups `read,analyze,budget`; (b) the `taglinc-google-ads-demo` entry written by `install-config --client claude-desktop`, all seven groups. Demo mode in both |
| Result (a) | The init event reported the server as `connected` and listed 25 tools (`mcp__taglinc-google-ads__ads_*`). The model didn't run: a CLI started from inside a Claude app session can't use the app's sign-in |
| Result (b) | Tools called: `ads_server_info` (API v26, demo mode, all groups); `ads_campaign_diagnostics` (3 high, 2 medium, 2 low findings); `ads_update_budget` without a token returned a preview (`no_change`, because Test 8 had already set the amount); `ads_get_campaign` with an unknown ID returned `not_found` |
| Not covered | Real Google login; approving a write from the Code tab |

## Test 7 — Gemini CLI (2026-12-20)

| Field | Value |
|---|---|
| Client | Gemini CLI 0.73.0, macOS (arm64), headless `-p` |
| Server | workspace `.gemini/settings.json` with the local command, demo mode |
| Result | Not reached. The CLI stopped at sign-in: Google no longer supports Gemini CLI for personal "Gemini Code Assist for individuals" accounts and points to Antigravity. A Gemini API key or a Google Cloud project is needed; none was used |
| Not covered | Everything after sign-in |

## Test 8 — Claude Desktop (Chat), demo mode (2026-12-20)

| Field | Value |
|---|---|
| Client | Claude Desktop (macOS), Chat |
| Server | `taglinc-google-ads-demo` entry added with `install-config --client claude-desktop --launcher local` (the previous config was backed up first), `TAGLINC_GOOGLE_ADS_DEMO=1`, all seven groups |
| Steps | Campaign diagnostics; "set budget 5002 to 45 a day" → preview, the user's "yes", TagLinc's dialog → Approve; "pause campaign 105" → preview, dialog → Cancel |
| Result | The server started and listed its tools. The budget changed from 40 to 45 USD (read back afterwards with `ads_campaign_diagnostics`). The pause returned "The user declined this change. Nothing was modified." (Claude Desktop's MCP log) |
| Not covered | Real Google login and the real API; MCP elicitation (Claude Desktop shows TagLinc's own dialog instead). The audit log isn't written in demo mode by design |

## Test 9 — Antigravity, demo mode (2026-12-20)

| Field | Value |
|---|---|
| Client | Antigravity 2.42.0 (macOS), agent chat |
| Server | `taglinc-google-ads-demo` entry added to `~/.gemini/config/mcp_config.json` with `install-config --client antigravity --launcher local` (backed up first), demo mode, all seven groups |
| Steps | "Give an account report with taglinc-google-ads-demo" |
| Result | The first model choice failed with a 503 from Google (no capacity) and then didn't find the server. With another model, the agent read the tool schemas and called `ads_server_info`, `ads_list_accessible_customers` and `ads_account_report` through `call_mcp_tool`. The answer labelled the data as demo data and showed the period comparison, top campaigns and diagnostics |
| Not covered | Write tools and the approval dialog; real Google login |

## Test 10 — real Google Ads API, writes in a test account (2026-12-20)

| Field | Value |
|---|---|
| Setup | A test Manager account and a test client account (USD), created for this under a separate Google account that has no production Manager; credential profile `adstest`; the same Explorer-level Cloud project. `doctor --online` reported the client as a test account. IDs are not recorded here |
| Client | The SDK's in-process `Client` driving the real (non-demo) server, all seven groups, `TAGLINC_GOOGLE_ADS_WRITE_APPROVAL=agent` because the maintainer approved the whole run in chat. Before every write the script checked `customer.test_account = true` |
| Steps | Create budget (5 USD/day), create Search campaign (created paused), create ad group; add 3 keywords (one with invalid characters); add a campaign negative keyword; rename the campaign; budget 5 → 6 USD (`acknowledge_risk`); pause and enable the ad group; read back; remove the negative keyword, both keywords, the ad group and the campaign |
| Result | Every step went preview → Google `validateOnly` check → token → apply, and the audit log has a `pending` and an `applied` entry for each of the 14 writes. Read-back showed the new name, `PAUSED` and 6 USD. Removals returned the removed resource names. 75 operations in all |
| Verified | `validateOnly` previews (a duplicate campaign name was refused at preview time with `campaignError.DUPLICATE_CAMPAIGN_NAME` and nothing was written); `partialFailureError` with `validateOnly` + `partialFailure` (Google named the failing operation, `criterionError.KEYWORD_HAS_INVALID_CHARS` at `operations[2]`); `updateMask` on campaign and budget updates; error details and request IDs |
| Found | (1) One rejected keyword failed the whole keyword preview; the preview now validates each keyword, leaves out the rejected ones with Google's reason and applies the rest (regression test added; the demo fake mirrors this API behaviour). (2) Google renames a non-shared budget to its campaign's name, also after a campaign rename; this is Google's behaviour, not a TagLinc change. (3) New ad groups start `PAUSED`, so the first status change was correctly reported as `no_change` |
| Left behind | Two test budgets (the API has no budget-remove tool in this server); nothing serves, since test accounts can't serve ads |
| Not covered | Writes on a production account; the native approval dialog with real data (checked in demo mode, Test 8) |
