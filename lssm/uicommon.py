"""Toolkit-independent bits shared by the GTK and Qt frontends."""

from __future__ import annotations

import re

from .services import TRANSITIONAL_STATES
from .toolkits import INSTALL_HINTS, label

AUTO_REFRESH_SECONDS = 5
FOLLOW_SECONDS = 2

# Colours roughly following the GNOME palette (readable on light and dark themes).
C_SUCCESS = "#2ec27e"
C_ERROR = "#e01b24"
C_WARN = "#e5a50a"
C_ACCENT = "#9141ac"

ACTIVE_COLORS = {"active": C_SUCCESS, "failed": C_ERROR}
UNIT_COLORS = {"enabled": C_SUCCESS, "masked": C_ERROR, "static": C_WARN, "indirect": C_WARN}

# Text colours for status messages and log highlighting.
STATUS_COLORS = {"success": "#26a269", "warning": "#c88800", "error": "#e01b24"}

TERMINATED_NOTE = "terminated by user"

# Keyboard shortcuts: (section title, [(accelerators in GTK syntax, description)]).
# The Qt frontend turns the accelerators into readable labels with accel_label().
SHORTCUTS = [
    ("General", [
        ("s", "Toggle between Services and Scripts view"),
        ("f slash <Ctrl>f", "Search (filter by name and description / path)"),
        ("Escape", "Clear the search filter"),
        ("r F5", "Refresh systemd cache / reload scripts"),
        ("d", "Toggle resource columns (CPU / Memory / PID)"),
        ("p", "Focus the view switcher"),
        ("c", "Clear config and audit log (asks for confirmation)"),
        ("h question F1 <Ctrl>question", "Keyboard shortcuts"),
        ("q <Ctrl>q", "Quit"),
    ]),
    ("Services", [
        ("Return", "Show systemctl status of the selected service"),
        ("<Ctrl>Return", "Start / stop the selected service"),
        ("<Ctrl>r", "Restart the selected service"),
        ("<Ctrl>e", "Enable / disable the selected service"),
        ("j", "Show journalctl logs"),
        ("i", "Show systemctl status"),
        ("a", "Pin the service to the top of the list"),
        ("x Delete", "Unpin the service"),
        ("Menu <Shift>F10", "Context menu"),
    ]),
    ("Scripts", [
        ("Return", "Run the selected script"),
        ("<Shift>Return", "Run the selected script as administrator (sudo)"),
        ("a", "Add a script"),
        ("x Delete", "Remove the script from config"),
    ]),
]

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


def active_color(active: str) -> str | None:
    """Colour for an ActiveState, or None for 'inactive'-like states."""
    return ACTIVE_COLORS.get(active, C_WARN if active in TRANSITIONAL_STATES else None)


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
        return (f"{label(selected)} is not installed ({INSTALL_HINTS[selected]}); "
                f"{label(running)} stays in use until it is.", "warning")
    return f"Toolkit set to {label(selected)}. Restart the application to switch.", "info"
