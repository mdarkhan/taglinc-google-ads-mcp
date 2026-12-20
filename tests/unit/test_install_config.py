"""install-config: safe edits of MCP client configs (all in temp dirs; HOME is redirected)."""

from __future__ import annotations

import json
import stat
import sys
import tomllib
from datetime import datetime
from pathlib import Path

import pytest

from taglinc_google_ads_mcp import install_config as ic
from taglinc_google_ads_mcp.cli import EXIT_ERROR, EXIT_OK, main

SPEC = ic.ServerSpec(args=("taglinc-google-ads-mcp==1.2.3",))
FIXED = datetime(2026, 12, 10, 9, 30, 0)


@pytest.fixture(autouse=True)
def fake_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(ic, "_home", lambda: home)
    return home


def run(client: str, *, cwd: Path, **kwargs: object) -> ic.Result:
    return ic.install(client, SPEC, cwd=cwd, now=lambda: FIXED, **kwargs)  # type: ignore[arg-type]


# ---- JSON clients -------------------------------------------------------------------------
def test_creates_new_json_config(fake_home: Path, tmp_path: Path) -> None:
    result = run("cursor", cwd=tmp_path)
    path = fake_home / ".cursor/mcp.json"
    assert result.action == "created" and result.path == path and result.backup is None
    data = json.loads(path.read_text())
    assert data == {
        "mcpServers": {
            "taglinc-google-ads": {"command": "uvx", "args": ["taglinc-google-ads-mcp==1.2.3"]}
        }
    }
    if sys.platform != "win32":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_merges_keeps_others_and_backs_up(fake_home: Path, tmp_path: Path) -> None:
    path = fake_home / ".cursor/mcp.json"
    path.parent.mkdir(parents=True)
    original = '{"mcpServers": {"other": {"command": "x"}}, "theme": "dark"}\n'
    path.write_text(original)
    path.chmod(0o640)
    result = run("cursor", cwd=tmp_path)
    assert result.action == "updated"
    assert result.backup == path.with_name("mcp.json.taglinc-backup-20261210093000")
    assert result.backup.read_text() == original
    data = json.loads(path.read_text())
    assert data["mcpServers"]["other"] == {"command": "x"}
    assert data["theme"] == "dark"
    assert "taglinc-google-ads" in data["mcpServers"]
    if sys.platform != "win32":
        assert stat.S_IMODE(path.stat().st_mode) == 0o640  # permissions preserved


def test_idempotent(fake_home: Path, tmp_path: Path) -> None:
    run("windsurf", cwd=tmp_path)
    again = run("windsurf", cwd=tmp_path)
    assert again.action == "unchanged"
    backups = list((fake_home / ".codeium/windsurf").glob("*taglinc-backup*"))
    assert backups == []


def test_different_existing_entry_needs_consent(fake_home: Path, tmp_path: Path) -> None:
    path = fake_home / ".gemini/settings.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"mcpServers": {"taglinc-google-ads": {"command": "old"}}}))
    before = path.read_text()

    declined = run("gemini", cwd=tmp_path)
    assert declined.action == "declined"
    assert path.read_text() == before
    assert "old" in declined.diff

    refused = run("gemini", cwd=tmp_path, confirm=lambda q: False)
    assert refused.action == "declined" and path.read_text() == before

    accepted = run("gemini", cwd=tmp_path, confirm=lambda q: True)
    assert accepted.action == "updated" and accepted.backup is not None
    assert json.loads(path.read_text())["mcpServers"]["taglinc-google-ads"]["command"] == "uvx"


def test_assume_yes_replaces(tmp_path: Path) -> None:
    path = tmp_path / "custom.json"
    path.write_text(json.dumps({"mcpServers": {"taglinc-google-ads": {"command": "old"}}}))
    result = run("cursor", cwd=tmp_path, path_override=path, assume_yes=True)
    assert result.action == "updated"


@pytest.mark.parametrize(
    "content", ['{\n  // comment\n  "mcpServers": {}\n}', "[1, 2]", '{"mcpServers": []}']
)
def test_unparseable_or_odd_json_is_never_touched(tmp_path: Path, content: str) -> None:
    path = tmp_path / "cfg.json"
    path.write_text(content)
    with pytest.raises(ic.InstallError, match="wasn't changed"):
        run("cursor", cwd=tmp_path, path_override=path)
    assert path.read_text() == content
    assert list(tmp_path.glob("*taglinc-backup*")) == []


