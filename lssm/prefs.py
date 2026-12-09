"""GUI preferences (``lssm-gui.conf``) and GTK theme-name helpers.

Preferences live in their own ``key=value`` file so the config files shared
with lssm-tui stay untouched.  Everything here is GTK-independent so it can be
unit tested; the GTK side lives in :mod:`lssm.ui.theme`.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from pathlib import Path
from typing import Callable, Iterable

from . import fsutil

THEME_SYSTEM = "system"
THEME_LIGHT = "light"
THEME_DARK = "dark"
THEMES = (THEME_SYSTEM, THEME_LIGHT, THEME_DARK)


@dataclass(frozen=True)
class Preferences:
    theme: str = THEME_SYSTEM

    def with_theme(self, theme: str) -> "Preferences":
        return replace(self, theme=theme if theme in THEMES else THEME_SYSTEM)


def parse_prefs(text: str) -> Preferences:
    prefs = Preferences()
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = (part.strip() for part in line.split("=", 1))
        if key == "theme":
            prefs = prefs.with_theme(value.lower())
    return prefs


def load_prefs(path: Path) -> Preferences:
    try:
        return parse_prefs(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError):
        return Preferences()


def save_prefs(path: Path, prefs: Preferences) -> None:
    fsutil.write_text(path, f"# lssm-gui preferences\ntheme={prefs.theme}\n")


# ----------------------------------------------------------------------
# Theme names
# ----------------------------------------------------------------------
# Themes compiled into GTK 3 itself (no directory on disk).
BUILTIN_THEMES = {"Adwaita", "HighContrast", "HighContrastInverse"}
_DARK_TOKENS = {"dark", "darker", "darkest"}


def theme_dirs(user_data_dir: str, home_dir: str, system_data_dirs: Iterable[str]) -> list[Path]:
    """Theme search path in GTK 3's order."""
    dirs = [Path(user_data_dir) / "themes", Path(home_dir) / ".themes"]
    dirs += [Path(d) / "themes" for d in system_data_dirs]
    return dirs


def _theme_file(name: str, filename: str, dirs: Iterable[Path]) -> bool:
    return any((d / name / "gtk-3.0" / filename).is_file() for d in dirs)


def theme_exists(name: str, dirs: Iterable[Path]) -> bool:
    return name in BUILTIN_THEMES or _theme_file(name, "gtk.css", dirs)


def has_dark_variant(name: str, dirs: Iterable[Path]) -> bool:
    """True if the theme ships ``gtk-dark.css`` (used by *prefer-dark-theme*)."""
    return name == "Adwaita" or _theme_file(name, "gtk-dark.css", dirs)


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
