"""User scripts stored as ``name=path`` lines (``name:path`` also accepted).

Mirrors ``source.d/09_scripts.sh`` of lssm-tui.
"""

from __future__ import annotations

import os
import shutil
import signal
import time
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


def expand_home(path: str, home: Path) -> str:
    """``path`` with a leading ``~`` replaced by ``home``, the real user's (``$HOME`` is root's under ``sudo``)."""
    return str(home) + path[1:] if path == "~" or path.startswith("~/") else path


def absolute_path(path: str, home: Path) -> str:
    """``path`` with a leading ``~`` expanded, and taken relative to ``home`` if it is relative.

    The working directory is not used: it is arbitrary when the app is started from a menu.
    """
    return os.path.join(str(home), expand_home(path, home))  # an absolute path stays as it is


def normalize_path(path: str, home: Path) -> str:
    """:func:`absolute_path`, resolved like ``realpath -m``."""
    path = absolute_path(path.strip(), home)
    try:
        return os.path.realpath(path)
    except (OSError, ValueError):
        return path


# How long a script may take to clean up after SIGTERM before it is killed.
KILL_SECONDS = 5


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


def wait_for_exit(pid: int, seconds: float) -> bool:
    """Whether our child process ``pid`` ends within ``seconds``; it is left to be reaped."""
    end = time.monotonic() + seconds
    while True:
        try:
            if os.waitid(os.P_PID, pid, os.WEXITED | os.WNOHANG | os.WNOWAIT) is not None:
                return True
        except ChildProcessError:  # already reaped
            return True
        if time.monotonic() >= end:
            return False
        time.sleep(0.05)


def kill_if_still_running(pid: int) -> None:
    """SIGKILL the process group of ``pid`` if it does not end within ``KILL_SECONDS``."""
    if not wait_for_exit(pid, KILL_SECONDS):
        try:
            os.killpg(pid, signal.SIGKILL)
        except OSError:
            pass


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


def _parse_line(line: str) -> Script | None:
    """The entry on a line of the config file; None for a comment or anything else."""
    line = fsutil.displayed(line).strip()
    if line.startswith("#"):
        return None
    # "=" wins over an earlier ":", as in lssm-tui.
    name, _sep, path = line.partition("=" if "=" in line else ":")
    name, path = name.strip(), path.strip()
    return Script(name, path) if name and path else None


def parse_scripts(text: str) -> list[Script]:
    """Parse ``name=path`` lines; a repeated name keeps its first entry only."""
    scripts: dict[str, Script] = {}
    for script in map(_parse_line, text.splitlines()):
        if script is not None:
            scripts.setdefault(script.name, script)
    return list(scripts.values())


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
    try:
        path.encode()
    except UnicodeEncodeError:  # e.g. a Latin-2 file name: it would be read back wrong
        return "The path must be valid UTF-8."
    return None


def invalid_entry_reason(name: str, path: str) -> str | None:
    """First reason the ``name``/``path`` pair cannot be saved, or None."""
    return invalid_name_reason(name) or invalid_path_reason(path)


class ScriptStore:
    def __init__(self, config_file: Path, audit: AuditLog, home: Path) -> None:
        self.config_file = config_file
        self.audit = audit
        self.home = home
        self.scripts: list[Script] = []

    def load(self) -> None:
        self.scripts = [Script(s.name, absolute_path(s.path, self.home))
                        for s in parse_scripts(fsutil.read_config(self.config_file))]

    def find(self, name: str) -> Script | None:
        return next((s for s in self.scripts if s.name == name), None)

    # Changes edit the lines of the file as it is now: lssm-tui may have
    # changed it, and it may hold comments.  A failed write changes nothing.

    def add_or_update(self, name: str, path: str, old_name: str | None = None) -> str:
        """Add a script, or update an existing entry.

        ``old_name`` (when editing) allows renaming an entry in place.
        Returns a status message.
        """
        entries = [(line, _parse_line(line)) for line in fsutil.read_config_lines(self.config_file)]
        names = {entry.name for _line, entry in entries if entry is not None}
        # The entry to replace.  Renaming onto another existing entry merges into that one.
        replaced = old_name if old_name in names and name not in names else name
        new_line = f"{name}={path}"
        lines: list[str] = []
        for line, entry in entries:
            if entry is None or entry.name not in (name, old_name):
                lines.append(line)
            elif entry.name == replaced and new_line not in lines:  # the first one counts
                lines.append(new_line)
        if replaced not in names:
            lines.append(new_line)
        fsutil.write_lines(self.config_file, lines)
        self.load()

        if replaced in names:
            details = f"Updated path to {path}"
            if replaced != name:
                details = f"Renamed from {old_name}; path {path}"
            self.audit.log("UPDATE_SCRIPT_CONFIG", name, "SUCCESS", details)
            return f"Updated script '{name}' in config."

        self.audit.log("ADD_SCRIPT_CONFIG", name, "SUCCESS", f"Added with path {path}")
        return f"Added script '{name}' to config."

    def remove(self, name: str) -> str:
        entries = [(line, _parse_line(line)) for line in fsutil.read_config_lines(self.config_file)]
        kept = [line for line, entry in entries if entry is None or entry.name != name]
        if len(kept) == len(entries):
            self.load()
            return f"Script '{name}' not found in config."
        fsutil.write_lines(self.config_file, kept)
        self.load()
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
        self.config_file.unlink(missing_ok=True)
