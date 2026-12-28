"""Toolkit-independent bits shared by the GTK and Qt frontends."""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Callable

from .audit import AuditLog
from .scripts import Script, ScriptStore, invalid_entry_reason, invalid_path_reason
from .services import NOT_FOUND, TRANSITIONAL_STATES, ActionResult, ServiceInfo, past_tense
from .toolkits import install_hint, label

AUTO_REFRESH_SECONDS = 5
FOLLOW_SECONDS = 2

# Colours roughly following the GNOME palette (readable on light and dark themes).
C_SUCCESS = "#2ec27e"
C_ERROR = "#e01b24"
C_WARN = "#e5a50a"
C_ACCENT = "#9141ac"

ACTIVE_COLORS = {"active": C_SUCCESS, "failed": C_ERROR}
UNIT_COLORS = {"enabled": C_SUCCESS, "masked": C_ERROR, NOT_FOUND: C_ERROR, "static": C_WARN,
               "indirect": C_WARN}

GAP = "\u00a0\u00a0"  # between parts of the details; HTML would merge normal spaces

# Text colours for status messages and log highlighting.
STATUS_COLORS = {"success": "#26a269", "warning": "#c88800", "error": "#e01b24"}

TERMINATED_NOTE = "terminated by user"
MAY_RUN_NOTE = "asked to stop, but may still be running as root"

# Keyboard shortcuts: (section title, [(accelerators in GTK syntax, description, action)]).
# The help and the key bindings of both frontends are made from this table; the
# action is a key of the windows' ``act``.
SHORTCUTS = [
    ("General", [
        ("s", "Toggle between Services and Scripts view", "toggle-view"),
        ("f slash <Ctrl>f", "Search (filter by name and description / path)", "search"),
        ("Escape", "Clear the search filter", "escape"),
        ("r F5", "Refresh systemd cache / reload scripts", "refresh"),
        ("d", "Toggle resource columns (CPU / Memory / PID)", "show-resources"),
        ("p", "Focus the view switcher", "focus-switcher"),
        ("c", "Clear config and audit log (asks for confirmation)", "clear-config"),
        ("h question F1 <Ctrl>question", "Keyboard shortcuts", "shortcuts"),
        ("q <Ctrl>q", "Quit", "quit"),
    ]),
    ("Services", [
        ("Return", "Show systemctl status of the selected service", "svc-status"),
        ("<Ctrl>Return", "Start / stop the selected service", "svc-toggle-active"),
        ("<Ctrl>r", "Restart the selected service", "svc-restart"),
        ("<Ctrl>e", "Enable / disable the selected service", "svc-toggle-enabled"),
        ("j", "Show journalctl logs", "svc-logs"),
        ("i", "Show systemctl status", "svc-status"),
        ("a", "Pin the service to the top of the list", "pin"),
        ("x Delete", "Unpin the service", "unpin"),
        ("Menu <Shift>F10", "Context menu", None),
    ]),
    ("Scripts", [
        ("Return", "Run the selected script", "script-run"),
        ("<Shift>Return", "Run the selected script as administrator (sudo)", "script-run-admin"),
        ("a", "Add a script", "script-add"),
        ("x Delete", "Remove the script from config", "script-remove"),
    ]),
]

# Keys the lists handle themselves, so no binding is made for them.
_LIST_KEYS = {"Return", "<Shift>Return", "Menu", "<Shift>F10"}
_SECTION_VIEWS = {"Services": "services", "Scripts": "scripts"}


def _is_accelerator(key: str) -> bool:
    """Has a modifier or is a function key: it works while typing, too."""
    return key.startswith("<") or re.fullmatch(r"F\d+", key) is not None


def accelerators() -> dict[str, list[str]]:
    """The keys of each action that also work while typing."""
    result: dict[str, list[str]] = {}
    for _title, items in SHORTCUTS:
        for keys, _desc, action in items:
            accels = [key for key in keys.split() if _is_accelerator(key) and key not in _LIST_KEYS]
            if accels:
                result.setdefault(action, []).extend(accels)
    return result


def plain_keys() -> list[str]:
    """The keys that work only while the text cursor is not in a text field."""
    return list(dict.fromkeys(key for _title, items in SHORTCUTS for keys, _desc, _action in items
                              for key in keys.split() if not _is_accelerator(key) and key not in _LIST_KEYS))


