"""Add this server to an MCP client's configuration, safely.

Rules (blueprint §N.13):

* Never silently overwrite: an existing, different entry is only replaced after showing a
  diff and getting a "yes" (or ``--yes``).
* Back up any existing file before changing it (``<file>.taglinc-backup-<timestamp>``).
* Refuse to touch a file that can't be parsed (e.g. JSON with comments); print the snippet
  to add manually instead.
* Write atomically, keeping the file's permissions.
* For clients whose config lives in shared/global files we shouldn't rewrite (Claude Code's
  user config, Cline's editor storage), print the client's own command or the snippet.
"""

from __future__ import annotations

import difflib
import json
import os
import re
import shutil
import stat
import sys
import tempfile
import tomllib
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Final, Literal

from taglinc_google_ads_mcp import __version__

CLIENTS: Final[tuple[str, ...]] = (
    "claude-desktop",
    "claude-code",
    "codex",
    "gemini",
    "antigravity",
    "cursor",
    "vscode",
    "windsurf",
    "cline",
    "roo",
    "continue",
)
Scope = Literal["user", "project"]
Action = Literal["created", "updated", "unchanged", "printed", "dry-run", "declined"]

PACKAGE: Final = "taglinc-google-ads-mcp"
DEFAULT_NAME: Final = "taglinc-google-ads"
_NAME_RE: Final = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
_ENV_KEY_RE: Final = re.compile(r"^TAGLINC_[A-Z0-9_]+$")
_SECRET_HINT: Final = re.compile(r"TOKEN|SECRET|PASSWORD|KEY", re.IGNORECASE)


class InstallError(RuntimeError):
    """The configuration can't be changed safely. The message says what to do instead."""


@dataclass(frozen=True)
class ServerSpec:
    name: str = DEFAULT_NAME
    command: str = "uvx"
    args: tuple[str, ...] = (f"{PACKAGE}=={__version__}",)
    env: dict[str, str] = field(default_factory=dict)

    def mcp_servers_entry(self) -> dict[str, Any]:
        entry: dict[str, Any] = {"command": self.command, "args": list(self.args)}
        if self.env:
            entry["env"] = dict(self.env)
        return entry


@dataclass
class Result:
    client: str
    action: Action
    path: Path | None = None
    backup: Path | None = None
    diff: str = ""
    message: str = ""


def default_spec(
    *,
    name: str = DEFAULT_NAME,
    launcher: Literal["auto", "uvx", "local"] = "auto",
    env: dict[str, str] | None = None,
) -> ServerSpec:
    """How the client should start the server.

    ``uvx`` pins the released version. Development builds aren't on PyPI, so ``auto`` then
    uses the absolute path of the installed ``taglinc-google-ads-mcp`` command instead.
    """
    if not _NAME_RE.fullmatch(name):
        raise InstallError("--name may contain letters, digits, '-' and '_' (max 64).")
    env = dict(env or {})
    for key in env:
        if not _ENV_KEY_RE.fullmatch(key):
            raise InstallError(f"Only TAGLINC_* settings can be set here, not '{key}'.")
        if _SECRET_HINT.search(key):
            raise InstallError(
                f"'{key}' looks like a secret. Secrets don't belong in client config files; "
                "use `taglinc-google-ads-mcp auth login` / `http-token create` instead."
            )
    use_local = launcher == "local" or (launcher == "auto" and ".dev" in __version__)
    if use_local:
        command = _local_command()
        if command is None:
            raise InstallError(
                f"Can't find the '{PACKAGE}' command on PATH or next to this Python. "
                f"Install it with `uv tool install {PACKAGE}` or use --launcher uvx."
            )
        return ServerSpec(name=name, command=command, args=(), env=env)
    return ServerSpec(name=name, env=env)


def _local_command() -> str | None:
    """The installed command: on PATH, else the one beside the running interpreter.

    The second case covers running from a virtual environment that isn't activated
    (e.g. ``.venv/bin/taglinc-google-ads-mcp install-config``), where the command isn't on PATH.
    """
    found = shutil.which(PACKAGE)
    if found:
        return str(Path(found).resolve())
    scripts = Path(sys.executable).parent
    for candidate in (scripts / PACKAGE, scripts / f"{PACKAGE}.exe"):
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate.absolute())
    return None


# ---- client locations ---------------------------------------------------------------------
def _home() -> Path:
    return Path.home()


