"""The TagLinc icon ships in the package and is advertised in serverInfo."""

from __future__ import annotations

import base64
import json
from pathlib import Path

from taglinc_google_ads_mcp.server import server_icons

ROOT = Path(__file__).resolve().parents[2]
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


def test_server_icon_is_png_data_uri() -> None:
    (icon,) = server_icons()
    assert icon.mime_type == "image/png"
    assert icon.sizes == ["64x64"]
    prefix = "data:image/png;base64,"
    assert icon.src.startswith(prefix)
    assert base64.b64decode(icon.src[len(prefix) :]).startswith(PNG_MAGIC)


def test_mcpb_icon_exists() -> None:
    manifest = json.loads((ROOT / "mcpb" / "manifest.json").read_text())
    assert (ROOT / "mcpb" / manifest["icon"]).read_bytes().startswith(PNG_MAGIC)