def plain_key_action(key: str, view: str) -> str | None:
    """The action of one of the :func:`plain_keys` in ``view``; None if it has none there."""
    if key in plain_keys():
        for title, items in SHORTCUTS:
            if _SECTION_VIEWS.get(title, view) == view:
                for keys, _desc, action in items:
                    if key in keys.split():
                        return action
    return None


_KEY_LABELS = {"slash": "/", "question": "?", "Return": "Enter", "KP_Enter": "Enter",
               "Escape": "Esc"}


def accel_label(accels: str) -> str:
    """``"f slash <Ctrl>f"`` -> ``"F, /, Ctrl+F"``."""
    labels = []
    for accel in accels.split():
        mods = ""
        while accel.startswith("<"):
            mod, accel = accel[1:].split(">", 1)
            mods += f"{mod}+"
        key = _KEY_LABELS.get(accel, accel.upper() if len(accel) == 1 else accel)
        labels.append(mods + key)
    return ", ".join(labels)


def shortcuts_text() -> str:
    """The shortcut table as plain text, for ``--help``."""
    return "\n".join(f"{title}:\n" + "\n".join(f"  {accel_label(keys):<18}{desc}" for keys, desc, _action in items)
                     for title, items in SHORTCUTS)


def active_color(active: str) -> str | None:
    """Colour for an ActiveState, or None for 'inactive'-like states."""
    return ACTIVE_COLORS.get(active, C_WARN if active in TRANSITIONAL_STATES else None)


def metric_texts(info: ServiceInfo) -> tuple[str, str, str]:
    """(CPU, memory, PID) as shown for a service; empty when it is not running."""
    if not info.is_running:
        return "", "", ""
    return ("–" if info.cpu is None else f"{info.cpu:.1f} %",
            "–" if info.mem_mb is None else f"{info.mem_mb:.1f} MB",
            str(info.pid) if info.pid else "–")


_LOG_ERROR_RE = re.compile(r"\b(error|failed|failure|fatal|critical|denied|panic)\b", re.I)
_LOG_WARN_RE = re.compile(r"\b(warn|warning|deprecated|timeout|timed out)\b", re.I)


def classify_log_line(line: str) -> str | None:
    """Highlight class of a journal / status line: ``ok``, ``error``, ``warn`` or None."""
    stripped = line.strip()
    if stripped.startswith("Active:"):
        if " active (" in stripped:
            return "ok"
        return "error" if "failed" in stripped else "warn"
    if _LOG_ERROR_RE.search(line):
        return "error"
    if _LOG_WARN_RE.search(line):
        return "warn"
    return None


def exit_code_from_returncode(code: int) -> int:
    """``subprocess`` return code -> shell-style exit code (signals as 128+N)."""
    return 128 - code if code < 0 else code


def toolkit_change_message(selected: str, running: str, available: bool) -> tuple[str, str]:
    """Status text and kind after the Toolkit setting changed to ``selected``."""
    if selected == running:
        return f"Toolkit set back to {label(running)}; nothing changes.", "info"
    if not available:
        return (f"{label(selected)} is not installed ({install_hint(selected)}); "
                f"{label(running)} stays in use until it is.", "warning")
    return (f"Toolkit set to {label(selected)}. Choose Restart Application in the main menu "
            "to switch.", "info")


# ---------------------------------------------------------------------------
# Messages shared by both frontends.  Each returns (text, kind); kind is one
# of "info", "success", "warning" or "error".
# ---------------------------------------------------------------------------

def script_result_banner(code: int | None, note: str = "") -> tuple[str, str]:
    """Result banner of the run window once a script has finished (never "success")."""
    if note == TERMINATED_NOTE:
        return "Script was terminated.", "warning"
    if note:
        return f"Error: {note}", "error"
    if code == 0:
        return "Script finished (exit 0).", "info"
    return f"Script exited with code {code}.", "warning"


def script_result_status(name: str, code: int | None, note: str = "") -> tuple[str, str]:
    """Main window status after the script ``name`` has finished."""
    if note == TERMINATED_NOTE:
        return f"Script '{name}' was terminated.", "warning"
    if note:
        return f"Error: script '{name}': {note}", "error"
    if code == 0:
        return f"Success: script '{name}' finished (exit 0).", "success"
    return f"Script '{name}' exited with code {code}.", "warning"


# Service actions that ask before they run.
CONFIRMED_SERVICE_ACTIONS = ("stop", "disable")


