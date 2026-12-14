"""Apply the light / dark / system theme preference to Qt, plus desktop integration.

* **light** / **dark** - the Fusion style with an explicit light or dark
  palette, which looks the same on every desktop and Qt platform plugin.
* **system** - the platform's own style and palette.  When the desktop asks
  for a dark appearance but Qt still hands us a light palette (common on GTK
  desktops without a Qt platform theme), the dark palette is applied on top.

The desktop's dark preference comes from Qt itself (``QStyleHints.colorScheme``,
Qt 6.5+) or, failing that, from the GTK desktop settings read with
``gsettings`` (a separate process, so GTK is never loaded here).
"""

from __future__ import annotations

import shutil
import subprocess

from ..prefs import THEME_DARK, THEME_SYSTEM, THEMES, is_dark_name
from .compat import QtCore, QtGui, QtWidgets, Qt

# gsettings schemas that hold the desktop's GTK / icon theme, most specific first.
_INTERFACE_SCHEMAS = ("org.cinnamon.desktop.interface", "org.gnome.desktop.interface",
                      "org.mate.interface")


def _gsettings(schema: str, key: str) -> str | None:
    if not shutil.which("gsettings"):
        return None
    try:
        proc = subprocess.run(["gsettings", "get", schema, key], capture_output=True,
                              text=True, timeout=1.5, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    return proc.stdout.strip().strip("'\"") or None


def desktop_setting(key: str) -> str | None:
    """First value of ``key`` among the known desktop interface schemas."""
    for schema in _INTERFACE_SCHEMAS:
        value = _gsettings(schema, key)
        if value:
            return value
    return None


def install_icon_theme() -> None:
    """Use the desktop's icon theme when Qt has none (no Qt platform theme installed)."""
    if QtGui.QIcon.themeName() not in ("", "hicolor"):
        return
    name = desktop_setting("icon-theme")
    if name:
        QtGui.QIcon.setThemeName(name)
    elif not QtGui.QIcon.themeName():
        QtGui.QIcon.setThemeName("Adwaita")


def icon(names: str | tuple[str, ...], fallback=None) -> QtGui.QIcon:
    """Theme icon by freedesktop name (``-symbolic`` variants tried too), else a style icon."""
    for name in ((names,) if isinstance(names, str) else names):
        for candidate in (name, f"{name}-symbolic"):
            ic = QtGui.QIcon.fromTheme(candidate)
            if not ic.isNull():
                return ic
    if fallback is not None:
        return QtWidgets.QApplication.style().standardIcon(fallback)
    return QtGui.QIcon()


def pin_icon(color: str) -> QtGui.QIcon:
    """``view-pin`` from the icon theme, else a drawn push-pin (themes often ship it as SVG only)."""
    themed = icon(("view-pin", "pin"))
    if not themed.isNull():
        return themed
    result = QtGui.QIcon()
    for size in (16, 24, 32):
        pixmap = QtGui.QPixmap(size, size)
        pixmap.fill(Qt.GlobalColor.transparent)
        p = QtGui.QPainter(pixmap)
        p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
        p.scale(size / 16, size / 16)
        p.translate(8, 8)
        p.rotate(35)
        pen = QtGui.QPen(QtGui.QColor(color), 1.4)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        p.setPen(pen)
        p.drawLine(QtCore.QPointF(0, 1), QtCore.QPointF(0, 7))           # needle
        p.setBrush(QtGui.QColor(color))
        p.drawRoundedRect(QtCore.QRectF(-4, -1.5, 8, 2.5), 1, 1)          # collar
        p.drawRoundedRect(QtCore.QRectF(-2.5, -7, 5, 6), 1.5, 1.5)        # head
        p.end()
        result.addPixmap(pixmap)
    return result


def _palette(colors: dict, disabled: dict) -> QtGui.QPalette:
    palette = QtGui.QPalette()
    role = QtGui.QPalette.ColorRole
    for name, value in colors.items():
        palette.setColor(getattr(role, name), QtGui.QColor(value))
    for name, value in disabled.items():
        palette.setColor(QtGui.QPalette.ColorGroup.Disabled, getattr(role, name), QtGui.QColor(value))
    return palette


def light_palette() -> QtGui.QPalette:
    return _palette(
        dict(Window="#efefef", WindowText="#000000", Base="#ffffff", AlternateBase="#f7f7f7",
             ToolTipBase="#ffffdc", ToolTipText="#000000", PlaceholderText="#808080",
             Text="#000000", Button="#efefef", ButtonText="#000000", BrightText="#ffffff",
             Light="#ffffff", Midlight="#cacaca", Mid="#b8b8b8", Dark="#9f9f9f", Shadow="#767676",
             Highlight="#308cc6", HighlightedText="#ffffff", Link="#0000ff", LinkVisited="#ff00ff"),
        dict(WindowText="#bebebe", Text="#bebebe", ButtonText="#bebebe",
             Highlight="#919191", HighlightedText="#ffffff"))


def dark_palette() -> QtGui.QPalette:
    return _palette(
        dict(Window="#353535", WindowText="#ffffff", Base="#2a2a2a", AlternateBase="#424242",
             ToolTipBase="#353535", ToolTipText="#ffffff", PlaceholderText="#8a8a8a",
             Text="#ffffff", Button="#353535", ButtonText="#ffffff", BrightText="#ff5555",
             Light="#505050", Midlight="#404040", Mid="#2c2c2c", Dark="#202020", Shadow="#141414",
             Highlight="#2a82da", HighlightedText="#ffffff", Link="#56a8f5", LinkVisited="#c58af9"),
        dict(WindowText="#7f7f7f", Text="#7f7f7f", ButtonText="#7f7f7f",
             Highlight="#505050", HighlightedText="#bebebe"))


def is_dark(palette: QtGui.QPalette) -> bool:
    return palette.color(QtGui.QPalette.ColorRole.Window).lightness() < 128


class ThemeManager(QtCore.QObject):
    def __init__(self, app: QtWidgets.QApplication) -> None:
        super().__init__(app)
        self.app = app
        self.mode = THEME_SYSTEM
        style = app.style()
        self._system_style = style.name() if hasattr(style, "name") else style.objectName()
        self._system_palette = QtGui.QPalette(app.palette())
        self._palette_stale = False  # the desktop scheme changed since it was sampled
        self._desktop_dark: bool | None = None  # gsettings answer, read lazily once
        hints = app.styleHints()
        if hasattr(hints, "colorSchemeChanged"):  # Qt 6.5+
            hints.colorSchemeChanged.connect(lambda *_: self._on_scheme_changed())

    # ------------------------------------------------------------------
    def set_mode(self, mode: str) -> None:
        self.mode = mode if mode in THEMES else THEME_SYSTEM
        self.apply()

    def apply(self) -> None:
        if self.mode == THEME_SYSTEM:
            if self._system_style:
                self.app.setStyle(self._system_style)
            if self._palette_stale:
                # Sample the platform palette again, with the native style back in place.
                self._palette_stale = False
                self.app.setPalette(QtGui.QPalette())
                self._system_palette = QtGui.QPalette(self.app.palette())
            palette = QtGui.QPalette(self._system_palette)
            if self.system_prefers_dark() and not is_dark(palette):
                self.app.setStyle("Fusion")  # native styles may ignore a custom palette
                palette = dark_palette()
            self.app.setPalette(palette)
        else:
            self.app.setStyle("Fusion")
            self.app.setPalette(dark_palette() if self.mode == THEME_DARK else light_palette())

    # ------------------------------------------------------------------
    def system_prefers_dark(self) -> bool:
        hints = self.app.styleHints()
        if hasattr(hints, "colorScheme"):
            scheme = hints.colorScheme()
            if scheme == Qt.ColorScheme.Dark:
                return True
            if scheme == Qt.ColorScheme.Light:
                return False
        if self._desktop_dark is None:
            scheme = desktop_setting("color-scheme") or ""
            theme = desktop_setting("gtk-theme") or ""
            self._desktop_dark = scheme == "prefer-dark" or is_dark_name(theme)
        return self._desktop_dark

    def _on_scheme_changed(self) -> None:
        # The platform palette may have changed with the scheme.  Re-sample it
        # when the system theme is (next) applied: doing it now in Light/Dark
        # mode would flash the system colours.
        self._palette_stale = True
        if self.mode == THEME_SYSTEM:
            self.apply()
