# Tools reference

Tool names start with `ads_`, so they don't collide with TagLinc's GA4, GTM and Meta servers
in the same client. Every tool has a title, input and output schema and accurate annotations
(`readOnlyHint`, `destructiveHint`, `idempotentHint`).

## Available now

Every account tool takes `customer_id` (default: `TAGLINC_GOOGLE_ADS_DEFAULT_CUSTOMER_ID`) and
`login_customer_id` (default: `TAGLINC_GOOGLE_ADS_LOGIN_CUSTOMER_ID`). List tools take
`limit` (1–1000, default 100) and say `truncated: true` when more items exist. Results include
the GAQL query that was sent.

### read

| Tool | What it does |
|---|---|
| `ads_server_info` | Version, API version, enabled groups, demo mode, default and Manager customer IDs, operations used in 24 h, credential status, setup notes. Never returns secrets. |
| `ads_list_accessible_customers` | Customer IDs the connected Google account can open directly. |
| `ads_list_account_hierarchy` | Client accounts under a Manager account (currency, time zone, status, test flag). |
| `ads_get_customer` | Account name, currency, time zone, status, Manager/test flags, auto-tagging, optimization score. |
| `ads_list_campaigns` | Campaigns: status, serving and primary status, channel, bidding, start/end, daily budget. Filter by `channel`; REMOVED hidden unless `include_removed`. |
| `ads_get_campaign` | One campaign incl. primary status reasons, network settings, final URL suffix, budget delivery. |
| `ads_list_budgets` | Budgets: amount, period, delivery, shared, how many campaigns use each. |
| `ads_list_ad_groups` | Ad groups: status, type, default CPC bid, campaign. Filter by `campaign_id`. |
| `ads_list_ads` | Ads: type, status, policy approval, final URLs, RSA headlines/descriptions. |
| `ads_list_keywords` | Keywords: match type, status, CPC bid, quality score; `negative=true` for negatives. |
| `ads_list_negative_keywords` | Campaign-level negative keywords (ad-group negatives: `ads_list_keywords` with `negative=true`). |
| `ads_list_conversion_actions` | Conversion actions: type, category, status, counting, primary / included in "conversions". |
| `ads_list_recommendations` | Google's own recommendations (read-only; nothing is applied). |
| `ads_gaql_query` | One validated, read-only GAQL query; rows as Google returns them (money in micros). |
| `ads_list_gaql_fields` | GAQL field metadata by prefix (type; selectable / filterable / sortable). |

### analyze

All reports take `date_range` (a GAQL literal such as `LAST_30_DAYS`, the default, resolved in
the account's time zone) or `start_date` + `end_date`. They return **observed** values,
**calculated** metrics with their `formulas`, and money in the account currency.

| Tool | What it does |
|---|---|
| `ads_performance_report` | Impressions, clicks, cost, conversions, value per account / campaign / ad group, with CTR, average CPC, CPM, conversion rate, cost per conversion, ROAS and totals. `sort_by`, `campaign_id`. |
| `ads_compare_periods` | A period against the previous one of the same length (or `compare_start_date`/`compare_end_date`): totals, absolute and relative changes, campaigns with the largest cost change. |
| `ads_search_terms_report` | Search terms with metrics and whether each is already added or excluded. `min_clicks`. |
| `ads_search_query_analysis` | Cost of terms without conversions, costliest 1- and 2-word n-grams, and **heuristic** negative keyword candidates (already-excluded terms are skipped). `min_cost`. |
| `ads_ad_performance` | Metrics per ad with type, status and policy approval status. |
| `ads_conversion_report` | Conversions, all conversions and values per conversion action. |
| `ads_device_network_report` | Metrics split by device and ad network, for the account or per campaign. |
| `ads_campaign_diagnostics` | Problems per enabled campaign and account, each with evidence, `observed`/`heuristic` basis and a suggestion: budget- or rank-limited, spend without conversions, no impressions, primary status reasons, disapproved ads, low quality scores, auto-tagging, silent conversion actions. See [diagnostics rules](diagnostics.md). |
| `ads_account_report` | One-call overview: period vs previous period, top campaigns by cost, conversion tracking health, diagnostics summary and Google's recommendations by type. |

### write (opt-in groups)

Every write tool first returns a **preview** (what changes, before/after, warnings) and a
single-use `confirmation_token`; Google checks the change with `validateOnly` before the
preview is shown. Calling again with the same parameters and the token applies it after a
**person approves** (client form or native dialog). See [security](security.md).

| Group | Tool | What it does | Extra safety |
|---|---|---|---|
| create | `ads_create_budget` | Daily budget (shared or not). | — |
| create | `ads_create_campaign` | Search campaign on an existing budget, with MANUAL_CPC, MAXIMIZE_CLICKS or MAXIMIZE_CONVERSIONS. | Always created **PAUSED**; warns when the budget is already used. |
| create | `ads_create_ad_group` | Search ad group, optional default bid. | PAUSED by default. |
| create | `ads_add_keywords` | Up to 200 keywords with match type and optional bid. | Existing keywords skipped; one failing keyword doesn't block the others (partial failure reported). |
| create | `ads_add_negative_keywords` | Campaign or ad-group negatives. | Warns when a negative would block your own keywords; existing ones skipped. |
| update | `ads_update_campaign` | Name, search partners, display network. | Before/after. |
| update | `ads_update_ad_group` | Name, default CPC bid. | Before/after with currency. |
| update | `ads_update_keyword` | Keyword CPC bid. | Before/after with currency. |
| budget | `ads_update_budget` | Daily amount. | Old → new with currency, % change, estimated monthly change, every campaign using the budget; `acknowledge_risk`; increases > 50 % also need `confirm_large_increase`. |
| activate | `ads_set_campaign_status`, `ads_set_ad_group_status`, `ads_set_ad_status`, `ads_set_keyword_status` | ENABLED ⇄ PAUSED. | `acknowledge_risk`; enabling a campaign shows its daily budget. |
| delete | `ads_remove_campaign`, `ads_remove_ad_group` | Set to REMOVED. | Irreversible: needs `confirm_name` (exact current name) and `acknowledge_risk`. |
| delete | `ads_remove_keyword`, `ads_remove_negative_keyword` | Remove a keyword / ad-group negative, or a campaign negative. | Needs `confirm_text` and `acknowledge_risk`. |

Not covered in 0.1: creating ads (RSA), Performance Max / Display / Video campaigns, bidding
strategy changes, conversion uploads, billing and user management.

## Customer IDs

Tools take `customer_id` as 10 digits; `123-456-7890` and `customers/1234567890` are accepted
too. Without it, `TAGLINC_GOOGLE_ADS_DEFAULT_CUSTOMER_ID` is used. To reach an account through
a Manager account, set `TAGLINC_GOOGLE_ADS_LOGIN_CUSTOMER_ID` (or pass `login_customer_id`).

## Errors

Failures return a structured error: `kind` (`not_authenticated`, `auth`, `permission`,
`api_disabled`, `not_found`, `invalid_argument`, `conflict`, `quota_exhausted`,
`rate_limited`, `unavailable`, `timeout`, `internal`), a message without secrets, `retryable`,
and a `hint`. A `permission` error on a real account often means the Google Cloud project only
has *Test* access, which reaches test accounts only.
