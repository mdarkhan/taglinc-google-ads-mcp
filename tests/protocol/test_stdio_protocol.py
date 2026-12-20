"""End-to-end checks over a real STDIO subprocess, as MCP clients run the server."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading

import pytest
from mcp import Client, StdioServerParameters

from tests.conftest import DEFAULT_TOOLS

SERVER_CMD = [sys.executable, "-m", "taglinc_google_ads_mcp"]
TIMEOUT_S = 30


def _env() -> dict[str, str]:
    env = dict(os.environ)
    env.pop("TAGLINC_GOOGLE_ADS_CAPABILITIES", None)
    env["TAGLINC_LOG_LEVEL"] = "INFO"
    # Never touch the real OS keyring from the subprocess; the conftest fixture has
    # already pointed TAGLINC_GOOGLE_ADS_CONFIG_DIR at a per-test temp dir.
    env["TAGLINC_GOOGLE_ADS_CREDENTIAL_STORE"] = "file"
    return env


@pytest.mark.parametrize("mode", ["auto", "legacy"])
async def test_client_lists_and_calls_tools_over_stdio(mode: str) -> None:
    params = StdioServerParameters(command=SERVER_CMD[0], args=SERVER_CMD[1:], env=_env())
    async with Client(params, mode=mode, read_timeout_seconds=TIMEOUT_S) as client:
        tools = await client.list_tools()
        assert {t.name for t in tools.tools} == DEFAULT_TOOLS
        result = await client.call_tool("ads_server_info", {})
    assert result.is_error is False
    assert result.structured_content is not None
    assert result.structured_content["name"] == "taglinc-google-ads-mcp"


def test_stdout_carries_only_json_rpc() -> None:
    """Every stdout line must be a JSON-RPC message; logs must go to stderr."""
    messages: list[dict[str, object]] = [
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-11-25",
                "capabilities": {},
                "clientInfo": {"name": "taglinc-test", "version": "0"},
            },
        },
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
    ]
    proc = subprocess.Popen(
        SERVER_CMD,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=_env(),
    )
    # Kill the server if anything below blocks, so the test can never hang.
    watchdog = threading.Timer(TIMEOUT_S, proc.kill)
    watchdog.start()
    stdout_lines: list[str] = []
    try:
        assert proc.stdin is not None
        assert proc.stdout is not None

        def send(message: dict[str, object]) -> None:
            assert proc.stdin is not None
            proc.stdin.write(json.dumps(message) + "\n")
            proc.stdin.flush()

        def read_until(response_id: int) -> None:
            assert proc.stdout is not None
            while True:
                line = proc.stdout.readline()
                assert line, "server closed stdout before responding"
                stdout_lines.append(line)
                if line.strip() and json.loads(line).get("id") == response_id:
                    return

        # Keep stdin open until each response arrives, as a real client does;
        # closing stdin (EOF) is the shutdown signal.
        send(messages[0])
        read_until(1)
        send(messages[1])
        send(messages[2])
        read_until(2)
        proc.stdin.close()
        stdout_lines.extend(proc.stdout.readlines())
        stderr = proc.stderr.read() if proc.stderr else ""
        proc.wait(timeout=TIMEOUT_S)
    finally:
        watchdog.cancel()
        if proc.poll() is None:
            proc.kill()

    lines = [line for line in stdout_lines if line.strip()]
    parsed = [json.loads(line) for line in lines]  # raises if any line is not JSON
    assert all(msg.get("jsonrpc") == "2.0" for msg in parsed)

    by_id = {msg.get("id"): msg for msg in parsed}
    assert "result" in by_id[1], by_id[1]
    assert by_id[1]["result"]["serverInfo"]["name"] == "taglinc-google-ads-mcp"
    assert by_id[1]["result"]["serverInfo"]["icons"][0]["mimeType"] == "image/png"
    tool_names = [t["name"] for t in by_id[2]["result"]["tools"]]
    assert set(tool_names) == DEFAULT_TOOLS

    assert "starting" in stderr  # our startup log went to stderr
