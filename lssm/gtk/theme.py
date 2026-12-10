"""Apply the light / dark / system theme preference to GTK 4.

Without libadwaita, GTK 4 has no notion of a color scheme, only a theme name
plus the ``gtk-application-prefer-dark-theme`` hint, which only works for
themes that ship a ``gtk-dark.css`` (the built-in Adwaita/Default theme does).
So:

* **dark**  - prefer-dark on the session theme; if the theme has no dark
  stylesheet, switch to a sibling theme (``Mint-Y-Orange`` -> ``Mint-Y-Dark-Orange``).
* **light** - no prefer-dark; if the session theme is a dark one, switch to its
  light sibling (``Adwaita-dark`` -> ``Adwaita``).
* **system** - follow the session theme, and additionally honour the desktop's
  ``color-scheme`` setting from the XDG desktop portal (GNOME 42+, KDE, …),
  which GTK 4 ignores on its own.
"""

from __future__ import annotations

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gio, GLib, Gtk  # noqa: E402

from ..prefs import (THEME_DARK, THEME_LIGHT, THEME_SYSTEM, dark_variant,  # noqa: E402
                     has_dark_variant, is_dark_name, light_variant, theme_dirs, theme_exists)

_PORTAL_NAME = "org.freedesktop.portal.Desktop"
_PORTAL_PATH = "/org/freedesktop/portal/desktop"
_PORTAL_IFACE = "org.freedesktop.portal.Settings"
_APPEARANCE = "org.freedesktop.appearance"
_COLOR_SCHEME = "color-scheme"
_PREFER_DARK = 1  # 0 = no preference, 1 = prefer dark, 2 = prefer light


class ThemeManager:
    def __init__(self, settings: Gtk.Settings | None = None) -> None:
        self.settings = settings or Gtk.Settings.get_default()
        self.mode = THEME_SYSTEM
        self.system_prefers_dark = False
        self._applying = False
        self._idle_id = 0
        self._portal: Gio.DBusProxy | None = None
        self._dirs = theme_dirs(GLib.get_user_data_dir(), GLib.get_home_dir(),
                                GLib.get_system_data_dirs())
        # The session theme can change at runtime (xsettings / settings.ini).
        self.settings.connect("notify::gtk-theme-name", self._on_session_changed)
        self._watch_portal()

    # ------------------------------------------------------------------
    def set_mode(self, mode: str) -> None:
        self.mode = mode if mode in (THEME_SYSTEM, THEME_LIGHT, THEME_DARK) else THEME_SYSTEM
        self.apply()

    def apply(self) -> None:
        s = self.settings
        self._applying = True
        try:
            # Drop our own overrides first so we see the session-wide values.
            s.reset_property("gtk-theme-name")
            s.reset_property("gtk-application-prefer-dark-theme")
            session_theme = s.props.gtk_theme_name or "Adwaita"

            def exists(name: str) -> bool:
                return theme_exists(name, self._dirs)

            if self.mode == THEME_LIGHT:
                light = light_variant(session_theme, exists)
                if light:
                    s.props.gtk_theme_name = light
                s.props.gtk_application_prefer_dark_theme = False
            elif self.mode == THEME_DARK:
                if not is_dark_name(session_theme) and not has_dark_variant(session_theme, self._dirs):
                    dark = dark_variant(session_theme, exists)
                    if dark:
                        s.props.gtk_theme_name = dark
                s.props.gtk_application_prefer_dark_theme = True
            elif self.system_prefers_dark:
                s.props.gtk_application_prefer_dark_theme = True
        finally:
            self._applying = False

    # ------------------------------------------------------------------
    def _on_session_changed(self, *_a) -> None:
        if self._applying or self._idle_id:
            return
        self._idle_id = GLib.idle_add(self._reapply)

    def _reapply(self) -> bool:
        self._idle_id = 0
        self.apply()
        return GLib.SOURCE_REMOVE

    # ------------------------------------------------------------------
    # XDG desktop portal: org.freedesktop.appearance color-scheme
    # ------------------------------------------------------------------
    def _watch_portal(self) -> None:
        # Asynchronous, so a missing or slow portal never delays startup
        # (e.g. no session bus when running under sudo).
        Gio.DBusProxy.new_for_bus(
            Gio.BusType.SESSION, Gio.DBusProxyFlags.DO_NOT_LOAD_PROPERTIES, None,
            _PORTAL_NAME, _PORTAL_PATH, _PORTAL_IFACE, None, self._on_proxy_ready, None)

    def _on_proxy_ready(self, _source, result, _data) -> None:
        try:
            self._portal = Gio.DBusProxy.new_for_bus_finish(result)
        except GLib.Error:
            return
        self._portal.connect("g-signal", self._on_portal_signal)
        self._read_color_scheme("ReadOne")

    def _read_color_scheme(self, method: str) -> None:
        self._portal.call(method, GLib.Variant("(ss)", (_APPEARANCE, _COLOR_SCHEME)),
                          Gio.DBusCallFlags.NONE, 2000, None, self._on_color_scheme_read, method)

    def _on_color_scheme_read(self, proxy: Gio.DBusProxy, result, method: str) -> None:
        try:
            value = proxy.call_finish(result).unpack()[0]
        except GLib.Error:
            if method == "ReadOne":  # portal older than v2 only has the deprecated Read
                self._read_color_scheme("Read")
            return
        self._set_system_scheme(value)

    def _on_portal_signal(self, _proxy, _sender, signal: str, params: GLib.Variant) -> None:
        if signal != "SettingChanged":
            return
        namespace, key, value = params.unpack()
        if namespace == _APPEARANCE and key == _COLOR_SCHEME:
            self._set_system_scheme(value)

    def _set_system_scheme(self, value) -> None:
        prefers_dark = isinstance(value, int) and value == _PREFER_DARK
        if prefers_dark != self.system_prefers_dark:
            self.system_prefers_dark = prefers_dark
            if self.mode == THEME_SYSTEM:
                self.apply()