def service_action_question(action: str, name: str, esc: Callable[[str], str]) -> tuple[str, str, str]:
    """(title, body markup, accept label) asking before ``action`` on ``name``.

    ``esc`` escapes text for the toolkit's markup.
    """
    what = "stop the service" if action == "stop" else "disable start at boot for"
    return (f"{action.capitalize()} “{name}”?",
            f"Are you sure you want to {what} <b>{esc(name)}</b>?",
            f"_{action.capitalize()}")


def service_action_cancelled(action: str, name: str) -> str:
    """Status after the confirmation for ``action`` was declined."""
    return f"Action cancelled: '{action}' on '{name}'."


def pin_result(name: str, changed: bool) -> tuple[str, str]:
    """Status after pinning ``name``."""
    return (f"'{name}' pinned to top.", "success") if changed else (f"'{name}' is already pinned.", "info")


def unpin_result(name: str, changed: bool) -> tuple[str, str]:
    """Status after unpinning ``name``."""
    return f"'{name}' unpinned." if changed else f"'{name}' is not pinned.", "info"


def service_action_running(action: str, name: str) -> str:
    return f"Running systemctl {action} {name}…"


def service_action_result(action: str, name: str, result: ActionResult | None,
                          error: BaseException | None) -> tuple[str, str]:
    """Status after ``systemctl action name``; ``error`` if it raised instead."""
    if error is not None or result is None:
        return f"Error: Failed to {action} '{name}': {error}", "error"
    if result.ok:
        return f"Success: '{name}' {past_tense(action)}.", "success"
    if result.cancelled:
        return f"Action cancelled: '{action}' on '{name}' ({result.message}).", "warning"
    return f"Error: Failed to {action} '{name}': {result.message}", "error"


# ---------------------------------------------------------------------------
# Notes and counts shown in the status bar
# ---------------------------------------------------------------------------

def audit_note(audit: AuditLog) -> tuple[str, str]:
    """(text, tooltip) for the status bar when actions are not all logged, else empty."""
    if not audit.enabled:
        return "audit log off", "Started with --no-log: actions are not written to the audit log"
    if audit.error is not None:
        return "audit log incomplete", f"Some actions could not be logged: {audit.error}"
    return "", ""


def _filter_suffix(query: str) -> str:
    return f" · filter “{query}”" if query else ""


def services_count_text(shown: int, pinned: int, query: str = "") -> str:
    """``shown`` visible services, ``pinned`` of them pinned."""
    return f"{shown} services · {pinned} pinned{_filter_suffix(query)}"


def services_empty_text(query: str) -> tuple[str, str]:
    """(title, subtitle) shown instead of an empty services list."""
    if query:
        return "No Matching Services", "No service name or description matches the search filter."
    return "No Services", "systemd returned no services. Refresh (r) to try again."


def scripts_count_text(shown: int, total: int, query: str = "") -> str:
    return f"{shown} of {total} scripts{_filter_suffix(query)}"


def scripts_empty_text(total: int, config_file: Path) -> tuple[str, str]:
    """(title, subtitle) shown instead of an empty scripts list; ``total`` scripts are registered."""
    if total:
        return "No Matching Scripts", "No script name or path matches the search filter."
    return ("No Scripts Yet", "Register shell scripts to run them with one click.\n"
                              f"They are stored in {config_file}")


# ---------------------------------------------------------------------------
# Add / edit script dialog
# ---------------------------------------------------------------------------

def script_edit_hints(store: ScriptStore, original: Script | None, name: str, path: str,
                      typed_path: str, esc: Callable[[str], str]) -> tuple[bool, list[str]]:
    """Whether the dialog may save ``name``/``path``, and the notes to show under it.

    ``path`` is the normalized form of ``typed_path``.  The notes are markup
    lines; ``esc`` escapes text for the toolkit's markup.
    """
    ok = bool(name and path)
    notes: list[str] = []
    reason = invalid_entry_reason(name, path)
    if reason:
        notes.append(f"⚠ {esc(reason)}")
        ok = False
    existing = store.find(name) if name else None
    if existing and (original is None or existing.name != original.name):
        notes.append(f"A script named “{esc(name)}” exists — its path will be replaced.")
    if path and invalid_path_reason(path) is None:
        if not os.path.isfile(path):
            notes.append(f"⚠ File does not exist: <tt>{esc(path)}</tt>")
        elif path != typed_path:
            notes.append(f"Resolved to <tt>{esc(path)}</tt>")
    return ok, notes
