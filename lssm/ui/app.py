"""Gtk.Application: global actions, accelerators, styling, shortcuts and about windows."""

from __future__ import annotations

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, Gio, GLib, Gtk  # noqa: E402

from .. import APP_ID, APP_NAME, __version__  # noqa: E402
from ..config import Options  # noqa: E402
from ..prefs import THEMES, load_prefs, save_prefs  # noqa: E402
from .theme import ThemeManager  # noqa: E402
from .window import MainWindow  # noqa: E402

CSS = b"""
.details { padding: 8px 14px; }
.details-title { font-size: 1.05em; }
.statusbar { padding: 4px 10px; }
.status-success { color: #26a269; }
.status-warning { color: #c88800; }
.status-error { color: #e01b24; font-weight: bold; }
.empty-title { font-size: 1.5em; font-weight: bold; }
.empty-state { margin: 24px; }
.running-indicator { color: #2ec27e; font-weight: bold; }
"""

# (section title, [(accelerator, description)])
SHORTCUTS = [
    ("General", [
        ("s", "Toggle between Services and Scripts view"),
        ("f slash <Ctrl>f", "Search (filter by name and description / path)"),
        ("Escape", "Clear the search filter"),
        ("r F5", "Refresh systemd cache / reload scripts"),
        ("d", "Toggle resource columns (CPU / Memory / PID)"),
        ("p", "Focus the view switcher"),
        ("c", "Clear config and audit log (asks for confirmation)"),
        ("h F1", "Keyboard shortcuts"),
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

ACCELS = {
    "app.quit": ["<Ctrl>q"],
    "app.shortcuts": ["F1", "<Ctrl>question"],
    "win.search": ["<Ctrl>f"],
    "win.refresh": ["F5"],
    "win.svc-toggle-active": ["<Ctrl>Return", "<Ctrl>KP_Enter"],
    "win.svc-restart": ["<Ctrl>r"],
    "win.svc-toggle-enabled": ["<Ctrl>e"],
}


def build_shortcuts_window(parent: Gtk.Window) -> Gtk.ShortcutsWindow:
    window = Gtk.ShortcutsWindow(transient_for=parent, modal=True)
    section = Gtk.ShortcutsSection(visible=True, section_name="main", max_height=12)
    for title, items in SHORTCUTS:
        group = Gtk.ShortcutsGroup(visible=True, title=title)
        for accel, desc in items:
            group.add(Gtk.ShortcutsShortcut(visible=True, accelerator=accel, title=desc))
        section.add(group)
    window.add(section)
    return window


class Application(Gtk.Application):
    def __init__(self, options: Options) -> None:
        super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.NON_UNIQUE)
        self.options = options
        self.window: MainWindow | None = None
        self.prefs = load_prefs(options.paths.prefs_file)
        self.theme: ThemeManager | None = None

    def do_startup(self) -> None:
        Gtk.Application.do_startup(self)
        Gtk.Window.set_default_icon_name("preferences-system")

        self.theme = ThemeManager()
        self.theme.set_mode(self.prefs.theme)
        theme_action = Gio.SimpleAction.new_stateful(
            "theme", GLib.VariantType.new("s"), GLib.Variant.new_string(self.prefs.theme))
        theme_action.connect("change-state", self._on_theme_changed)
        self.add_action(theme_action)

        provider = Gtk.CssProvider()
        provider.load_from_data(CSS)
        Gtk.StyleContext.add_provider_for_screen(
            Gdk.Screen.get_default(), provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)

        for name, callback in (("quit", self._on_quit), ("shortcuts", self._on_shortcuts),
                               ("about", self._on_about)):
            action = Gio.SimpleAction.new(name, None)
            action.connect("activate", callback)
            self.add_action(action)
        for action, accels in ACCELS.items():
            self.set_accels_for_action(action, accels)

    def do_activate(self) -> None:
        if self.window is None:
            self.window = MainWindow(self, self.options)
        self.window.present()

    def _on_quit(self, *_a) -> None:
        if self.window is not None:
            if not self.window.confirm_close():
                return
            self.window.destroy()
        self.quit()

    def _on_theme_changed(self, action: Gio.SimpleAction, value: GLib.Variant) -> None:
        theme = value.get_string()
        if theme not in THEMES or theme == action.get_state().get_string():
            return
        action.set_state(value)
        self.theme.set_mode(theme)
        self.prefs = self.prefs.with_theme(theme)
        try:
            save_prefs(self.options.paths.prefs_file, self.prefs)
        except OSError as exc:
            if self.window is not None:
                self.window.set_status(f"Error: cannot save preferences: {exc}", "error")

    def _on_shortcuts(self, *_a) -> None:
        build_shortcuts_window(self.window).show_all()

    def _on_about(self, *_a) -> None:
        paths = self.options.paths
        about = Gtk.AboutDialog(
            transient_for=self.window, modal=True,
            program_name=APP_NAME, version=__version__, logo_icon_name="preferences-system",
            comments=(
                "Monitor, manage, inspect and log systemd services, and manage and run user scripts.\n\n"
                f"Pinned services: {paths.config_file}\n"
                f"Scripts: {paths.scripts_config_file}\n"
                f"Preferences: {paths.prefs_file}\n"
                f"Audit log: {paths.log_file}"
                + (" (disabled)" if self.options.no_log else "")
            ),
            license_type=Gtk.License.UNKNOWN,
        )
        about.run()
        about.destroy()
