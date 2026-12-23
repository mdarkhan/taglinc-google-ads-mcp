# Contributing to TagLinc Google Ads MCP

Thanks for helping. This is an independent open-source project by
[TagLinc](https://taglinc.com), released under the MIT license.

## Development setup

Requires [uv](https://docs.astral.sh/uv/). uv installs a suitable Python (3.11+) for you.

```bash
uv sync
uv run pytest
uv run ruff check .
uv run ruff format --check .
uv run mypy
```

## Ground rules

- **AI coding agents:** read [`AGENTS.md`](AGENTS.md) first; it lists the commands,
  layout and invariants this project relies on.
- **STDOUT is the MCP protocol.** Never `print()` in server code. Log through
  `taglinc_google_ads_mcp._logging.get_logger()`, which writes to stderr.
- **No secrets anywhere:** not in code, tests, fixtures, logs, tool outputs or issues.
  Test data must be fake or anonymised.
- **Read-only by default.** New write tools must belong to a `create`/`update`/`delete`
  capability group, return a preview first, and require explicit confirmation.
- **Honest data.** Keep observed API values, calculated metrics and recommendations
  separate. Never invent missing values.
- Full type hints (`mypy --strict`) and tests for every change. Coverage gate: 85%.
- Platform-neutral: no client- or vendor-specific behaviour in the core server.

## Pull requests

1. Open an issue first for larger changes.
2. Keep PRs focused, and add a `CHANGELOG.md` entry under *Unreleased*.
3. CI must pass on all operating systems and Python versions.

## Reporting security issues

Please don't open public issues for vulnerabilities. See [SECURITY.md](SECURITY.md).
