# Security Policy

## Supported versions

Until 1.0.0, only the latest released version receives security fixes.

## Reporting a vulnerability

Please report vulnerabilities **privately** through GitHub's
[private vulnerability reporting](https://github.com/mdarkhan/taglinc-google-ads-mcp/security/advisories/new).
Do not open a public issue, and never include real tokens, client secrets or account data
in a report.

We aim to acknowledge reports within 5 working days and to agree on a disclosure timeline
with you.

## Security model (summary)

- Runs locally. TagLinc operates no server and receives no data or credentials.
- Credentials are stored in your operating system's keyring, never in client config files,
  logs or tool output.
- Logs go to stderr and pass through a redaction filter.
- Tools are read-only by default; write tool groups must be enabled explicitly, and every
  write requires a preview and explicit confirmation.
- The optional HTTP transport binds to localhost by default and requires authentication
  when exposed remotely.

The full model, including what the safeguards don't cover, is in
[docs/security.md](docs/security.md).

## Revoking access

Run `taglinc-google-ads-mcp auth revoke` (add `--profile NAME` for other profiles). It revokes the
OAuth token at Google, then deletes the local credential. `auth logout` deletes it locally only.
You can also remove access at <https://myaccount.google.com/permissions>. See
[docs/oauth-setup.md](docs/oauth-setup.md).
