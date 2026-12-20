# Optional: Streamable HTTP (self-hosted)

Most people don't need this. **MCP clients on your computer (Claude Desktop, Claude Code,
Codex, Cursor, VS Code, Gemini CLI, …) should use the default STDIO mode**, where the
client starts the server itself and nothing listens on the network.

Use HTTP only when a client can't start local processes, for example:

- **ChatGPT** connects only to remote HTTPS MCP servers;
- an agent running on another machine;
- a shared team server.

TagLinc runs no public endpoint. You host it yourself, and you pay for your own hosting
if you use any.

## Safety defaults

| Rule | Why |
|---|---|
| Binds to `127.0.0.1` unless you pass `--allow-remote` | Nothing is exposed by accident |
| Authentication is on by default (`--auth bearer`) | A reachable URL would otherwise act with your Google Ads access |
| `--auth none` is refused on non-loopback addresses and whenever Google credentials are configured (allowed only for local demo/testing) | Same reason |
| Host and Origin headers are checked | Blocks DNS-rebinding attacks from web pages |
| No TLS built in | Put a reverse proxy or tunnel in front (see below) |

## 1. Bearer token (personal use)

```bash
taglinc-google-ads-mcp http-token create          # prints a token once and stores it in your keyring
taglinc-google-ads-mcp serve --transport http     # http://127.0.0.1:8765/mcp
```

Clients must send `Authorization: Bearer <your-token>`. For containers you can supply the
token through `TAGLINC_GOOGLE_ADS_HTTP_TOKEN` (at least 32 characters) instead of the keyring.
Rotate it with `http-token create`, and remove it with `http-token delete`.

Example client configurations (check each client's documentation for its current HTTP
syntax, because these formats change):

```bash
claude mcp add --transport http taglinc-google-ads http://127.0.0.1:8765/mcp --header "Authorization: Bearer <your-token>"
```

```json
// VS Code .vscode/mcp.json
{
  "servers": {
    "taglinc-google-ads": {
      "type": "http",
      "url": "http://127.0.0.1:8765/mcp",
      "headers": { "Authorization": "Bearer ${input:taglincToken}" }
    }
  },
  "inputs": [{ "id": "taglincToken", "type": "promptString", "password": true,
               "description": "TagLinc Google Ads HTTP token" }]
}
```

## 2. OAuth with your own identity provider (needed for ChatGPT)

ChatGPT's developer mode accepts OAuth (or no auth), not static bearer tokens. In OAuth mode
this server is an OAuth 2.1 **resource server**:

- It publishes `/.well-known/oauth-protected-resource/<path>`.
- It checks every request's JWT access token, verifying the signature (against your IdP's
  public keys), `iss`, `aud`, `exp` and the optional required scopes.
- It accepts only asymmetric algorithms (RS*, PS*, ES*).

You need an identity provider you control, such as Auth0, Okta, Keycloak, Authentik or
Microsoft Entra ID. Many have free tiers, but limits and terms are theirs.

```bash
taglinc-google-ads-mcp serve --transport http \
  --auth oauth \
  --public-url https://mcp.example.com/mcp \
  --oauth-issuer https://your-tenant.example-idp.com \
  --oauth-required-scope mcp:tools
```

- `--public-url` is the exact HTTPS URL clients use. It's also the expected token audience
  unless you pass `--oauth-audience`.
- Signing keys are discovered from the issuer's `/.well-known/openid-configuration` (or
  `oauth-authorization-server`). Override with `--oauth-jwks-url`.
- In your IdP, register the client (e.g. ChatGPT) with this API/audience, and allow the
  redirect URL that the client shows you.

Then in ChatGPT: Settings → Apps → Advanced settings → **Developer mode** → create an app with
`https://mcp.example.com/mcp`, authentication OAuth. Plan availability and limits are set by
OpenAI. This flow is **not yet verified** (see the [compatibility matrix](compatibility-matrix.md)).

## TLS in front

Bind locally and let a proxy or tunnel terminate HTTPS:

```bash
taglinc-google-ads-mcp serve --transport http --auth oauth \
  --public-url https://mcp.example.com/mcp --oauth-issuer https://idp.example.com \
  --allowed-host mcp.example.com
```

- **Caddy** (`Caddyfile`): `mcp.example.com { reverse_proxy 127.0.0.1:8765 }`
- **Cloudflare Tunnel / other tunnels:** point the tunnel at `http://127.0.0.1:8765`.

Add `--allowed-host` for every public hostname the proxy forwards. Requests with other
`Host` headers are rejected.

Bind to another interface only when the proxy runs on a different machine:
`--host 0.0.0.0 --allow-remote`.

## Things to know

- **One Google identity per server.** A server instance uses the Google credentials of the
  profile it was started with. Everyone who can authenticate to the HTTP endpoint acts with
  that access. Don't share it with people who shouldn't have that Google Ads access.
- **Write confirmations are per process.** Confirmation tokens live in memory. With several
  replicas behind a load balancer, a token only works on the instance that issued it. Run a
  single instance, or use sticky sessions.
- **`--stateless`** turns off per-client HTTP sessions, which can help with some proxies. Tools
  work the same either way.
- **Logs** go to stderr, and tokens are never logged.
