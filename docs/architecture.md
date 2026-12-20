# Architecture

TagLinc Google Ads MCP is a local process. An MCP client starts it (`taglinc-google-ads-mcp`,
usually via `uvx`) and talks to it over STDIO. The optional Streamable HTTP transport is for
self-hosted remote use.

```
transport/   STDIO (default) · Streamable HTTP: bearer token / OAuth 2.1 resource server
tools/       read.py · analyze.py · write.py: validate → call services/API → structured output
safety/      preview/confirm tokens · human approval (elicitation or native dialog) · audit log
services/    reports, GAQL builder and validator, diagnostics, metric math (from ADS-3)
api/         AdsClient: REST over httpx · rate limiter · read cache · retries · error mapping
auth/        OAuth loopback + PKCE · ADC · service accounts · OS keyring · the adwords scope
demo/        in-memory fake of the Google Ads REST API, served through httpx.MockTransport
server.py    builds the MCP server; registers only the enabled capability groups
config.py    non-secret settings from environment variables
```

## Design decisions

- **REST, not the `google-ads` client library.** The official library pulls in gRPC, protobuf,
  proto-plus, google-api-core and PyYAML, and its major versions follow the API's. Calling the
  documented REST interface with `httpx` keeps the dependency set the same as TagLinc's other
  servers (which already work as `uv`-type MCPB bundles), keeps startup fast, and lets demo mode
  and tests run the real client against an in-memory fake. Cost: a small JSON layer for GAQL,
  field masks, micros and error details, which this project tests itself.
- **One pinned API version.** `api/client.py` calls `v26` (released 2026-10-14, sunset around
  November 2027). Google ships non-breaking minor versions on the same path twice a month and
  four major versions a year; a monthly sunset check is planned (milestone ADS-12).
- **No developer token.** Google retired developer tokens on 2026-09-09; access now follows the
  Google Cloud project's access level. A token found in the environment is ignored and
  reported by `doctor`.
- **Manager accounts.** `login-customer-id` comes from `TAGLINC_GOOGLE_ADS_LOGIN_CUSTOMER_ID` or
  a tool argument. Customer IDs are validated as 10 digits before they reach a URL or header.
- **One scope, many groups.** Google Ads has a single `adwords` scope for reads and writes, so
  the capability groups (read, analyze, create, update, budget, activate, delete) are what
  limits an agent. Tools from disabled groups aren't registered.
- **Previews validated by Google.** Write previews will run the mutation with `validateOnly`
  before asking for approval (ADS-6). Confirmation tokens are bound to the current state (e.g.
  budget amount, status), and the state is re-read before applying.
- **Independent repository.** Shared code from TagLinc's other MCP servers (auth, safety,
  transport, install helpers) is copied, not imported, so each server installs and releases on
  its own.
- **No secrets in config.** Credentials live in the OS keyring, never in environment variables,
  client config files, logs or tool output.

## REST details (checked 2026-12-11)

| Topic | How this server does it | Status |
|---|---|---|
| Reads | `POST customers/{id}/googleAds:search` (10,000-row pages, `pageToken`) and `googleAds:searchStream` (JSON array of batches) | Verified against the real API |
| Field metadata | `POST googleAdsFields:search` with a GAQL query without `FROM` | Verified against the real API |
| JSON | lowerCamelCase fields in responses; int64 values (IDs, `costMicros`) as strings; enums as names; GAQL text itself stays snake_case | Verified against the real API |
| Free-form GAQL | `services/gaql.py` validates one `SELECT` statement, rejects `OR`, `;`, comments and unknown symbols, caps `LIMIT`, and sends the normalized text | Normalized queries accepted by the real API |
| Mutate | `POST customers/{id}/{service}:mutate` with `operations`, plus `validateOnly: true` for previews and `partialFailure: true` where useful | Verified in a Google Ads test account (create, update, status, budget and remove operations) |
| Partial failures | `partialFailureError` in the response, a status whose `details` hold a GoogleAdsFailure; `location.fieldPathElements[0]` = `operations[index]` | Verified in a test account, also together with `validateOnly` (the preview then lists the operations that would fail) |
| Update masks | `updateMask` as one comma-separated string of lowerCamelCase paths | Verified in a test account (campaign rename) |
| Operations | One per search/searchStream request (further pages free), one per other request, one per mutate operation (also with `validateOnly`); counted per process over 24 hours, with an optional cap | Counting rules from Google's quota page |

