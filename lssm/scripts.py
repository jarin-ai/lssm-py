"""User scripts stored as ``name=path`` lines (``name:path`` also accepted).

Mirrors ``source.d/09_scripts.sh`` of lssm-tui.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from . import fsutil
from .audit import AuditLog


@dataclass
class Script:
    name: str
    path: str

    @property
    def exists(self) -> bool:
        return os.path.isfile(self.path)


def normalize_path(path: str, home: Path) -> str:
    """Expand a leading ``~`` to the real user's home and resolve like ``realpath -m``."""
    path = path.strip()
    if path == "~" or path.startswith("~/"):
        path = str(home) + path[1:]
    try:
        return os.path.realpath(path)
    except (OSError, ValueError):
        return path


def parse_scripts(text: str) -> list[Script]:
    scripts: list[Script] = []
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if "=" in line:
            name, path = line.split("=", 1)
        elif ":" in line:
            name, path = line.split(":", 1)
        else:
            continue
        name, path = name.strip(), path.strip()
        if name and path:
            scripts.append(Script(name, path))
    return scripts


def invalid_name_reason(name: str) -> str | None:
    """Why ``name`` cannot be stored as a ``name=path`` line, or None if it can."""
    if "=" in name:
        return "The name must not contain \u201c=\u201d."
    if name.startswith("#"):
        return "The name must not start with \u201c#\u201d (it would be read as a comment)."
    return None


class ScriptStore:
    def __init__(self, config_file: Path, audit: AuditLog) -> None:
        self.config_file = config_file
        self.audit = audit
        self.scripts: list[Script] = []

    def load(self) -> None:
        try:
            text = self.config_file.read_text(encoding="utf-8", errors="replace")
        except OSError:
            text = ""
        self.scripts = parse_scripts(text)

    def _save(self) -> None:
        fsutil.write_text(self.config_file,
                          "".join(f"{s.name}={s.path}\n" for s in self.scripts))

    def find(self, name: str) -> Script | None:
        return next((s for s in self.scripts if s.name == name), None)

    def add_or_update(self, name: str, path: str, old_name: str | None = None) -> str:
        """Add a script, or update an existing entry.

        ``old_name`` (when editing) allows renaming an entry in place.
        Returns a status message.
        """
        target = self.find(old_name) if old_name else None
        if target is not None and old_name != name and self.find(name) is not None:
            # Renaming onto another existing entry: merge into that entry.
            self.scripts = [s for s in self.scripts if s.name != old_name]
            target = None
        if target is None:
            target = self.find(name)

        if target is not None:
            renamed = target.name != name
            target.name, target.path = name, path
            self._save()
            details = f"Updated path to {path}"
            if renamed:
                details = f"Renamed from {old_name}; path {path}"
            self.audit.log("UPDATE_SCRIPT_CONFIG", name, "SUCCESS", details)
            return f"Updated script '{name}' in config."

        self.scripts.append(Script(name, path))
        self._save()
        self.audit.log("ADD_SCRIPT_CONFIG", name, "SUCCESS", f"Added with path {path}")
        return f"Added script '{name}' to config."

    def remove(self, name: str) -> str:
        if self.find(name) is None:
            return f"Script '{name}' not found in config."
        self.scripts = [s for s in self.scripts if s.name != name]
        self._save()
        self.audit.log("REMOVE_SCRIPT_CONFIG", name, "SUCCESS", "Removed from config")
        return f"Removed script '{name}' from config."

    def filtered(self, query: str) -> list[Script]:
        q = query.lower()
        if not q:
            return list(self.scripts)
        return [s for s in self.scripts if q in s.name.lower() or q in s.path.lower()]

    def log_run(self, name: str, exit_code: int | None, note: str = "") -> None:
        if note:
            self.audit.log("SCRIPT_RUN", name, "FAILURE", note)
        else:
            result = "SUCCESS" if exit_code == 0 else "FAILURE"
            self.audit.log("SCRIPT_RUN", name, result, f"exit code {exit_code}")

    def delete_config(self) -> None:
        try:
            self.config_file.unlink()
        except OSError:
            pass