def _appdata() -> Path:
    return Path(os.environ.get("APPDATA") or (_home() / "AppData" / "Roaming"))


def config_path(client: str, scope: Scope, cwd: Path) -> Path | None:  # noqa: PLR0911, PLR0912
    """Config file for ``client``; None when we only print instructions."""
    home = _home()
    if client == "claude-desktop":
        if sys.platform == "darwin":
            return home / "Library/Application Support/Claude/claude_desktop_config.json"
        if sys.platform == "win32":
            return _appdata() / "Claude/claude_desktop_config.json"
        raise InstallError("Claude Desktop has no official Linux build; use another client.")
    if client == "claude-code":
        return cwd / ".mcp.json" if scope == "project" else None
    if client == "cursor":
        return cwd / ".cursor/mcp.json" if scope == "project" else home / ".cursor/mcp.json"
    if client == "windsurf":
        return home / ".codeium/windsurf/mcp_config.json"
    if client == "gemini":
        return (
            cwd / ".gemini/settings.json" if scope == "project" else home / ".gemini/settings.json"
        )
    if client == "antigravity":
        # https://antigravity.google/docs/mcp: global and workspace config files.
        return (
            cwd / ".agents/mcp_config.json"
            if scope == "project"
            else home / ".gemini/config/mcp_config.json"
        )
    if client == "vscode":
        return cwd / ".vscode/mcp.json"
    if client == "roo":
        return cwd / ".roo/mcp.json"
    if client == "codex":
        return cwd / ".codex/config.toml" if scope == "project" else home / ".codex/config.toml"
    if client == "continue":
        base = cwd if scope == "project" else home
        return base / ".continue/mcpServers" / f"{DEFAULT_NAME}.yaml"
    if client == "cline":
        return None
    raise InstallError(f"Unknown client '{client}'. Choose one of: {', '.join(CLIENTS)}.")


# ---- snippets -----------------------------------------------------------------------------
def _toml_str(value: str) -> str:
    return json.dumps(value)  # JSON string escapes are valid TOML basic strings


def codex_snippet(spec: ServerSpec) -> str:
    lines = [
        f"[mcp_servers.{spec.name}]",
        f"command = {_toml_str(spec.command)}",
        f"args = [{', '.join(_toml_str(a) for a in spec.args)}]",
    ]
    if spec.env:
        lines.append("")
        lines.append(f"[mcp_servers.{spec.name}.env]")
        lines.extend(f"{k} = {_toml_str(v)}" for k, v in sorted(spec.env.items()))
    return "\n".join(lines) + "\n"


def continue_snippet(spec: ServerSpec) -> str:
    lines = [
        "name: TagLinc Google Ads",
        f"version: {__version__}",
        "schema: v1",
        "mcpServers:",
        f"  - name: {spec.name}",
        "    type: stdio",
        f"    command: {json.dumps(spec.command)}",
        f"    args: {json.dumps(list(spec.args))}",
    ]
    if spec.env:
        lines.append("    env:")
        lines.extend(f"      {k}: {json.dumps(v)}" for k, v in sorted(spec.env.items()))
    return "\n".join(lines) + "\n"


def json_entry(client: str, spec: ServerSpec) -> tuple[str, dict[str, Any]]:
    """(top-level key, entry) for JSON-configured clients."""
    entry = spec.mcp_servers_entry()
    if client == "vscode":
        return "servers", {"type": "stdio", **entry}
    if client == "cline":
        return "mcpServers", {**entry, "disabled": False}
    return "mcpServers", entry


def claude_code_command(spec: ServerSpec) -> str:
    env = "".join(f" --env {k}={v}" for k, v in sorted(spec.env.items()))
    args = " ".join(spec.args)
    return f"claude mcp add --scope user{env} {spec.name} -- {spec.command} {args}".rstrip()


def snippet(client: str, spec: ServerSpec) -> str:
    if client == "codex":
        return codex_snippet(spec)
    if client == "continue":
        return continue_snippet(spec)
    key, entry = json_entry(client, spec)
    return json.dumps({key: {spec.name: entry}}, indent=2) + "\n"


# ---- file operations ----------------------------------------------------------------------
def _diff(path: Path, old: str, new: str) -> str:
    return "".join(
        difflib.unified_diff(
            old.splitlines(keepends=True),
            new.splitlines(keepends=True),
            fromfile=f"{path} (current)",
            tofile=f"{path} (new)",
        )
    )


