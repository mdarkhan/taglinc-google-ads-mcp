# Diagnostics rules

`ads_campaign_diagnostics` (and the summary in `ads_account_report`) reads settings and
metrics through the Google Ads API and applies the rules below. It doesn't load ads, landing
pages or tags in a browser, and it never changes anything.

Every finding has:

- `severity`: `high`, `medium`, `low` or `info`
- `basis`: `observed` (Google states it, e.g. a disapproved ad or the `BUDGET_CONSTRAINED`
  reason) or `heuristic` (TagLinc's rule applied to Google's numbers)
- `evidence`: the values the finding is based on
- `recommendation`: a suggestion for a person to consider

## Campaign rules (enabled campaigns)

| Code | Severity | Basis | When |
|---|---|---|---|
| `BUDGET_LIMITED` | high if ≥ 20 % of search impressions are lost to budget, else medium | observed | Google gives the reason `BUDGET_CONSTRAINED`, or ≥ 10 % of search impression share is lost to budget. If the campaign spends without conversions, the advice is to fix that before raising the budget. |
| `RANK_LIMITED` | medium | observed | ≥ 40 % of search impression share is lost to Ad Rank. |
| `SPEND_WITHOUT_CONVERSIONS` | high | heuristic | The campaign had impressions and cost but no conversions, and the cost is at least the threshold: `min_cost`, or by default the account's average cost per conversion for the period. |
| `NO_IMPRESSIONS` | medium | observed | Enabled, not ended or paused, but no impressions in the period. |
| `STATUS_<primary status>` | NOT_ELIGIBLE / MISCONFIGURED high, LIMITED medium, ENDED low, LEARNING / PENDING info | observed | Google's primary status, with its reasons. LIMITED is only reported when a reason isn't already covered by another finding. ENDED campaigns that are still enabled are reported so they can be tidied up. |
| `ADS_DISAPPROVED` / `ADS_LIMITED_BY_POLICY` | high / medium | observed | Enabled ads in enabled ad groups with approval status DISAPPROVED, or AREA_OF_INTEREST_ONLY / APPROVED_LIMITED. |
| `LOW_QUALITY_SCORE` | low | observed | Enabled, positive keywords with quality score 3 or lower. |

Campaigns without traffic are found with a separate query without metrics, because a query
with metrics returns no row for them.

## Account rules

| Code | Severity | Basis | When |
|---|---|---|---|
| `AUTO_TAGGING_OFF` | medium | observed | Auto-tagging is off, so GA4 and offline conversions can't be matched to clicks. |
| `NO_PRIMARY_CONVERSION_ACTION` | high | observed | No enabled conversion action counts in the "conversions" column. |
| `CONVERSION_ACTION_SILENT` | medium | heuristic | A conversion action that counts in "conversions" recorded no conversions (all conversions) in the period although the account had clicks. |

## Impression share

Impression share is not additive. It is read per campaign for the whole period and never
summed. Google leaves it out when it isn't available (for example for Display campaigns or
campaigns without enough traffic): the evidence then says `not available`, never 0. Google
reports values below 10 % as `0.0999`, shown as `below 10%`.

## Cost

A full run uses about 7 requests (operations); `ads_account_report` about 11.
