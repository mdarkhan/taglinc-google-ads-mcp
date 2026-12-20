"""Out-of-band human approval for write tools.

A preview's confirmation token is returned to the AI agent, so on its own it only proves that
the *agent* confirmed. Live testing showed an agent applying a change right after the
preview without asking the person. When the MCP client can't ask the person itself
(elicitation), the server shows a native dialog on the user's computer instead. The agent
never sees or answers it.

Text is always passed as process arguments or environment variables, never spliced into a
script, so names chosen by the agent can't inject commands.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, Final, Literal, Protocol

Decision = Literal["approved", "declined", "unavailable"]

# Under the 60 s request timeout most MCP clients use, so a dialog answered late can't apply
# a change after the client has already given up on the call.
DIALOG_TIMEOUT_S: Final = 50
MAX_MESSAGE_CHARS: Final = 1500
APPROVE: Final = "Approve"

_MAC_SCRIPT: Final = f"""on run argv
  set r to display dialog (item 2 of argv) with title (item 1 of argv) \
buttons {{"Cancel", "{APPROVE}"}} default button "Cancel" cancel button "Cancel" \
with icon caution giving up after {DIALOG_TIMEOUT_S}
  if gave up of r then return "timeout"
  return button returned of r
end run"""

_WINDOWS_SCRIPT: Final = f"""Add-Type -AssemblyName System.Windows.Forms
$r = [System.Windows.Forms.MessageBox]::Show($env:TAGLINC_DIALOG_TEXT, \
$env:TAGLINC_DIALOG_TITLE, 'YesNo', 'Warning', 'Button2')
if ($r -eq 'Yes') {{ '{APPROVE}' }} else {{ 'Cancel' }}"""


class Approver(Protocol):
    def ask(self, title: str, message: str) -> Decision: ...


@dataclass
class HeadlessApprover:
    """No local screen (e.g. the HTTP transport, where the server may run elsewhere)."""

    def ask(self, title: str, message: str) -> Decision:
        return "unavailable"


@dataclass
class DialogApprover:
    """Native Approve/Cancel dialog: macOS osascript, Windows PowerShell, Linux zenity/kdialog."""

    platform: str = sys.platform
    env: Mapping[str, str] = field(default_factory=lambda: dict(os.environ))
    which: Callable[[str], str | None] = shutil.which
    run: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run
    timeout_s: float = DIALOG_TIMEOUT_S

    def command(  # noqa: PLR0911 - one return per platform/tool
        self, title: str, message: str
    ) -> tuple[list[str], dict[str, str]] | None:
        """The dialog command and extra environment, or None when no dialog can be shown."""
        message = _clip(message)
        if self.platform == "darwin":
            if not self.which("osascript"):
                return None
            return ["osascript", "-e", _MAC_SCRIPT, title, message], {}
        if self.platform == "win32":
            shell = self.which("powershell") or self.which("pwsh")
            if not shell:
                return None
            cmd = [shell, "-NoProfile", "-NonInteractive", "-Command", _WINDOWS_SCRIPT]
            return cmd, {"TAGLINC_DIALOG_TITLE": title, "TAGLINC_DIALOG_TEXT": message}
        if not (self.env.get("DISPLAY") or self.env.get("WAYLAND_DISPLAY")):
            return None
        if self.which("zenity"):
            return [
                "zenity",
                "--question",
                "--no-markup",
                "--default-cancel",
                f"--title={title}",
                f"--text={message}",
                f"--ok-label={APPROVE}",
                "--cancel-label=Cancel",
                f"--timeout={int(self.timeout_s)}",
            ], {}
        if self.which("kdialog"):
            return [
                "kdialog",
                "--title",
                title,
                "--warningyesno",
                message,
                "--yes-label",
                APPROVE,
                "--no-label",
                "Cancel",
            ], {}
        return None

    def ask(self, title: str, message: str) -> Decision:
        built = self.command(title, message)
        if built is None:
            return "unavailable"
        cmd, extra_env = built
        kwargs: dict[str, Any] = {
            "capture_output": True,
            "text": True,
            "timeout": self.timeout_s + 5,
            "stdin": subprocess.DEVNULL,
            "check": False,
        }
        if extra_env:
            kwargs["env"] = {**self.env, **extra_env}
        try:
            done = self.run(cmd, **kwargs)
        except subprocess.TimeoutExpired:
            return "declined"  # no answer in time: never apply
        except OSError:
            return "unavailable"
        return _decide(cmd[0], done)


def _decide(program: str, done: subprocess.CompletedProcess[str]) -> Decision:  # noqa: PLR0911
    out = (done.stdout or "").strip()
    name = os.path.basename(program).lower()
    if name.startswith("osascript"):
        if done.returncode == 0:
            return "approved" if out == APPROVE else "declined"
        # -128 is "User canceled". Anything else means no dialog could be shown.
        return "declined" if "-128" in (done.stderr or "") else "unavailable"
    if name.startswith(("powershell", "pwsh")):
        if done.returncode != 0:
            return "unavailable"
        return "approved" if out == APPROVE else "declined"
    # zenity: 0 approve, 1 cancel, 5 timeout. kdialog: 0 yes, 1 no.
    if done.returncode == 0:
        return "approved"
    if done.returncode in (1, 5):
        return "declined"
    return "unavailable"


def _clip(message: str) -> str:
    if len(message) <= MAX_MESSAGE_CHARS:
        return message
    return message[: MAX_MESSAGE_CHARS - 1] + "…"
