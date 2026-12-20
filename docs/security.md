# Security model

TagLinc Google Ads MCP runs on your machine, uses your own Google credentials, and sends data only
to Google's official APIs. TagLinc operates no server and receives nothing.

## What an AI agent can do

An agent sees only the tools of the **capability groups you enable**:

| Group | Default | Tools |
|---|---|---|
| `read` | on | Accounts, campaigns, budgets, ad groups, ads, keywords, conversion actions, read-only GAQL |
| `analyze` | on | Performance reports, search terms, comparisons, diagnostics |
| `create` | off | Create budgets, campaigns (always PAUSED), ad groups, keywords, negative keywords |
| `update` | off | Change names, dates, network settings and bids (not budgets or status) |
| `budget` | off | Change a campaign budget (shows old → new amount with currency) |
| `activate` | off | Enable or pause campaigns, ad groups, ads and keywords (spend starts or stops) |
| `delete` | off | Set items to REMOVED, which Google Ads can't undo |

The tool names per group are listed in [tools.md](tools.md).

Tools from disabled groups are never registered, so an agent can't call them, even by
mistake or through prompt injection. Enable writes deliberately, for example:

```
TAGLINC_GOOGLE_ADS_CAPABILITIES=read,analyze,create
```

Google Ads has one OAuth scope (`adwords`) for reads and writes, so the scope can't limit an
agent: the capability groups do. Budget, status and removal changes each sit in their own
group, so you can allow, for example, keyword changes without allowing budget changes.

## How a write is protected

1. **Preview first.** Every write tool, called without a token, only returns a preview:
   - the exact change, with before/after values
   - warnings, and whether the change can be undone
   - a **confirmation token**

   Nothing changes at this point.
2. **Bound, single-use token.** The token is an HMAC over the action and its exact parameters.
   It expires after 10 minutes, works once, and stops working if any parameter changes. The
   signing key exists only in the server's memory, so tokens don't survive a restart.
   The token is also bound to the current state (for example the budget amount or the
   status). Before applying, the server re-reads that state, so a change someone made in the
   Google Ads UI after the preview makes the token invalid.
3. **Google checks first, then explicit risk acknowledgement.** Every preview is built after
   Google has validated the exact operations with `validateOnly`, so a preview never shows a
   change Google would reject. Budget changes, enabling or pausing, and removals also need
   `acknowledge_risk=true`. Budget previews show the old and new daily amount in the account's
   currency, the change in % and the estimated monthly effect; increases above 50 % also need
   `confirm_large_increase=true`. Removals need the item's exact current name or text and say
   that REMOVED can't be undone. New campaigns and ad groups are created PAUSED.
4. **A person approves every change, outside the chat.** The confirmation token is returned
   to the AI agent, so on its own it only proves that the *agent* confirmed. In testing with
   Claude Desktop, the agent applied a change right after the preview without asking. So
   before any change is applied:
   - If your MCP client supports elicitation, the client asks *you* with its own form. It
     works on both the 2026-07-28 protocol and older ones.
   - Otherwise the server shows a native **Approve / Cancel** dialog on your computer
     (macOS `osascript`, Windows PowerShell, Linux `zenity` or `kdialog`). Cancel is the
     default button. No answer within 50 seconds counts as Cancel. The text the agent chose is
     passed to the dialog as data, never as script.
   - If neither is possible (a headless machine, or the HTTP transport, where the server may
     run elsewhere), the change is refused. To rely on the agent's confirmation alone, you can
     set `TAGLINC_GOOGLE_ADS_WRITE_APPROVAL=agent`; results then say `human_confirmation:
     "agent_only"`.

   Limits: an agent that can control your screen (computer use) could click the dialog. The
   Windows and Linux dialogs are covered by automated tests but have not been tried on those
   systems yet.
5. **Audit log.** A `pending` entry is written to `<config dir>/audit.log` (owner-only) before
   the change is sent, and the outcome (`applied`, `failed`, `declined`) after it. If the log
   can't be written, the change isn't made.
6. **No automatic retries for writes.** A timed-out write may still have been applied. The
   error says so and asks you to check the current state before trying again.

Tool annotations (`readOnlyHint`, `destructiveHint`, `idempotentHint`) are set accurately, so
clients that honour them can ask for approval too.

## What these protections don't cover

- A person who approves a preview without reading it.
- Someone who can run commands as your OS user. They can read your keyring session and
  config dir, just as they could use your browser's Google session.
- Changes made outside this server (the Google Ads web UI, other tools).
- Spend that follows an approved change: an enabled campaign starts spending.

## Prompt injection

Values returned by Google Ads (campaign, ad group and keyword names, ad text, search terms)
are written by whoever can edit the account, or typed by searchers, so they are
attacker-controllable data.
Tool outputs say so. Treat them as data. The
safeguards above make sure that injected text can't trigger a write without your
confirmation. Keep write groups disabled unless you need them.

## Remote (HTTP) mode

The optional HTTP transport is off unless you start it. It binds to localhost by default,
requires authentication, refuses to run without it while Google credentials are loaded, and
checks Host/Origin headers. Details and TLS setup are in
[http-self-hosting.md](http-self-hosting.md).

## Credentials and logs

- Credentials live in the OS keyring (or an opt-in `0600` file). See
  [oauth-setup.md](oauth-setup.md).
- Logs go to stderr and pass through a redaction filter. Tool outputs and error messages are
  tested against canary tokens to make sure secrets never appear.
- `auth revoke` revokes access at Google and deletes local credentials.

## Reporting vulnerabilities

See [SECURITY.md](../SECURITY.md).
