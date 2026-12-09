"""Timestamped audit log (same line format as lssm-tui)."""

from __future__ import annotations

import time
from pathlib import Path

from . import fsutil


class AuditLog:
    def __init__(self, log_file: Path, enabled: bool = True) -> None:
        self.log_file = log_file
        self.enabled = enabled

    def log(self, action: str, target: str, result: str, details: str = "") -> None:
        if not self.enabled:
            return
        stamp = time.strftime("%Y-%m-%d %H:%M:%S")
        line = (f'[{stamp}] ACTION="{action}" TARGET="{target}" '
                f'RESULT="{result}" DETAILS="{details}"\n')
        try:
            fsutil.append_text(self.log_file, line)
        except OSError:
            pass

    def delete(self) -> None:
        if not self.enabled:
            return
        try:
            self.log_file.unlink()
        except OSError:
            pass
