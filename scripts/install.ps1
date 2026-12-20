# TagLinc Google Ads MCP installer for Windows (PowerShell 5.1+).
#
# What it does (each step is printed and confirmed first):
#   1. Checks for `uv`; if missing, offers to install it with Astral's official installer.
#   2. Installs taglinc-google-ads-mcp with `uv tool install`.
#   3. Optionally adds it to one MCP client's config with `taglinc-google-ads-mcp install-config`
#      (which backs up the file and asks before replacing anything).
# It never asks for or stores passwords or tokens. Read it before running it.
$ErrorActionPreference = "Stop"

$Version = if ($env:TAGLINC_GOOGLE_ADS_VERSION) { $env:TAGLINC_GOOGLE_ADS_VERSION } else { "0.1.0" }
$Package = "taglinc-google-ads-mcp"

function Say($Message) { Write-Host "`n==> $Message" }
function Ask($Question) {
    $reply = Read-Host "$Question [y/N]"
    return $reply -match '^(y|yes)$'
}

Say "TagLinc Google Ads MCP installer (version $Version)"

if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
    Say "uv was not found. It's needed to install and run the server."
    Write-Host '    It would be installed with: irm https://astral.sh/uv/install.ps1 | iex'
    Write-Host "    (Astral's official installer; see https://docs.astral.sh/uv/)"
    if (Ask "Install uv now?") {
        powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
        $env:Path = "$env:USERPROFILE\.local\bin;$env:Path"
    } else {
        Write-Error "Install uv yourself, then run this script again."
        exit 1
    }
}

Say "Will run: uv tool install $Package==$Version"
if (Ask "Continue?") {
    uv tool install --force "$Package==$Version"
} else {
    Write-Error "Cancelled."
    exit 1
}

Say "Optional: add it to an MCP client."
Write-Host "    Clients: claude-desktop claude-code codex gemini antigravity cursor vscode windsurf cline roo continue"
$client = Read-Host "Client name (empty to skip)"
if ($client) {
    & $Package install-config --client $client --launcher local --dry-run
    if (Ask "Apply this change?") {
        & $Package install-config --client $client --launcher local
    }
}

Say "Done. Next steps:"
Write-Host "    Try it without Google:   $Package --demo doctor"
Write-Host "    Connect Google:          $Package auth login --client-secrets <file>"
Write-Host "    Guide:                   https://github.com/mdarkhan/taglinc-google-ads-mcp/blob/main/docs/oauth-setup.md"
