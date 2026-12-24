"""User scripts stored as ``name=path`` lines (``name:path`` also accepted).

Mirrors ``source.d/09_scripts.sh`` of lssm-tui.
"""

from __future__ import annotations

import os
import shutil
import signal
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
    """Expand a leading ``~`` to the real user's home and resolve like ``realpath -m``.

    Relative paths are taken relative to ``home``, not to the working
    directory, which is arbitrary when the app is started from a menu.
    """
    path = path.strip()
    if path == "~" or path.startswith("~/"):
        path = str(home) + path[1:]
    elif path and not os.path.isabs(path):
        path = os.path.join(str(home), path)
    try:
        return os.path.realpath(path)
    except (OSError, ValueError):
        return path


def terminate_process_group(pid: int) -> bool:
    """SIGTERM a script started as a session leader, with its process group.

    Falls back to the process alone; returns False if it could not be
    signalled at all (e.g. ``sudo`` running as root: EPERM).
    """
    try:
        os.killpg(pid, signal.SIGTERM)
        return True
    except OSError:
        try:
            os.kill(pid, signal.SIGTERM)
            return True
        except OSError:
            return False


class ElevationError(RuntimeError):
    """The script cannot be run as administrator (e.g. ``sudo`` is missing)."""


def build_run_argv(path: str, as_admin: bool = False, *,
                   euid: int | None = None, which=shutil.which) -> list[str]:
    """Command line that runs the script at ``path`` with bash.

    With ``as_admin`` the script runs through ``sudo``, which asks for the
    password in the terminal.  When the app already runs as root, sudo is
    not needed and the script runs directly.
    """
    bash = which("bash") or "/bin/bash"
    if not as_admin:
        return [bash, path]
    if euid is None:
        euid = os.geteuid()
    if euid == 0:
        return [bash, path]
    sudo = which("sudo")
    if not sudo:
        raise ElevationError("sudo is not installed")
    return [sudo, "--", bash, path]


def parse_scripts(text: str) -> list[Script]:
    """Parse ``name=path`` lines; a repeated name keeps its first entry only."""
    scripts: list[Script] = []
    seen: set[str] = set()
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
        if name and path and name not in seen:
            seen.add(name)
            scripts.append(Script(name, path))
    return scripts


def _breaks_line(text: str) -> bool:
    """True if ``text`` holds a character that ``str.splitlines`` splits on."""
    return len(f"x{text}x".splitlines()) != 1


def _has_control_chars(text: str) -> bool:
    return _breaks_line(text) or any(ord(ch) < 0x20 or ord(ch) == 0x7f for ch in text)


def invalid_name_reason(name: str) -> str | None:
    """Why ``name`` cannot be stored as a ``name=path`` line, or None if it can."""
    if "=" in name:
        return "The name must not contain \u201c=\u201d."
    if name.startswith("#"):
        return "The name must not start with \u201c#\u201d (it would be read as a comment)."
    if _has_control_chars(name):
        return "The name must not contain line breaks, tabs or other control characters."
    return None


def invalid_path_reason(path: str) -> str | None:
    """Why ``path`` cannot be stored in ``scripts.conf``, or None if it can."""
    if _breaks_line(path):  # each entry is one line of scripts.conf
        return "The path must not contain line breaks."
    return None


def invalid_entry_reason(name: str, path: str) -> str | None:
    """First reason the ``name``/``path`` pair cannot be saved, or None."""
    return invalid_name_reason(name) or invalid_path_reason(path)


class ScriptStore:
    def __init__(self, config_file: Path, audit: AuditLog) -> None:
        self.config_file = config_file
        self.audit = audit
        self.scripts: list[Script] = []

    def load(self, strict: bool = False) -> None:
        """Read the config file.

        A file that cannot be read counts as empty, unless ``strict``: then
        only a missing one does.  Use that before saving, or the scripts in an
        unreadable file would be overwritten.
        """
        try:
            text = self.config_file.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            if strict and not isinstance(exc, FileNotFoundError):
                raise
            text = ""
        self.scripts = parse_scripts(text)

    def _save(self, scripts: list[Script]) -> None:
        """Write ``scripts``, then use them; a failed write raises and changes nothing."""
        fsutil.write_text(self.config_file, "".join(f"{s.name}={s.path}\n" for s in scripts))
        self.scripts = scripts

    def find(self, name: str) -> Script | None:
        return next((s for s in self.scripts if s.name == name), None)

    def add_or_update(self, name: str, path: str, old_name: str | None = None) -> str:
        """Add a script, or update an existing entry.

        ``old_name`` (when editing) allows renaming an entry in place.
        Returns a status message.
        """
        self.load(strict=True)  # lssm-tui may have changed the file
        names = {s.name for s in self.scripts}
        # The entry to replace.  Renaming onto another existing entry merges into that one.
        replaced = old_name if old_name in names and name not in names else name
        if replaced in names:
            self._save([Script(name, path) if s.name == replaced else s
                        for s in self.scripts if s.name in (replaced, name) or s.name != old_name])
            details = f"Updated path to {path}"
            if replaced != name:
                details = f"Renamed from {old_name}; path {path}"
            self.audit.log("UPDATE_SCRIPT_CONFIG", name, "SUCCESS", details)
            return f"Updated script '{name}' in config."

        self._save([*self.scripts, Script(name, path)])
        self.audit.log("ADD_SCRIPT_CONFIG", name, "SUCCESS", f"Added with path {path}")
        return f"Added script '{name}' to config."

    def remove(self, name: str) -> str:
        self.load(strict=True)
        if self.find(name) is None:
            return f"Script '{name}' not found in config."
        self._save([s for s in self.scripts if s.name != name])
        self.audit.log("REMOVE_SCRIPT_CONFIG", name, "SUCCESS", "Removed from config")
        return f"Removed script '{name}' from config."

    def filtered(self, query: str) -> list[Script]:
        q = query.lower()
        if not q:
            return list(self.scripts)
        return [s for s in self.scripts if q in s.name.lower() or q in s.path.lower()]

    def log_run(self, name: str, exit_code: int | None, note: str = "",
                as_admin: bool = False) -> None:
        suffix = " (as root via sudo)" if as_admin else ""
        if note:
            self.audit.log("SCRIPT_RUN", name, "FAILURE", note + suffix)
        else:
            result = "SUCCESS" if exit_code == 0 else "FAILURE"
            self.audit.log("SCRIPT_RUN", name, result, f"exit code {exit_code}{suffix}")

    def delete_config(self) -> None:
        try:
            self.config_file.unlink()
        except OSError:
            pass
