"""Tests of the real GTK main window (skipped without GTK 4 or a display).

The window is realized but never mapped, so nothing appears on the screen.
"""

from __future__ import annotations

import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from lssm import services
from lssm.config import parse_args
from lssm.prefs import PrefsStore, load_prefs
from lssm.uicommon import SHORTCUTS
from lssm.windowlogic import service_buttons

try:
    from lssm.gtk.app import ACCELS, APP_ACTIONS
    from lssm.gtk.window import Gdk, Gio, GLib, Gtk, MainWindow
except (ImportError, ValueError):
    Gtk = None


@unittest.skipIf(Gtk is None or Gdk.Display.get_default() is None, "GTK 4 or a display is missing")
class MainWindowTests(unittest.TestCase):
    """The real main window, with made-up services instead of systemd's."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.app = Gtk.Application(flags=Gio.ApplicationFlags.NON_UNIQUE)
        cls.app.register()

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        (self.tmp / "services.conf").write_text("ssh\n")
        info = {name: services.ServiceInfo(name, "active", "enabled", f"{name} daemon", pid=1)
                for name in ("acpid", "cron", "ssh")}
        for name, value in (("list_unit_files", list(info)), ("query_services", info)):
            patcher = mock.patch.object(services, name, return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.options = parse_args(["--config", str(self.tmp / "services.conf"), "--log", str(self.tmp / "log")])
        self.window = MainWindow(self.app, self.options, PrefsStore(self.options.paths.prefs_file))
        self.addCleanup(self.window.destroy)
        self.window.realize()
        self.wait(lambda: self.window._refresher.loaded)

    def wait(self, condition) -> None:
        end = time.monotonic() + 10
        while not condition():
            self.assertLess(time.monotonic(), end, "timed out")
            GLib.MainContext.default().iteration(False)
            time.sleep(0.002)

    def select(self, position: int) -> None:
        self.window.svc_view.selection.set_selected(position)
        while GLib.MainContext.default().iteration(False):  # the divider is skipped when idle
            pass

    def press(self, key: int) -> None:
        self.window._on_key_press(None, key, 0, Gdk.ModifierType(0))

    def test_the_divider_is_never_selected(self) -> None:
        window = self.window
        self.assertEqual([row.name for row in window.svc_view.store], ["ssh", "", "acpid", "cron"])
        self.assertEqual(window.selected_service(), "ssh")
        self.select(1)  # down onto the divider
        self.assertEqual(window.selected_service(), "acpid")
        self.select(1)  # and up
        self.assertEqual(window.selected_service(), "ssh")

    def test_pinning_keeps_the_selection(self) -> None:
        self.select(3)
        self.press(Gdk.KEY_a)
        self.assertEqual([row.name for row in self.window.svc_view.store], ["cron", "ssh", "", "acpid"])
        self.assertEqual(self.window.selected_service(), "cron")
        self.assertEqual(self.window.btn_pin_lbl.get_text(), "Unpin")

    def test_search_filters_the_list(self) -> None:
        self.select(3)
        self.window._apply_query("daemon")  # matches every description
        self.window.services.pinned = []
        self.window._populate_services()
        self.assertEqual(self.window.selected_service(), "cron")  # the selection survives new rows
        self.window._apply_query("cron")
        self.assertEqual([row.name for row in self.window.svc_view.store], ["cron"])
        self.window._apply_query("nothing")
        self.assertEqual(self.window.svc_stack.get_visible_child_name(), "empty")

    def test_switching_the_view_turns_the_service_actions_off(self) -> None:
        self.assertTrue(self.window.act["svc-restart"].get_enabled())
        self.press(Gdk.KEY_s)
        self.assertEqual(self.window.current_view, "scripts")
        self.assertFalse(self.window.act["svc-restart"].get_enabled())

    def test_every_shortcut_has_an_action(self) -> None:
        for _title, items in SHORTCUTS:
            for keys, _description, action in items:
                if action is not None and action not in APP_ACTIONS:
                    self.assertIn(action, self.window.act, keys)
        self.assertEqual(ACCELS["app.quit"], ["<Ctrl>q"])
        self.assertEqual(ACCELS["win.svc-toggle-active"], ["<Ctrl>Return", "<Ctrl>KP_Enter"])

    def test_plain_keys(self) -> None:
        window = self.window
        self.press(Gdk.KEY_d)
        self.assertFalse(window.settings.prefs.show_resources)
        self.press(Gdk.KEY_slash)
        self.assertTrue(window.search_bar.get_search_mode())
        window.set_focus(window.svc_view.widget)
        self.press(Gdk.KEY_Escape)
        self.assertFalse(window.search_bar.get_search_mode())
        self.press(Gdk.KEY_X)  # Caps Lock
        self.assertEqual(window.services.pinned, [])
        with mock.patch.object(window, "_edit_script") as edit:
            self.press(Gdk.KEY_s)
            self.press(Gdk.KEY_a)
        edit.assert_called_once_with(None)

    def test_the_context_menu_uses_the_button_rules(self) -> None:
        window = self.window
        info = window.services.get("ssh")
        with mock.patch("lssm.gtk.window._popover_at") as popover:
            window._popup_context_menu(window.svc_view, 0, 0)
        menu, labels = popover.call_args.args[0], {}
        for i in range(menu.get_n_items()):
            section = menu.get_item_link(i, Gio.MENU_LINK_SECTION)
            for j in range(section.get_n_items()):
                action = section.get_item_attribute_value(j, "action", None).get_string()
                labels[action] = section.get_item_attribute_value(j, "label", None).get_string()
        for action, (text, _icon) in service_buttons(info, True).items():
            self.assertEqual(labels[f"win.{action}"], text)

    def test_closing_saves_the_size_and_logs_an_unfinished_action(self) -> None:
        self.window._run_in_thread = lambda work, done: None  # systemctl does not return
        self.window.on_svc_action("restart")
        self.window.set_default_size(900, 700)
        self.window.close()
        self.assertTrue(self.window._is_closed())
        self.assertIn('ACTION="restart" TARGET="ssh" RESULT="UNKNOWN"', (self.tmp / "log").read_text())
        saved = load_prefs(self.options.paths.prefs_file)
        self.assertEqual((saved.window_width, saved.window_height), (900, 700))


if __name__ == "__main__":
    unittest.main()
