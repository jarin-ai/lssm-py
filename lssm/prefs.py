"""GUI settings (``lssm-gui.conf``) and GTK theme-name helpers.

Settings live in their own ``key=value`` file next to ``services.conf`` and
``scripts.conf``, so the files shared with lssm-tui stay untouched.
Everything here is GTK-independent so it can be unit tested; the GTK side
lives in :mod:`lssm.gtk.theme`.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, fields, replace
from pathlib import Path
from typing import Callable, Iterable

from . import fsutil
from .toolkits import TOOLKIT_GTK, TOOLKITS

PREFS_FILENAME = "lssm-gui.conf"

THEME_SYSTEM = "system"
THEME_LIGHT = "light"
THEME_DARK = "dark"
THEMES = (THEME_SYSTEM, THEME_LIGHT, THEME_DARK)

JOURNAL_LINES_RANGE = (10, 10000)  # Follow reloads and highlights them all every 2 seconds
WINDOW_SIZE_RANGE = (320, 16384)

_TRUE = {"1", "true", "yes", "on"}
_FALSE = {"0", "false", "no", "off"}


@dataclass(frozen=True)
class Preferences:
    toolkit: str = TOOLKIT_GTK  # read once at startup; a change applies after a restart
    theme: str = THEME_SYSTEM
    show_resources: bool = True
    auto_refresh: bool = False
    journal_lines: int = 30
    window_width: int = 1040
    window_height: int = 680
    window_maximized: bool = False

    def normalized(self) -> "Preferences":
        """Copy with out-of-range values replaced by defaults or clamped."""
        default = Preferences()

        def clamp(value: int, bounds: tuple[int, int]) -> int:
            return max(bounds[0], min(bounds[1], value))

        return replace(
            self,
            toolkit=self.toolkit if self.toolkit in TOOLKITS else default.toolkit,
            theme=self.theme if self.theme in THEMES else default.theme,
            journal_lines=clamp(self.journal_lines, JOURNAL_LINES_RANGE),
            window_width=clamp(self.window_width, WINDOW_SIZE_RANGE),
            window_height=clamp(self.window_height, WINDOW_SIZE_RANGE),
        )


_TYPES = {f.name: f.type for f in fields(Preferences)}


def _convert(kind: str, raw: str):
    """Parse ``raw`` as ``kind`` (field annotation string); None if invalid."""
    if kind == "bool":
        low = raw.lower()
        return True if low in _TRUE else False if low in _FALSE else None
    if kind == "int":
        try:
            return int(raw)
        except ValueError:
            return None
    return raw.lower()


def parse_prefs(text: str) -> Preferences:
    values: dict[str, object] = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, raw = line.split("=", 1)
        key, raw = key.strip(), raw.split("#", 1)[0].strip()  # allow trailing comments
        if key in _TYPES:
            value = _convert(_TYPES[key], raw)
            if value is not None:
                values[key] = value
    return Preferences(**values).normalized()


def format_prefs(prefs: Preferences) -> str:
    lines = ["# lssm-gui settings (written by the application)"]
    for key, value in asdict(prefs).items():
        if isinstance(value, bool):
            value = "true" if value else "false"
        lines.append(f"{key}={value}")
    return "\n".join(lines) + "\n"


def load_prefs(path: Path, default: Preferences = Preferences()) -> Preferences:
    """The settings saved in ``path``, or ``default`` if it cannot be read."""
    try:
        return parse_prefs(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError):
        return default


def save_prefs(path: Path, prefs: Preferences) -> None:
    fsutil.write_text(path, format_prefs(prefs))


class PrefsStore:
    """Current settings plus write-through persistence."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.prefs = load_prefs(path)
        self._unsaved: dict[str, object] = {}  # changes that could not be written yet

    def update(self, **changes) -> str | None:
        """Apply and save ``changes``; returns an error message if saving failed.

        Changes that could not be saved are tried again with the next update.
        """
        new = replace(self.prefs, **changes).normalized()
        if new == self.prefs and not self._unsaved:
            return None
        changes = {**self._unsaved, **changes}
        self.prefs = new
        # Another window may have saved other settings meanwhile: change only these in the file.
        saved = replace(load_prefs(self.path, default=new), **changes).normalized()
        try:
            save_prefs(self.path, saved)
        except OSError as exc:
            self._unsaved = changes
            return f"cannot save settings to {self.path}: {exc}"
        self._unsaved = {}
        return None


# ----------------------------------------------------------------------
# Theme names
# ----------------------------------------------------------------------
# Themes compiled into GTK 4 itself (no directory on disk).  "Default" is the
# GTK >= 4.10 name of the built-in theme; a "-dark" suffix selects its dark variant.
BUILTIN_THEMES = {"Adwaita", "Adwaita-dark", "Default", "Default-dark",
                  "HighContrast", "HighContrastInverse"}
_DARK_TOKENS = {"dark", "darker", "darkest"}


def theme_dirs(user_data_dir: str, home_dir: str, system_data_dirs: Iterable[str]) -> list[Path]:
    """Theme search path in GTK 4's order."""
    dirs = [Path(user_data_dir) / "themes", Path(home_dir) / ".themes"]
    dirs += [Path(d) / "themes" for d in system_data_dirs]
    return dirs


def _theme_file(name: str, filename: str, dirs: Iterable[Path]) -> bool:
    return any((d / name / "gtk-4.0" / filename).is_file() for d in dirs)


def theme_exists(name: str, dirs: Iterable[Path]) -> bool:
    return name in BUILTIN_THEMES or _theme_file(name, "gtk.css", dirs)


def has_dark_variant(name: str, dirs: Iterable[Path]) -> bool:
    """True if the theme ships ``gtk-dark.css`` (used by *prefer-dark-theme*)."""
    return name in ("Adwaita", "Default") or _theme_file(name, "gtk-dark.css", dirs)


def is_dark_name(name: str) -> bool:
    return any(token.lower() in _DARK_TOKENS for token in name.split("-"))


def light_variant(name: str, exists: Callable[[str], bool]) -> str | None:
    """``Mint-Y-Dark-Orange`` -> ``Mint-Y-Orange``, ``Adwaita-dark`` -> ``Adwaita``."""
    if not is_dark_name(name):
        return None
    tokens = [t for t in name.split("-") if t.lower() not in _DARK_TOKENS]
    candidate = "-".join(tokens)
    return candidate if candidate and candidate != name and exists(candidate) else None


def dark_variant(name: str, exists: Callable[[str], bool]) -> str | None:
    """``Mint-Y-Orange`` -> ``Mint-Y-Dark-Orange``, ``Yaru-blue`` -> ``Yaru-blue-dark``."""
    if is_dark_name(name):
        return None
    tokens = name.split("-")
    # Appending is the most common convention; then try inserting right to left.
    positions = [len(tokens)] + list(range(len(tokens) - 1, 0, -1))
    for pos in positions:
        for word in ("dark", "Dark"):
            candidate = "-".join(tokens[:pos] + [word] + tokens[pos:])
            if exists(candidate):
                return candidate
    return None