def test_vscode_uses_servers_key_and_type(tmp_path: Path) -> None:
    run("vscode", cwd=tmp_path)
    data = json.loads((tmp_path / ".vscode/mcp.json").read_text())
    assert data["servers"]["taglinc-google-ads"]["type"] == "stdio"
    assert "mcpServers" not in data


def test_project_scope_paths(tmp_path: Path) -> None:
    assert run("claude-code", cwd=tmp_path, scope="project").path == tmp_path / ".mcp.json"
    assert run("roo", cwd=tmp_path).path == tmp_path / ".roo/mcp.json"
    assert run("cursor", cwd=tmp_path, scope="project").path == tmp_path / ".cursor/mcp.json"


def test_dry_run_writes_nothing(tmp_path: Path, fake_home: Path) -> None:
    result = run("cursor", cwd=tmp_path, dry_run=True)
    assert result.action == "dry-run"
    assert '"taglinc-google-ads"' in result.diff
    assert not (fake_home / ".cursor/mcp.json").exists()


# ---- Codex TOML -------------------------------------------------------------------------------
def test_codex_appends_table(fake_home: Path, tmp_path: Path) -> None:
    path = fake_home / ".codex/config.toml"
    path.parent.mkdir(parents=True)
    path.write_text('model = "o4"\n\n[mcp_servers.other]\ncommand = "x"\n')
    spec = ic.ServerSpec(
        args=("taglinc-google-ads-mcp==1.2.3",), env={"TAGLINC_GOOGLE_ADS_DEMO": "1"}
    )
    result = ic.install("codex", spec, cwd=tmp_path, now=lambda: FIXED)
    assert result.action == "updated" and result.backup is not None
    data = tomllib.loads(path.read_text())
    assert data["model"] == "o4"
    assert data["mcp_servers"]["other"] == {"command": "x"}
    assert data["mcp_servers"]["taglinc-google-ads"] == {
        "command": "uvx",
        "args": ["taglinc-google-ads-mcp==1.2.3"],
        "env": {"TAGLINC_GOOGLE_ADS_DEMO": "1"},
    }
    assert ic.install("codex", spec, cwd=tmp_path).action == "unchanged"


def test_codex_never_rewrites_a_different_table(fake_home: Path, tmp_path: Path) -> None:
    path = fake_home / ".codex/config.toml"
    path.parent.mkdir(parents=True)
    path.write_text('[mcp_servers.taglinc-google-ads]\ncommand = "old"\n')
    before = path.read_text()
    with pytest.raises(ic.InstallError, match="manually"):
        run("codex", cwd=tmp_path)
    assert path.read_text() == before
    path.write_text("not = = toml")
    with pytest.raises(ic.InstallError, match="isn't valid TOML"):
        run("codex", cwd=tmp_path)


# ---- Continue YAML, print-only clients, Claude Desktop ----------------------------------------
def test_continue_yaml_file(fake_home: Path, tmp_path: Path) -> None:
    result = run("continue", cwd=tmp_path)
    text = result.path.read_text() if result.path else ""
    assert result.path == fake_home / ".continue/mcpServers/taglinc-google-ads.yaml"
    assert "type: stdio" in text and '"taglinc-google-ads-mcp==1.2.3"' in text
    assert run("continue", cwd=tmp_path).action == "unchanged"


def test_print_only_clients(tmp_path: Path) -> None:
    code = run("claude-code", cwd=tmp_path)
    assert code.action == "printed"
    assert (
        "claude mcp add --scope user taglinc-google-ads -- uvx taglinc-google-ads-mcp==1.2.3"
        in code.message
    )
    cline = run("cline", cwd=tmp_path)
    assert cline.action == "printed" and '"disabled": false' in cline.message


