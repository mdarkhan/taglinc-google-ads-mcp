"""Append-only local audit log of every write attempted through this server.

One JSON object per line in ``<config dir>/audit.log`` (owner-only on POSIX). Entries
contain tool names, targets and parameters, never credentials. A ``pending`` entry is
written before a change is sent to Google; if it can't be written, the change is not
made.
"""

from __future__ import annotations

import json
import os
import secrets
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final, Literal

from taglinc_google_ads_mcp._logging import redact

AUDIT_FILE: Final = "audit.log"

Outcome = Literal["pending", "applied", "failed", "declined"]


class AuditError(RuntimeError):
    """The audit log could not be written."""


class AuditLog:
    def __init__(self, config_dir: Path) -> None:
        self.path = config_dir / AUDIT_FILE

    def record(
        self,
        *,
        outcome: Outcome,
        profile: str,
        tool: str,
        target: str,
        params: dict[str, Any],
        audit_id: str | None = None,
        error_kind: str | None = None,
    ) -> str:
        entry_id = audit_id or secrets.token_hex(8)
        entry = {
            "ts": datetime.now(UTC).isoformat(timespec="seconds"),
            "id": entry_id,
            "outcome": outcome,
            "profile": profile,
            "tool": tool,
            "target": target,
            "params": params,
            "error_kind": error_kind,
        }
        line = redact(json.dumps(entry, sort_keys=True, default=str)) + "\n"
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND
            fd = os.open(self.path, flags, 0o600)
            try:
                if sys.platform != "win32":
                    os.fchmod(fd, 0o600)
                os.write(fd, line.encode("utf-8"))
            finally:
                os.close(fd)
        except OSError as exc:
            raise AuditError(
                f"Could not write the audit log at {self.path}: {exc.strerror}"
            ) from None
        return entry_id

    def read(self) -> list[dict[str, Any]]:
        try:
            lines = self.path.read_text(encoding="utf-8").splitlines()
        except FileNotFoundError:
            return []
        return [json.loads(line) for line in lines if line.strip()]
