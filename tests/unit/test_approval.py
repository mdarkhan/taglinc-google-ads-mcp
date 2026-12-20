"""Native approval dialog: command per platform and how answers are read. No real window."""

from __future__ import annotations

import subprocess
from typing import Any

import pytest

from taglinc_google_ads_mcp.config import ConfigError, load_settings
from taglinc_google_ads_mcp.safety.approval import (
    MAX_MESSAGE_CHARS,
    DialogApprover,
    HeadlessApprover,
)

# The conftest fixture replaces DialogApprover.ask; these tests need the real one.
REAL_ASK = DialogApprover.ask

# Text an agent controls. It must reach the dialog as plain data, never as script.
TRICKY = 'Line 1\n"quoted" & $(whoami) `id`'


def done(cmd: list[str], rc: int, out: str = "", err: str = "") -> Any:
    return subprocess.CompletedProcess(cmd, rc, stdout=out, stderr=err)


def approver(
    platform: str, result: Any, *, tools: set[str], env: dict[str, str] | None = None
) -> tuple[DialogApprover, list[tuple[list[str], dict[str, Any]]]]:
    calls: list[tuple[list[str], dict[str, Any]]] = []

    def run(cmd: list[str], **kwargs: Any) -> Any:
        calls.append((cmd, kwargs))
        if isinstance(result, BaseException):
            raise result
        return result(cmd)

    a = DialogApprover(
        platform=platform,
        env=env or {},
        which=lambda name: f"/usr/bin/{name}" if name in tools else None,
        run=run,
    )
    return a, calls


def ask(a: DialogApprover, title: str = "T", message: str = "M") -> str:
    return REAL_ASK(a, title, message)


@pytest.mark.parametrize(
    ("rc", "out", "err", "expected"),
    [
        (0, "Approve\n", "", "approved"),
        (0, "timeout\n", "", "declined"),
        (1, "", "execution error: User canceled. (-128)", "declined"),
        (1, "", "execution error: No user interaction allowed. (-1713)", "unavailable"),
    ],
)
def test_macos(rc: int, out: str, err: str, expected: str) -> None:
    a, calls = approver("darwin", lambda cmd: done(cmd, rc, out, err), tools={"osascript"})
    assert ask(a, "Title", TRICKY) == expected
    cmd = calls[0][0]
    assert cmd[:2] == ["osascript", "-e"]
    assert cmd[3:] == ["Title", TRICKY]  # passed as arguments
    assert "whoami" not in cmd[2]  # never spliced into the script
    assert 'default button "Cancel"' in cmd[2]


def test_windows_passes_text_in_environment() -> None:
    a, calls = approver("win32", lambda cmd: done(cmd, 0, "Approve\r\n"), tools={"powershell"})
    assert ask(a, "Title", TRICKY + "'; Get-Date") == "approved"
    cmd, kwargs = calls[0]
    assert cmd[0].endswith("powershell") and "-NonInteractive" in cmd
    assert "Get-Date" not in " ".join(cmd)
    assert kwargs["env"]["TAGLINC_DIALOG_TEXT"].startswith("Line 1")
    assert "'Button2'" in cmd[-1]  # "No" is the default button


def test_windows_no_and_failure() -> None:
    a, _ = approver("win32", lambda cmd: done(cmd, 0, "Cancel"), tools={"pwsh"})
    assert ask(a) == "declined"
    a, _ = approver("win32", lambda cmd: done(cmd, 1, "", "boom"), tools={"pwsh"})
    assert ask(a) == "unavailable"


@pytest.mark.parametrize(
    ("rc", "expected"), [(0, "approved"), (1, "declined"), (5, "declined"), (255, "unavailable")]
)
def test_linux_zenity(rc: int, expected: str) -> None:
    a, calls = approver("linux", lambda cmd: done(cmd, rc), tools={"zenity"}, env={"DISPLAY": ":0"})
    assert ask(a) == expected
    assert "--default-cancel" in calls[0][0] and "--no-markup" in calls[0][0]


def test_linux_kdialog_fallback_and_no_display() -> None:
    a, calls = approver(
        "linux", lambda cmd: done(cmd, 0), tools={"kdialog"}, env={"WAYLAND_DISPLAY": "w"}
    )
    assert ask(a) == "approved" and calls[0][0][0] == "kdialog"
    a, calls = approver("linux", lambda cmd: done(cmd, 0), tools={"zenity"}, env={})
    assert ask(a) == "unavailable" and calls == []
    a, calls = approver("linux", lambda cmd: done(cmd, 0), tools=set(), env={"DISPLAY": ":0"})
    assert ask(a) == "unavailable"


def test_missing_tools_timeouts_and_os_errors() -> None:
    a, calls = approver("darwin", lambda cmd: done(cmd, 0, "Approve"), tools=set())
    assert ask(a) == "unavailable" and calls == []
    a, _ = approver("win32", lambda cmd: done(cmd, 0), tools=set())
    assert ask(a) == "unavailable"
    a, _ = approver("darwin", subprocess.TimeoutExpired(["osascript"], 1), tools={"osascript"})
    assert ask(a) == "declined"  # no answer in time never applies a change
    a, _ = approver("darwin", OSError("no"), tools={"osascript"})
    assert ask(a) == "unavailable"


def test_long_messages_are_clipped() -> None:
    a, calls = approver("darwin", lambda cmd: done(cmd, 0, "Approve"), tools={"osascript"})
    ask(a, "T", "x" * (MAX_MESSAGE_CHARS * 2))
    assert len(calls[0][0][-1]) == MAX_MESSAGE_CHARS


def test_headless_is_always_unavailable() -> None:
    assert HeadlessApprover().ask("T", "M") == "unavailable"


def test_write_approval_setting() -> None:
    assert load_settings({}).write_approval == "dialog"
    assert load_settings({"TAGLINC_GOOGLE_ADS_WRITE_APPROVAL": "AGENT"}).write_approval == "agent"
    with pytest.raises(ConfigError, match="TAGLINC_GOOGLE_ADS_WRITE_APPROVAL"):
        load_settings({"TAGLINC_GOOGLE_ADS_WRITE_APPROVAL": "none"})