def test_claude_desktop_paths(
    fake_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("taglinc_google_ads_mcp.install_config.sys.platform", "darwin")
    path = run("claude-desktop", cwd=tmp_path).path
    assert path == fake_home / "Library/Application Support/Claude/claude_desktop_config.json"
    monkeypatch.setattr("taglinc_google_ads_mcp.install_config.sys.platform", "linux")
    with pytest.raises(ic.InstallError, match="no official Linux"):
        run("claude-desktop", cwd=tmp_path)


def test_unknown_client(tmp_path: Path) -> None:
    with pytest.raises(ic.InstallError, match="Unknown client"):
        run("notepad", cwd=tmp_path)


# ---- spec validation ------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("kwargs", "match"),
    [
        ({"env": {"PATH": "/x"}}, "Only TAGLINC_"),
        ({"env": {"TAGLINC_GOOGLE_ADS_HTTP_TOKEN": "x"}}, "looks like a secret"),
        ({"env": {"TAGLINC_API_KEY": "x"}}, "looks like a secret"),
        ({"name": "bad name!"}, "--name"),
    ],
)
def test_spec_validation(kwargs: dict[str, object], match: str) -> None:
    with pytest.raises(ic.InstallError, match=match):
        ic.default_spec(launcher="uvx", **kwargs)  # type: ignore[arg-type]


def test_launchers(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    pinned = ic.default_spec(launcher="uvx")
    assert pinned.command == "uvx" and pinned.args[0].startswith("taglinc-google-ads-mcp==")
    exe = tmp_path / "taglinc-google-ads-mcp"
    exe.write_text("")
    monkeypatch.setattr("taglinc_google_ads_mcp.install_config.shutil.which", lambda name: str(exe))
    local = ic.default_spec(launcher="local")
    assert local.command == str(exe.resolve()) and local.args == ()
    monkeypatch.setattr(ic, "__version__", "0.1.0.dev0")
    assert ic.default_spec(launcher="auto").command == str(exe.resolve())
    monkeypatch.setattr("taglinc_google_ads_mcp.install_config.shutil.which", lambda name: None)
    empty = tmp_path / "empty"
    empty.mkdir()
    monkeypatch.setattr(
        "taglinc_google_ads_mcp.install_config.sys.executable", str(empty / "python")
    )
    with pytest.raises(ic.InstallError, match="Can't find"):
        ic.default_spec(launcher="local")
    # Not on PATH, but beside the running interpreter (an unactivated virtual environment).
    exe.chmod(0o755)
    monkeypatch.setattr(
        "taglinc_google_ads_mcp.install_config.sys.executable", str(tmp_path / "python")
    )
    assert ic.default_spec(launcher="local").command == str(exe.absolute())


# ---- CLI --------------------------------------------------------------------------------------
def test_cli_install_config(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    path = tmp_path / "cfg.json"
    args = ["install-config", "--client", "cursor", "--launcher", "uvx", "--config-path", str(path)]
    assert main([*args, "--dry-run"]) == EXIT_OK
    assert "dry run" in capsys.readouterr().out and not path.exists()
    assert main([*args, "--env", "TAGLINC_GOOGLE_ADS_DEFAULT_CUSTOMER_ID=1234567890"]) == EXIT_OK
    out = capsys.readouterr().out
    assert "Created" in out and "auth login" in out
    assert json.loads(path.read_text())["mcpServers"]["taglinc-google-ads"]["env"] == {
        "TAGLINC_GOOGLE_ADS_DEFAULT_CUSTOMER_ID": "1234567890"
    }
    assert main(args) == EXIT_ERROR  # different (no env) -> needs consent; stdin isn't a TTY
    assert "--yes" in capsys.readouterr().err
    assert main([*args, "--yes"]) == EXIT_OK
    assert "Backup" in capsys.readouterr().out
    assert main([*args, "--env", "bad"]) == EXIT_ERROR
    assert main(["install-config", "--client", "codex", "--launcher", "uvx", "--print"]) == EXIT_OK
    assert "[mcp_servers.taglinc-google-ads]" in capsys.readouterr().out


def test_antigravity_paths_and_empty_existing_file(fake_home: Path, tmp_path: Path) -> None:
    """Antigravity ships an empty (0-byte) mcp_config.json; that must be treated as {}."""
    path = fake_home / ".gemini/config/mcp_config.json"
    path.parent.mkdir(parents=True)
    path.write_text("")
    result = run("antigravity", cwd=tmp_path)
    assert result.action == "updated" and result.path == path
    assert result.backup is not None and result.backup.read_text() == ""
    entry = json.loads(path.read_text())["mcpServers"]["taglinc-google-ads"]
    assert entry["command"] == "uvx"
    assert ic.config_path("antigravity", "project", tmp_path) == (
        tmp_path / ".agents/mcp_config.json"
    )
