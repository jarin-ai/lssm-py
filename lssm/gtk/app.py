"""Gtk.Application: global actions, accelerators, styling, shortcuts and about windows."""

from __future__ import annotations

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
from xml.sax.saxutils import escape  # noqa: E402

from gi.repository import Gdk, Gio, GLib, Gtk  # noqa: E402

from .. import APP_ID, APP_NAME, __version__  # noqa: E402
from ..config import Options  # noqa: E402
from ..prefs import THEMES, PrefsStore  # noqa: E402
from ..toolkits import TOOLKIT_GTK, TOOLKITS, is_available, request_restart  # noqa: E402
from ..uicommon import C_SUCCESS, SHORTCUTS, STATUS_COLORS, accelerators, toolkit_change_message  # noqa: E402
from .dialogs import connect_window_closed  # noqa: E402
from .theme import ThemeManager  # noqa: E402
from .window import MainWindow  # noqa: E402

CSS = (f"""
.details {{ padding: 8px 14px; }}
.details-title {{ font-size: 1.05em; }}
.statusbar {{ padding: 4px 10px; }}
.status-success {{ color: {STATUS_COLORS["success"]}; }}
.status-warning {{ color: {STATUS_COLORS["warning"]}; }}
.status-error {{ color: {STATUS_COLORS["error"]}; font-weight: bold; }}
.empty-title {{ font-size: 1.5em; font-weight: bold; }}
.empty-state {{ margin: 24px; }}
.running-indicator {{ color: {C_SUCCESS}; font-weight: bold; }}
""")

APP_ACTIONS = ("quit", "shortcuts")  # the others with a shortcut are window actions
ACCELS = {
    f"{'app' if action in APP_ACTIONS else 'win'}.{action}":
        keys + [key.replace("Return", "KP_Enter") for key in keys if "Return" in key]
    for action, keys in accelerators().items()
}


def build_shortcuts_window(parent: Gtk.Window) -> Gtk.ShortcutsWindow:
    """Built from UI XML: GTK before 4.14 has no API to add shortcuts from code."""
    def prop(name: str, value: str) -> str:
        return f'<property name="{name}">{escape(value)}</property>'

    groups = []
    for title, items in SHORTCUTS:
        shortcuts = "".join(
            f'<child><object class="GtkShortcutsShortcut">{prop("accelerator", accel)}'
            f'{prop("title", desc)}</object></child>' for accel, desc, _action in items)
        groups.append(f'<child><object class="GtkShortcutsGroup">{prop("title", title)}'
                      f'{shortcuts}</object></child>')
    ui = ('<interface><object class="GtkShortcutsWindow" id="shortcuts">'
          f'{prop("modal", "1")}<child><object class="GtkShortcutsSection">'
          f'{prop("section-name", "main")}{prop("max-height", "12")}{"".join(groups)}'
          '</object></child></object></interface>')
    window = Gtk.Builder.new_from_string(ui, -1).get_object("shortcuts")
    window.set_transient_for(parent)
    return window


def load_css(provider: Gtk.CssProvider, css: str) -> None:
    if hasattr(provider, "load_from_string"):  # GTK >= 4.12
        provider.load_from_string(css)
    else:
        provider.load_from_data(css, -1)


class Application(Gtk.Application):
    def __init__(self, options: Options, notice: str | None = None) -> None:
        super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.NON_UNIQUE)
        self.options = options
        self.notice = notice  # shown in the status bar once the window is ready
        self.window: MainWindow | None = None
        self.settings = PrefsStore(options.paths.prefs_file)
        self.theme: ThemeManager | None = None
        self._shortcuts_window: Gtk.ShortcutsWindow | None = None

    def do_startup(self) -> None:
        Gtk.Application.do_startup(self)
        Gtk.Window.set_default_icon_name("preferences-system")

        self.theme = ThemeManager()
        self.theme.set_mode(self.settings.prefs.theme)
        theme_action = Gio.SimpleAction.new_stateful(
            "theme", GLib.VariantType.new("s"), GLib.Variant.new_string(self.settings.prefs.theme))
        theme_action.connect("change-state", self._on_theme_changed)
        self.add_action(theme_action)
        toolkit_action = Gio.SimpleAction.new_stateful(
            "toolkit", GLib.VariantType.new("s"), GLib.Variant.new_string(self.settings.prefs.toolkit))
        toolkit_action.connect("change-state", self._on_toolkit_changed)
        self.add_action(toolkit_action)

        provider = Gtk.CssProvider()
        load_css(provider, CSS)
        Gtk.StyleContext.add_provider_for_display(
            Gdk.Display.get_default(), provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)

        for name, callback in (("quit", self._on_quit), ("restart", self.restart_app),
                               ("shortcuts", self.show_shortcuts), ("about", self.show_about)):
            action = Gio.SimpleAction.new(name, None)
            action.connect("activate", callback)
            self.add_action(action)
        for action, accels in ACCELS.items():
            self.set_accels_for_action(action, accels)

    def do_activate(self) -> None:
        if self.window is None:
            self.window = MainWindow(self, self.options, self.settings, self.notice)
        self.window.present()

    def _on_quit(self, *_a, restart: bool = False) -> None:
        window = self.window
        if window is None:
            self.quit()
            return

        def quit_now() -> None:
            if restart:
                request_restart()
            window.destroy()
            self.quit()

        window.confirm_close(quit_now, restarting=restart)

    def restart_app(self, *_a) -> None:
        """Quit, then start again (see :func:`lssm.__main__.main`), e.g. with another toolkit."""
        self._on_quit(restart=True)

    def _on_theme_changed(self, action: Gio.SimpleAction, value: GLib.Variant) -> None:
        theme = value.get_string()
        if theme not in THEMES or theme == action.get_state().get_string():
            return
        action.set_state(value)
        self.theme.set_mode(theme)
        if self.window is not None:
            self.window.save_setting(theme=theme)
        else:
            self.settings.update(theme=theme)

    def _on_toolkit_changed(self, action: Gio.SimpleAction, value: GLib.Variant) -> None:
        """Only saved here: the toolkit is chosen at startup, so it applies after a restart."""
        toolkit = value.get_string()
        if toolkit not in TOOLKITS or toolkit == action.get_state().get_string():
            return
        action.set_state(value)
        if self.window is not None:
            self.window.save_setting(toolkit=toolkit)
            self.window.set_status(*toolkit_change_message(toolkit, TOOLKIT_GTK, is_available(toolkit)))
        else:
            self.settings.update(toolkit=toolkit)

    def show_shortcuts(self, *_a) -> None:
        if self._shortcuts_window is None:  # one window: pressing F1 again raises it
            window = build_shortcuts_window(self.window)
            connect_window_closed(window, lambda: setattr(self, "_shortcuts_window", None))
            self._shortcuts_window = window
        self._shortcuts_window.present()

    def show_about(self, *_a) -> None:
        paths = self.options.paths
        about = Gtk.AboutDialog(
            transient_for=self.window, modal=True,
            program_name=APP_NAME, version=__version__, logo_icon_name="preferences-system",
            comments=(
                "Monitor, manage, inspect and log systemd services, and manage and run user scripts.\n\n"
                f"Pinned services: {paths.config_file}\n"
                f"Scripts: {paths.scripts_config_file}\n"
                f"Settings: {paths.prefs_file}\n"
                f"Audit log: {paths.log_file}"
                + (" (disabled)" if self.options.no_log else "")
            ),
            license_type=Gtk.License.MIT_X11,
        )
        about.present()
