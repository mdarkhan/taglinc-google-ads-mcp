# Installation

Every client starts the server the same way: the command `uvx` with the argument
`taglinc-google-ads-mcp==<version>`. Clients only differ in where they keep that setting.

- **Easiest:** `taglinc-google-ads-mcp install-config --client <name>` (with `--dry-run` to preview).
  It backs up the file and asks before replacing an existing entry.
- **Manual:** copy the snippet for your client below.
- **Optional settings** go into `env` (never secrets):

| Variable | Meaning | Default |
|---|---|---|
| `TAGLINC_GOOGLE_ADS_DEFAULT_CUSTOMER_ID` | Google Ads account to use when none is given (10 digits, `123-456-7890` accepted) | — |
| `TAGLINC_GOOGLE_ADS_LOGIN_CUSTOMER_ID` | Manager (MCC) account to act through, sent as `login-customer-id` | — |
| `TAGLINC_GOOGLE_ADS_REQUESTS_PER_MINUTE` | Client-side request limit; Google's own limits follow your Cloud project's access level | `60` |
| `TAGLINC_GOOGLE_ADS_DAILY_OPERATION_LIMIT` | Optional safety cap on Google Ads operations this server sends in 24 hours (`0` = none). Explorer access allows 2,880 a day on production accounts | `0` |
| `TAGLINC_GOOGLE_ADS_CAPABILITIES` | Tool groups: `read,analyze[,create,update,delete]` | `read,analyze` |
| `TAGLINC_GOOGLE_ADS_PROFILE` | Which logged-in Google profile to use | `default` |
| `TAGLINC_GOOGLE_ADS_DEMO` | `1` = synthetic demo data | `0` |
| `TAGLINC_GOOGLE_ADS_WRITE_APPROVAL` | How a person approves changes: `dialog` (client form or a native dialog on your computer) or `agent` (the AI's confirmation alone; only for setups without a screen) | `dialog` |

**If the client can't find `uvx`:** apps started from the macOS Dock or Windows Start menu
often don't see your shell `PATH`. Use the full path from `which uvx` (macOS/Linux) or
`where uvx` (Windows) as the `command`.

**First start is slow.** `uvx` downloads the package the first time, which can make some
clients time out once. Pre-install with `uv tool install taglinc-google-ads-mcp==0.1.0` and use
`command: "taglinc-google-ads-mcp"`, `args: []` for instant starts.

After adding the server, [connect Google](oauth-setup.md) (or set `TAGLINC_GOOGLE_ADS_DEMO=1` to try
it first) and restart the client.

---

## Claude Desktop

```bash
taglinc-google-ads-mcp install-config --client claude-desktop
```

Or edit `claude_desktop_config.json`. On macOS it's in `~/Library/Application Support/Claude/`,
on Windows in `%APPDATA%\Claude\`. There's no official Linux build.

```json
{
  "mcpServers": {
    "taglinc-google-ads": { "command": "uvx", "args": ["taglinc-google-ads-mcp==0.1.0"] }
  }
}
```

An optional one-click `.mcpb` bundle is attached to GitHub releases (experimental, see
[below](#mcpb-bundle-claude-desktop)).

## Claude Code

```bash
claude mcp add --scope user taglinc-google-ads -- uvx taglinc-google-ads-mcp==0.1.0
```

For a team, `--scope project` writes a shared `.mcp.json`. So does
`taglinc-google-ads-mcp install-config --client claude-code --scope project`.

## OpenAI Codex CLI

```bash
codex mcp add taglinc-google-ads -- uvx taglinc-google-ads-mcp==0.1.0
```

Or add to `~/.codex/config.toml` (note the snake_case key):

```toml
[mcp_servers.taglinc-google-ads]
command = "uvx"
args = ["taglinc-google-ads-mcp==0.1.0"]
```

`install-config --client codex` only ever appends this table and never rewrites your file.

## Gemini CLI

```bash
gemini mcp add taglinc-google-ads uvx taglinc-google-ads-mcp==0.1.0
```

Or `~/.gemini/settings.json` (project: `.gemini/settings.json`):

```json
{ "mcpServers": { "taglinc-google-ads": { "command": "uvx", "args": ["taglinc-google-ads-mcp==0.1.0"] } } }
```

Gemini CLI no longer accepts **Sign in with Google** for personal accounts (Code Assist for
individuals); Google directs those users to Antigravity. A Gemini API key or Vertex AI still
works. The MCP connection itself needs no sign-in: check it with `gemini mcp list`. Gemini CLI
starts MCP servers only in folders you have trusted.

## Antigravity

Antigravity reads `~/.gemini/config/mcp_config.json` (workspace: `.agents/mcp_config.json`),
or run `install-config --client antigravity [--scope project]`. In the app you can also open
**Manage MCP Servers → View raw config**.

```json
{ "mcpServers": { "taglinc-google-ads": { "command": "uvx", "args": ["taglinc-google-ads-mcp==0.1.0"] } } }
```

New MCP tools start in Ask mode, so Antigravity asks before each call until you allow them.
Source: [Antigravity MCP docs](https://antigravity.google/docs/mcp).

## Cursor

`~/.cursor/mcp.json` (project: `.cursor/mcp.json`), or
`install-config --client cursor [--scope project]`:

```json
{ "mcpServers": { "taglinc-google-ads": { "command": "uvx", "args": ["taglinc-google-ads-mcp==0.1.0"] } } }
```

## VS Code

`.vscode/mcp.json` in your workspace. VS Code uses the key **`servers`**:

```json
{
  "servers": {
    "taglinc-google-ads": { "type": "stdio", "command": "uvx", "args": ["taglinc-google-ads-mcp==0.1.0"] }
  }
}
```

## Windsurf

`~/.codeium/windsurf/mcp_config.json` (Windows: `%USERPROFILE%\.codeium\windsurf\`):

```json
{ "mcpServers": { "taglinc-google-ads": { "command": "uvx", "args": ["taglinc-google-ads-mcp==0.1.0"] } } }
```

## Cline

Open Cline → **MCP Servers** → **Configure MCP Servers** and add:

```json
{
  "mcpServers": {
    "taglinc-google-ads": { "command": "uvx", "args": ["taglinc-google-ads-mcp==0.1.0"], "disabled": false }
  }
}
```

## Roo Code

Project file `.roo/mcp.json`, or `install-config --client roo`:

```json
{ "mcpServers": { "taglinc-google-ads": { "command": "uvx", "args": ["taglinc-google-ads-mcp==0.1.0"] } } }
```

## Continue

`install-config --client continue` writes `~/.continue/mcpServers/taglinc-google-ads.yaml`:

```yaml
name: TagLinc Google Ads
version: 0.1.0
schema: v1
mcpServers:
  - name: taglinc-google-ads
    type: stdio
    command: uvx
    args: ["taglinc-google-ads-mcp==0.1.0"]
```

## Generic MCP client

- **STDIO:** command `uvx`, arguments `taglinc-google-ads-mcp==0.1.0`, optional environment as above.
- **HTTP (remote clients, e.g. ChatGPT):** see [http-self-hosting.md](http-self-hosting.md).

---

## Other ways to install

```bash
# Persistent install (fast starts)
uv tool install taglinc-google-ads-mcp==0.1.0
```

```bash
# pipx
pipx install taglinc-google-ads-mcp==0.1.0
```

```bash
# A specific GitHub release (no PyPI)
uvx --from "git+https://github.com/mdarkhan/taglinc-google-ads-mcp@v0.1.0" taglinc-google-ads-mcp
```

Each GitHub release includes the wheel, a `SHA256SUMS` file and build provenance attestations.
To verify a download:

```bash
gh attestation verify taglinc_google_ads_mcp-0.1.0-py3-none-any.whl --repo mdarkhan/taglinc-google-ads-mcp
```

### Install scripts

`scripts/install.sh` (macOS/Linux) and `scripts/install.ps1` (Windows) do the same steps
interactively:
1. Check for `uv`. If it's missing, offer to install it with Astral's official installer, and
   only after you say yes.
2. Install the package.
3. Optionally run `install-config` for your client.

They print every step before running it. Read them before you run them.

### Development build

Until 0.1.0 is on PyPI, install from a local checkout:

```bash
uv tool install /path/to/taglinc-google-ads-mcp
taglinc-google-ads-mcp install-config --client <name>   # uses the installed command's full path
```

### MCPB bundle (Claude Desktop)

Releases may include `taglinc-google-ads-mcp-<version>.mcpb`, using the MCPB `uv` server type
(manifest 0.4). Claude Desktop installs Python and the dependencies itself. This channel is
**experimental and not yet verified**. If it fails, use the config above.

## Updating and removing

- **Update:** change the pinned version in your client config, or run
  `uv tool upgrade taglinc-google-ads-mcp`.
- **Remove:**
  1. Run `taglinc-google-ads-mcp auth revoke`.
  2. Delete the entry from the client config.
  3. Run `uv tool uninstall taglinc-google-ads-mcp`, if you installed it as a tool.
