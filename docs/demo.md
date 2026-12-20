# Demo mode

Demo mode serves synthetic Google Ads accounts from an in-memory fake of the Google Ads REST
API. No Google account, network or credentials are needed, and nothing you do in demo mode
reaches Google.

```bash
taglinc-google-ads-mcp --demo doctor          # check it starts
taglinc-google-ads-mcp --demo                 # serve over STDIO
```

Or set `TAGLINC_GOOGLE_ADS_DEMO=1` in your MCP client's `env` block. The server's instructions
tell the agent the data is synthetic, and write previews start with `DEMO MODE`.

## What's in the demo

- A Manager account `1000000001` with two client accounts: **Demo Shoe Store** `1000000002`
  (USD, America/New_York; the default in demo mode) and **Demo Café Berlin** `1000000003`
  (EUR, Europe/Berlin). All IDs and names are synthetic.
- 90 days of metrics per day, device and network, generated deterministically, for campaigns,
  ad groups, ads and search terms; budgets, keywords, conversion actions and recommendations.
- The fake answers GAQL with a small engine (WHERE with AND, IN, LIKE, DURING, BETWEEN …,
  grouping and sums like Google), so every read and report tool works offline.
- Deliberate problems for the reports and diagnostics to find:
  - a Search campaign limited by budget (`BUDGET_CONSTRAINED`)
  - a Display campaign spending with no conversions
  - a disapproved ad
  - search terms that cost money without converting ("… repair near me", "jobs at …")
  - a shared budget used by two campaigns
  - an enabled conversion action that never records conversions
  - a keyword with quality score 3
  - an ended campaign that is still enabled
  - a café account with auto-tagging off

## Writes in demo mode

Enable write groups the usual way, e.g.
`TAGLINC_GOOGLE_ADS_CAPABILITIES=read,analyze,create,update,budget,activate,delete`. The full
flow works as with a real account: the fake checks each change like `validateOnly` (duplicate
names, missing fields, unknown items, budget units), the preview starts with `DEMO MODE`, a
person approves (client form or native dialog), and the change is applied to the in-memory
accounts, so later reads and reports show it. `partialFailure` is reported per operation.
The fake checks far less than Google does; a change accepted in the demo can still be refused
by the real API.

The demo writes nothing to the real audit log, and its state resets when the server restarts.

Everything also works over the optional HTTP transport (`--demo serve --transport http`); see
[HTTP self-hosting](http-self-hosting.md).
