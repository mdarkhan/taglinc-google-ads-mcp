"""Release metadata stays consistent, and every config snippet in the docs parses."""

from __future__ import annotations

import json
import re
import tomllib
from pathlib import Path

import pytest

from taglinc_google_ads_mcp import __version__

ROOT = Path(__file__).resolve().parents[2]
DOCS = [ROOT / "README.md", *sorted((ROOT / "docs").glob("*.md"))]
FENCE = re.compile(r"```(json|toml)\n(.*?)```", re.DOTALL)


def base_version(version: str) -> str:
    return re.sub(r"(\.dev\d+|rc\d+|a\d+|b\d+)$", "", version)


def test_server_json_matches_package() -> None:
    server = json.loads((ROOT / "server.json").read_text())
    assert server["name"] == "io.github.mdarkhan/taglinc-google-ads-mcp"
    assert server["version"] == base_version(__version__)
    package = server["packages"][0]
    assert package["identifier"] == "taglinc-google-ads-mcp"
    assert package["version"] == server["version"]
    assert len(server["description"]) <= 100
    for var in package["environmentVariables"]:
        assert var["name"].startswith("TAGLINC_GOOGLE_ADS_")
        assert not var.get("isSecret"), "secrets must never be configured through env vars"


def test_readme_carries_registry_ownership_marker() -> None:
    server = json.loads((ROOT / "server.json").read_text())
    assert f"mcp-name: {server['name']}" in (ROOT / "README.md").read_text()


def test_mcpb_manifest_matches_package() -> None:
    manifest = json.loads((ROOT / "mcpb/manifest.json").read_text())
    assert manifest["version"] == base_version(__version__)
    assert manifest["server"]["type"] == "uv"
    assert (ROOT / manifest["server"]["entry_point"]).exists()
    env = manifest["server"]["mcp_config"]["env"]
    for key, value in env.items():
        name = re.fullmatch(r"\$\{user_config\.(\w+)\}", value)
        assert name and name.group(1) in manifest["user_config"], key
    assert not any(c.get("sensitive") for c in manifest["user_config"].values())


@pytest.mark.parametrize("doc", DOCS, ids=lambda p: p.name)
def test_doc_snippets_parse(doc: Path) -> None:
    for lang, body in FENCE.findall(doc.read_text()):
        if lang == "json":
            if body.lstrip().startswith("//") or "${input:" in body:
                continue  # annotated/JSONC examples are intentional
            json.loads(body)
        else:
            tomllib.loads(body)


def test_install_docs_pin_the_release_version() -> None:
    text = (ROOT / "docs/installation.md").read_text()
    pins = set(re.findall(r"taglinc-google-ads-mcp==([0-9]+(?:\.[0-9A-Za-z]+)*)", text))
    assert pins == {base_version(__version__)}
