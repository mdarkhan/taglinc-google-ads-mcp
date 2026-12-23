# Changelog

All notable changes to this project are documented here.
The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and the project uses [Semantic Versioning](https://semver.org/).

## [Unreleased]

### Documentation
- `AGENTS.md` with commands, layout, safety invariants and untrusted-content rules for AI
  coding agents, plus a `CLAUDE.md` that imports it.

### Added
- Project skeleton for TagLinc Google Ads MCP, an independent MCP server for the Google Ads API
  (milestone ADS-1): STDIO and optional Streamable HTTP transport, OAuth login with the single
  `adwords` scope (keyring storage, ADC, service accounts, revoke), capability groups
  `read`, `analyze`, `create`, `update`, `budget`, `activate`, `delete`, the shared write-safety
  pipeline (preview, bound single-use token, human approval, audit log), `install-config` for
  common MCP clients, and demo mode.
- Settings `TAGLINC_GOOGLE_ADS_DEFAULT_CUSTOMER_ID`, `TAGLINC_GOOGLE_ADS_LOGIN_CUSTOMER_ID`
  (sent as `login-customer-id`) and `TAGLINC_GOOGLE_ADS_REQUESTS_PER_MINUTE`.
- Google Ads REST client for API v26 (`customers:listAccessibleCustomers`).
- Tools `ads_server_info` and `ads_list_accessible_customers`.
- Google Ads error details (ADS-2): codes from `GoogleAdsFailure` (e.g.
  `authorizationError.CLOUD_PROJECT_NOT_APPROVED_FOR_PRODUCTION`), the failing field path and
  the request ID are returned in tool errors, with a specific hint for access-level, Manager
  account, terms-of-service, quota and sign-in problems.
- API layer (ADS-3): GAQL read-only validator and safe query builder (`services/gaql.py`),
  paged `search`, `searchStream`, field metadata (`googleAdsFields:search`), `mutate` with
  `validateOnly` previews and partial-failure reporting, micros/money and update-mask helpers,
  and an operations counter with the optional `TAGLINC_GOOGLE_ADS_DAILY_OPERATION_LIMIT` cap
  (shown in `ads_server_info`).
- Read tools (ADS-4): `ads_list_account_hierarchy`, `ads_get_customer`, `ads_list_campaigns`,
  `ads_get_campaign`, `ads_list_budgets`, `ads_list_ad_groups`, `ads_list_ads`,
  `ads_list_keywords`, `ads_list_conversion_actions`, `ads_list_recommendations`,
  `ads_gaql_query` (validated, read-only) and `ads_list_gaql_fields`.
- Analyze tools (ADS-4): `ads_performance_report`, `ads_compare_periods`,
  `ads_search_terms_report`, `ads_search_query_analysis` (n-gram waste and heuristic negative
  keyword candidates), `ads_ad_performance`, `ads_conversion_report` and
  `ads_device_network_report`. Observed values, calculated metrics (with formulas) and
  recommendations are kept apart; money is in the account currency.
- Diagnostics (ADS-5): `ads_campaign_diagnostics` (budget- and rank-limited campaigns,
  spend without conversions, no impressions, primary status reasons, disapproved ads, low
  quality scores, auto-tagging, silent conversion actions; each finding with evidence and
  an observed/heuristic basis) and `ads_account_report`. Rules in `docs/diagnostics.md`.
- Write tools (ADS-6), each in an opt-in group: `ads_create_budget`, `ads_create_campaign`
  (Search, always PAUSED), `ads_create_ad_group`, `ads_add_keywords`,
  `ads_add_negative_keywords` (create); `ads_update_campaign`, `ads_update_ad_group`,
  `ads_update_keyword` (update); `ads_update_budget` (budget); `ads_set_campaign_status`,
  `ads_set_ad_group_status`, `ads_set_ad_status`, `ads_set_keyword_status` (activate);
  `ads_remove_campaign`, `ads_remove_ad_group`, `ads_remove_keyword`,
  `ads_remove_negative_keyword` (delete). Previews are validated by Google
  (`validateOnly`); budget changes show before/after with currency and monthly effect.
- `ads_list_negative_keywords` (read).
- Demo mode serves synthetic accounts with 90 days of metrics and deliberate problems through
  a small GAQL engine, so every tool works offline.
- `doctor --online` checks Google Ads itself: accessible accounts, the Manager account, and the
  default account's currency, time zone and test/production status.
- TagLinc icon in MCP `serverInfo.icons` (embedded data URI) and in the MCPB bundle; TagLinc
  logo in the README.
- Packaging checks (ADS-8): the release workflow also blocks a tag whose version differs from
  the default in `scripts/install.sh` / `scripts/install.ps1`, and CI syntax-checks
  `install.ps1` with PowerShell.
- Monthly workflow `api-sunset.yml` (ADS-12): compares the pinned API version with Google's
  sunset-dates page and opens one issue 90 days before the sunset or if the version is no
  longer listed (`scripts/check_api_sunset.py`, standard library only).
- Guide for Google Ads test accounts in `docs/oauth-setup.md`.
- Client tests (ADS-9), demo mode: MCP Inspector, Claude Desktop (approve and decline in the
  dialog), Claude Code and Antigravity verified; results in `docs/compatibility-matrix.md`.

### Fixed
- In HTTP mode, uvicorn's access log went to stdout; all uvicorn logs now go to stderr.
- One keyword Google rejects (e.g. invalid characters) made the whole `ads_add_keywords` /
  `ads_add_negative_keywords` preview fail. The preview now checks each keyword with
  `validateOnly` + `partialFailure`, leaves out the rejected ones with Google's reason, and
  applies the rest (found in the live test-account run).
- `ads_get_campaign` returned an empty list for an unknown campaign ID; it now returns a
  `not_found` error (found with MCP Inspector).

### Notes
- No developer token is used: Google retired developer tokens on 2026-09-09. A token set in the
  environment is ignored and reported by `doctor` and `ads_server_info`.
