"""Timestamped audit log (same line format as lssm-tui)."""

from __future__ import annotations

import time
from pathlib import Path

from . import fsutil


def _quote(value: str) -> str:
    """Escape a field so it stays inside its ``"..."`` on one log line."""
    return (str(value).replace("\\", "\\\\").replace('"', '\\"')
            .replace("\n", "\\n").replace("\r", "\\r"))


class AuditLog:
    def __init__(self, log_file: Path, enabled: bool = True) -> None:
        self.log_file = log_file
        self.enabled = enabled
        # Why an entry could not be written.  Kept for the session: that entry stays missing.
        self.error: OSError | None = None

    def log(self, action: str, target: str, result: str, details: str = "") -> None:
        if not self.enabled:
            return
        stamp = time.strftime("%Y-%m-%d %H:%M:%S")
        line = (f'[{stamp}] ACTION="{_quote(action)}" TARGET="{_quote(target)}" '
                f'RESULT="{_quote(result)}" DETAILS="{_quote(details)}"\n')
        try:
            fsutil.append_text(self.log_file, line)
        except OSError as exc:
            self.error = exc

    def delete(self) -> None:
        if self.enabled:
            self.log_file.unlink(missing_ok=True)
