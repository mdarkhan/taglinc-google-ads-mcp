<p align="center">
  <a href="https://taglinc.com"><img src="https://raw.githubusercontent.com/mdarkhan/taglinc-google-ads-mcp/main/assets/taglinc-logo.png" alt="TagLinc" width="360"></a>
</p>

# TagLinc Google Ads MCP

<!-- mcp-name: io.github.mdarkhan/taglinc-google-ads-mcp -->

Open-source [Model Context Protocol](https://modelcontextprotocol.io) server for the
**Google Ads API**, by [TagLinc](https://taglinc.com).

It lets any MCP-compatible AI assistant report on your Google Ads accounts, find wasted spend
and diagnose campaigns, and (only with your explicit approval) make changes such as adding
keywords, changing a budget or pausing a campaign. You use your own Google login, and
everything runs on your machine.

> **Independent project.** Not affiliated with or endorsed by Google, Meta, Anthropic, OpenAI or
> any other vendor. "Google Ads" is a trademark of Google LLC.

> **Status: in development (milestone ADS-11 of 12).** Read, report and diagnostic tools work
> (checked read-only against a real account). Write tools were run against a Google Ads
> **test account**, not yet a production account (see
> [compatibility matrix](docs/compatibility-matrix.md)). The wheel, sdist and MCPB bundle build
> and install cleanly, but nothing is published on PyPI yet.
> Install commands with a version number below work once 0.1.0 is released. Until then, see
> [Installing a development build](docs/installation.md#development-build).

## What it does

| Group | Default | Tools | Status |
|---|---|---|---|
| **read** | on | Accounts and Manager hierarchy, campaigns, budgets, ad groups, ads, keywords, conversion actions, read-only GAQL, field lookup, Google's recommendations | available |
| **analyze** | on | Performance (impressions, clicks, CTR, CPC, CPM, cost, conversions, value, CPA, ROAS), period comparisons, search terms and n-gram waste, ads, conversions by action, device/network | available |
| **analyze** | on | Campaign diagnostics with evidence ([rules](docs/diagnostics.md)), account report | available |
| create | **off** | Budgets, Search campaigns (always created **paused**), ad groups, keywords, negative keywords | demo-tested |
| update | **off** | Names, network settings, bids | demo-tested |
| budget | **off** | Change a budget: old → new amount in your currency, monthly impact | demo-tested |
| activate | **off** | Enable or pause campaigns, ad groups, ads, keywords | demo-tested |
| delete | **off** | Remove items (Google Ads can't undo REMOVED) | demo-tested |

Reports keep **observed values** from Google, **calculated metrics** (CTR, CPA, ROAS, with
their formula) and **recommendations** apart, and say which currency money is in. Missing
values stay missing; nothing is invented.

## Safety

- Read-only by default. Each kind of change is its own opt-in group, so you can, for example,
  allow keyword changes without allowing budget changes.
- Every change shows a preview first. **You approve it yourself**, outside the chat: in your
  client's own form, or a native Approve/Cancel dialog on your computer. The agent alone can't
  confirm a change.
- Google checks every change (`validateOnly`) before you see the preview.
- Budget changes, enabling/pausing and removals also need `acknowledge_risk=true`; budget
  increases above 50 % need one more confirmation; removals need the item's exact name.
- Every applied change is recorded in a local audit log.

## Quick start

1. **Install [uv](https://docs.astral.sh/uv/getting-started/installation/)**. It installs a
   suitable Python for you.
2. **Try it without a Google account** (synthetic demo accounts):

   ```bash
   uvx taglinc-google-ads-mcp==0.1.0 --demo doctor
   ```

3. **Add it to your AI client.** Pick yours:

   | Client | Setup |
   |---|---|
   | Claude Desktop | [guide](docs/installation.md#claude-desktop) · `taglinc-google-ads-mcp install-config --client claude-desktop` |
   | Claude Code | [guide](docs/installation.md#claude-code) · `claude mcp add …` |
   | OpenAI Codex CLI | [guide](docs/installation.md#openai-codex-cli) · `codex mcp add …` |
   | Gemini CLI | [guide](docs/installation.md#gemini-cli) · `gemini mcp add …` |
   | Antigravity | [guide](docs/installation.md#antigravity) · `taglinc-google-ads-mcp install-config --client antigravity` |
   | Cursor | [guide](docs/installation.md#cursor) |
   | VS Code | [guide](docs/installation.md#vs-code) |
   | Windsurf | [guide](docs/installation.md#windsurf) |
   | Cline | [guide](docs/installation.md#cline) |
   | Roo Code | [guide](docs/installation.md#roo-code) |
   | Continue | [guide](docs/installation.md#continue) |
   | ChatGPT (remote only) | [self-hosted HTTP + OAuth](docs/http-self-hosting.md) |
   | Any other MCP client | [generic](docs/installation.md#generic-mcp-client) |

   `taglinc-google-ads-mcp install-config --client <name>` edits a client's config for you. It backs
   up the file, shows the change and asks before replacing anything. Add `--dry-run` to only
   see the change.

4. **Connect Google Ads.** Uses your own free Google Cloud OAuth client with the Google Ads
   API enabled; the [step-by-step guide](docs/oauth-setup.md) takes about 10 minutes. **No
   developer token is needed**: Google retired them on 2026-09-09.

   ```bash
   taglinc-google-ads-mcp auth login --client-secrets ~/Downloads/client_secret_XXXX.json
   taglinc-google-ads-mcp doctor --online
   ```

5. Restart your client and ask a question.

## Compatibility

Built on the official MCP specification (2026-07-28, with older clients supported) and the
official MCP Python SDK. No client-specific behaviour.

**Client status is tracked honestly in the [compatibility matrix](docs/compatibility-matrix.md).**
A client is marked VERIFIED only after a recorded test.

Verified so far (demo mode, 2026-12-20): MCP Inspector, Claude Desktop (including the approval
dialog), Claude Code and Antigravity. Codex CLI, Cursor, VS Code, Windsurf, Cline, Roo Code and
Continue are not verified yet; Gemini CLI couldn't sign in with a personal Google account.

## Requirements and costs

- Python 3.11+ (installed automatically by `uv`), macOS, Windows or Linux.
- A Google account with access to a Google Ads account (directly, or through a Manager
  account).
- **No paid hosting or TagLinc account.** Everything runs locally.
- The Google Ads API is free to call, but **your Google Cloud project's access level** decides
  what you can reach: *Test* (granted when you enable the API) reaches **test accounts only**;
  *Explorer* allows 2,880 operations a day on real accounts; *Basic* 15,000; *Standard* is
  unlimited. Higher levels need an application to Google. See
  [OAuth setup](docs/oauth-setup.md#google-ads-api-access-level-no-developer-token).
- Your AI client may require its own subscription.

## Credentials and scopes

- Credentials stay in your OS keyring. They never go to TagLinc, into client config files,
  logs or tool output.
- Google Ads has a single scope, `adwords`, for reads and writes. What an agent can do is
  limited by the tool groups you enable, not by the scope.
- `taglinc-google-ads-mcp auth revoke` revokes access at Google.

Details: [security model](docs/security.md) · [reporting vulnerabilities](SECURITY.md).

## Documentation

- [Installation (all clients)](docs/installation.md)
- [Connecting Google (OAuth, permissions, API access levels, test accounts)](docs/oauth-setup.md)
- [Tools reference](docs/tools.md)
- [Diagnostics rules](docs/diagnostics.md)
- [Demo mode](docs/demo.md)
- [Security model](docs/security.md)
- [Optional HTTP / remote hosting](docs/http-self-hosting.md)
- [Troubleshooting](docs/troubleshooting.md)
- [Architecture](docs/architecture.md) · [Changelog](CHANGELOG.md) · [Contributing](CONTRIBUTING.md)

## Limitations

- Calls Google Ads API **v26** (supported until about November 2027) and must be upgraded
  before Google retires it. A monthly workflow checks Google's sunset dates and opens an issue
  90 days ahead.
- Campaign creation covers Search campaigns. Performance Max, Display, Video and App campaign
  creation, ad (RSA) creation, bidding-strategy changes, conversion uploads, billing and user
  management are out of scope for 0.1.
- Google Ads attribution differs from GA4 and Meta; results say which conversion column was
  used and don't add other platforms' conversions together.

## License

[MIT](LICENSE) © TagLinc · [taglinc.com](https://taglinc.com) ·
[github.com/mdarkhan](https://github.com/mdarkhan)
