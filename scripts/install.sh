#!/usr/bin/env bash
# TagLinc Google Ads MCP installer for macOS and Linux.
#
# What it does (each step is printed and confirmed first):
#   1. Checks for `uv`; if missing, offers to install it with Astral's official installer.
#   2. Installs taglinc-google-ads-mcp with `uv tool install`.
#   3. Optionally adds it to one MCP client's config with `taglinc-google-ads-mcp install-config`
#      (which backs up the file and asks before replacing anything).
# It never asks for or stores passwords or tokens. Read it before running it.
set -euo pipefail

VERSION="${TAGLINC_GOOGLE_ADS_VERSION:-0.1.0}"
PACKAGE="taglinc-google-ads-mcp"

say() { printf '\n==> %s\n' "$*"; }
ask() {
  local reply
  read -r -p "$1 [y/N] " reply </dev/tty || return 1
  [[ "$reply" =~ ^[Yy]([Ee][Ss])?$ ]]
}

say "TagLinc Google Ads MCP installer (version ${VERSION})"

if ! command -v uv >/dev/null 2>&1; then
  say "uv was not found. It's needed to install and run the server."
  echo "    It would be installed with: curl -LsSf https://astral.sh/uv/install.sh | sh"
  echo "    (Astral's official installer; see https://docs.astral.sh/uv/)"
  if ask "Install uv now?"; then
    curl -LsSf https://astral.sh/uv/install.sh | sh
    export PATH="${HOME}/.local/bin:${PATH}"
  else
    echo "Install uv yourself, then run this script again." >&2
    exit 1
  fi
fi

say "Will run: uv tool install ${PACKAGE}==${VERSION}"
if ask "Continue?"; then
  uv tool install --force "${PACKAGE}==${VERSION}"
else
  echo "Cancelled." >&2
  exit 1
fi

say "Optional: add it to an MCP client."
echo "    Clients: claude-desktop claude-code codex gemini antigravity cursor vscode windsurf cline roo continue"
read -r -p "Client name (empty to skip): " client </dev/tty || client=""
if [[ -n "${client}" ]]; then
  "${PACKAGE}" install-config --client "${client}" --launcher local --dry-run
  if ask "Apply this change?"; then
    "${PACKAGE}" install-config --client "${client}" --launcher local
  fi
fi

say "Done. Next steps:"
echo "    Try it without Google:   ${PACKAGE} --demo doctor"
echo "    Connect Google:          ${PACKAGE} auth login --client-secrets <file>"
echo "    Guide:                   https://github.com/mdarkhan/taglinc-google-ads-mcp/blob/main/docs/oauth-setup.md"