def _backup(path: Path, now: Callable[[], datetime]) -> Path:
    backup = path.with_name(f"{path.name}.taglinc-backup-{now().strftime('%Y%m%d%H%M%S')}")
    shutil.copy2(path, backup)
    return backup


def _atomic_write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    mode = stat.S_IMODE(path.stat().st_mode) if path.exists() else 0o600
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(content)
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def _new_content(
    client: str, path: Path, current: str | None, spec: ServerSpec
) -> tuple[str, bool]:
    """(new file content, whether an existing *different* entry is replaced)."""
    if client == "continue":
        new = continue_snippet(spec)
        return new, current is not None and current != new

    if client == "codex":
        try:
            data = tomllib.loads(current or "")
        except tomllib.TOMLDecodeError:
            raise InstallError(
                f"{path} isn't valid TOML, so it wasn't changed. Add this manually:\n\n"
                + codex_snippet(spec)
            ) from None
        existing = data.get("mcp_servers", {}).get(spec.name)
        if existing is not None:
            if existing == spec.mcp_servers_entry():
                return current or "", False
            raise InstallError(
                f"{path} already has [mcp_servers.{spec.name}] with different settings. "
                "TOML files are only appended to, never rewritten; edit that table manually "
                f"to:\n\n{codex_snippet(spec)}"
            )
        prefix = (current or "").rstrip("\n")
        return (prefix + "\n\n" if prefix else "") + codex_snippet(spec), False

    try:
        data = json.loads(current) if current and current.strip() else {}
    except ValueError:
        raise InstallError(
            f"{path} couldn't be parsed as plain JSON (it may contain comments), so it "
            f"wasn't changed. Add this manually:\n\n{snippet(client, spec)}"
        ) from None
    if not isinstance(data, dict):
        raise InstallError(f"{path} doesn't contain a JSON object, so it wasn't changed.")
    key, entry = json_entry(client, spec)
    servers = data.setdefault(key, {})
    if not isinstance(servers, dict):
        raise InstallError(f"'{key}' in {path} isn't an object, so it wasn't changed.")
    replacing = spec.name in servers and servers[spec.name] != entry
    servers[spec.name] = entry
    return json.dumps(data, indent=2, ensure_ascii=False) + "\n", replacing


def install(
    client: str,
    spec: ServerSpec,
    *,
    scope: Scope = "user",
    cwd: Path | None = None,
    path_override: Path | None = None,
    dry_run: bool = False,
    assume_yes: bool = False,
    confirm: Callable[[str], bool] | None = None,
    now: Callable[[], datetime] = datetime.now,
) -> Result:
    if client not in CLIENTS:
        raise InstallError(f"Unknown client '{client}'. Choose one of: {', '.join(CLIENTS)}.")
    path = path_override or config_path(client, scope, cwd or Path.cwd())

    if path is None:
        if client == "claude-code":
            message = (
                "Claude Code keeps user-scope servers in its own config; add it with:\n\n"
                + claude_code_command(spec)
                + "\n\n(or rerun with --scope project to write ./.mcp.json)"
            )
        else:
            message = (
                "Cline stores its settings inside your editor. Open Cline → MCP Servers → "
                "Configure MCP Servers and add:\n\n"
                + snippet(client, spec)
                + "\n(or rerun with --config-path pointing at cline_mcp_settings.json)"
            )
        return Result(client=client, action="printed", message=message)

    current = path.read_text(encoding="utf-8") if path.exists() else None
    new, replacing = _new_content(client, path, current, spec)
    if current == new:
        return Result(client=client, action="unchanged", path=path, message="Already configured.")

    diff = _diff(path, current or "", new)
    if dry_run:
        return Result(client=client, action="dry-run", path=path, diff=diff)
    if replacing and not assume_yes:
        question = f"{path} already has a '{spec.name}' entry with different settings. Replace it?"
        if confirm is None or not confirm(question):
            return Result(
                client=client,
                action="declined",
                path=path,
                diff=diff,
                message="Kept the existing entry (use --yes to replace it).",
            )

    backup = _backup(path, now) if current is not None else None
    _atomic_write(path, new)
    return Result(
        client=client,
        action="updated" if current is not None else "created",
        path=path,
        backup=backup,
        diff=diff,
    )
