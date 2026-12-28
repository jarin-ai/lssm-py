"""Tests of the real Qt windows, without a display (skipped when Qt 6 is not installed)."""

from __future__ import annotations

import inspect
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from lssm import services
from lssm.audit import AuditLog
from lssm.config import parse_args
from lssm.prefs import JOURNAL_LINES_RANGE, PrefsStore
from lssm.scripts import ElevationError, Script, ScriptStore
from lssm.uicommon import SHORTCUTS, TERMINATED_NOTE
from lssm.windowhooks import WindowHooks

try:
    from lssm.qt import dialogs, theme
    from lssm.qt.compat import Qt, QtCore, QtGui, QtWidgets
    from lssm.qt.window import MainWindow
except ImportError:
    dialogs = None


@unittest.skipIf(dialogs is None, "Qt 6 is not installed")
class QtTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        with mock.patch.dict(os.environ, QT_QPA_PLATFORM="offscreen"):
            cls.app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(["test"])

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)

    def wait(self, condition) -> None:
        end = time.monotonic() + 10
        while not condition():
            self.assertLess(time.monotonic(), end, "timed out")
            self.app.processEvents()
            time.sleep(0.005)


class ScriptRunTests(QtTest):
    """Runs real scripts in the run window (the shared part is lssm.runlogic)."""

    def setUp(self) -> None:
        super().setUp()
        self.finished: list = []

    def run_script(self, text: str | None, **kwargs):
        path = self.tmp / "a.sh"
        if text is not None:
            path.write_text(text)
        dialog = dialogs.ScriptRunDialog(
            None, Script("a", str(path)),
            lambda script, code, note, as_admin: self.finished.append((code, note)), **kwargs)
        self.addCleanup(dialog.terminate)
        return dialog

    def test_output_input_and_exit_code(self) -> None:
        dialog = self.run_script("echo ready; read -r x; echo \"got $x\"; exit 3\n")
        self.wait(lambda: "ready" in dialog.terminal.toPlainText())
        self.assertTrue(dialog.running)
        dialog.terminal.write(b"hello\r")
        self.wait(lambda: self.finished)
        self.assertEqual(self.finished, [(3, "")])
        self.assertIn("got hello", dialog.terminal.toPlainText())
        self.assertFalse(dialog.running)
        self.assertEqual(dialog.windowTitle(), "Finished: a")
        self.assertEqual(dialog.result_bar.text(), "Script exited with code 3.")

    def test_text_from_an_input_method_arrives(self) -> None:
        dialog = self.run_script("echo ready; read -r x; echo \"got $x\"\n")
        self.wait(lambda: "ready" in dialog.terminal.toPlainText())
        self.assertTrue(dialog.terminal.testAttribute(Qt.WidgetAttribute.WA_InputMethodEnabled))
        event = QtGui.QInputMethodEvent()
        event.setCommitString("ď")
        self.app.sendEvent(dialog.terminal, event)
        dialog.terminal.write(b"\r")
        self.wait(lambda: self.finished)
        self.assertIn("got ď", dialog.terminal.toPlainText())
        self.app.sendEvent(dialog.terminal, event)  # ignored once the script has ended

    def test_a_large_paste_arrives_completely(self) -> None:
        dialog = self.run_script("stty -echo; echo ready; sleep 0.3; n=0\n"
                                 "while IFS= read -r x && [ -n \"$x\" ]; do n=$((n + 1)); done\n"
                                 "echo \"$n lines\"\n")
        self.wait(lambda: "ready" in dialog.terminal.toPlainText())
        dialog.terminal.write((b"x" * 99 + b"\n") * 2000 + b"\n")
        self.wait(lambda: self.finished)
        self.assertIn("2000 lines", dialog.terminal.toPlainText())

    def test_unicode_line_breaks_do_not_repeat_the_line(self) -> None:
        dialog = self.run_script("printf 'a\\xe2\\x80\\xa9b'; sleep 0.2; printf 'c\\xef\\xb7\\x90'; sleep 0.2; echo d\n")
        self.wait(lambda: self.finished)
        self.assertEqual(dialog.terminal.toPlainText(), "a\ufffdbc\ufffdd\n")

    def test_stop_and_run_again(self) -> None:
        dialog = self.run_script("echo ready; sleep 60\n")
        self.wait(lambda: "ready" in dialog.terminal.toPlainText())
        dialog.stop()
        self.wait(lambda: self.finished)
        self.assertEqual(self.finished[0][1], TERMINATED_NOTE)
        (self.tmp / "b.sh").write_text("exit 0\n")
        dialog.set_script(Script("b", str(self.tmp / "b.sh")), False)
        dialog.start()
        self.wait(lambda: len(self.finished) == 2)
        self.assertEqual(self.finished[1], (0, ""))  # the earlier stop is forgotten
        self.assertEqual(dialog.windowTitle(), "Finished: b")

    def test_script_that_redirects_everything_runs_to_its_end(self) -> None:
        log = self.tmp / "log"
        self.run_script(f"exec </dev/null >'{log}' 2>&1\nsleep 0.3\necho finished\n")
        self.wait(lambda: self.finished)
        self.assertEqual(self.finished, [(0, "")])
        self.assertEqual(log.read_text(), "finished\n")

    def test_a_prompt_after_redirecting_everything_is_shown(self) -> None:
        dialog = self.run_script("exec </dev/null >/dev/null 2>&1\nsleep 0.3\n"
                                 "printf 'Password: ' >/dev/tty\nread -r x </dev/tty\n"
                                 "echo \"got $x\" >/dev/tty\n")
        self.wait(lambda: "Password: " in dialog.terminal.toPlainText())
        dialog.terminal.write(b"hello\r")
        self.wait(lambda: self.finished)
        self.assertIn("got hello", dialog.terminal.toPlainText())

    def test_terminate_reports_at_once(self) -> None:
        dialog = self.run_script("sleep 60\n")
        pid = dialog.pid
        dialog.terminate()
        self.assertEqual(self.finished, [(None, TERMINATED_NOTE)])
        self.assertIsNone(dialog.pid)

        def gone() -> bool:
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                return True
            return False
        self.wait(gone)

    def test_not_started(self) -> None:
        dialog = self.run_script(None)
        self.assertEqual(self.finished, [(None, "file not found")])
        self.assertEqual(dialog.windowTitle(), "Not started: a")
        with mock.patch("lssm.runlogic.build_run_argv",
                        side_effect=ElevationError("sudo is not installed")):
            self.run_script("exit 0\n", as_admin=True)
        self.assertEqual(self.finished[1:], [(None, "sudo is not installed")])

    def test_no_free_terminal(self) -> None:
        with mock.patch("os.openpty", side_effect=OSError("out of pty devices")):
            dialog = self.run_script("exit 0\n")
        self.assertFalse(dialog.running)
        self.assertEqual(self.finished, [(None, "failed to start: out of pty devices")])

    def test_paths_are_shown_as_they_are(self) -> None:
        dialog = self.run_script("exit 0\n")
        for label in (dialog.path_lbl, dialog.result_bar):
            self.assertEqual(label.textFormat(), Qt.TextFormat.PlainText)

    def test_running_elsewhere(self) -> None:
        dialog = self.run_script("exit 0\n", is_running=lambda path: True)
        self.assertFalse(dialog.running)
        self.assertIn("another window", dialog.result_bar.text())
        self.assertEqual(self.finished, [])


class ViewerTests(QtTest):
    def test_follow_keeps_the_place_or_stays_at_the_end(self) -> None:
        lines = 200
        viewer = dialogs.TextViewerDialog(None, "t", "s", lambda _n: "\n".join(map(str, range(lines))),
                                          with_lines=True, scroll_to_end=True)
        self.addCleanup(viewer.close)
        bar = viewer.view.verticalScrollBar()

        def follow(new_lines: int) -> None:
            nonlocal lines
            lines = new_lines
            viewer.follow_timer.timeout.emit()
            self.wait(lambda: viewer.view.blockCount() == lines)

        self.wait(lambda: viewer.view.blockCount() == lines)
        self.assertGreater(bar.maximum(), 0)
        self.assertEqual(bar.value(), bar.maximum())
        follow(210)
        self.assertEqual(bar.value(), bar.maximum())
        bar.setValue(50)
        follow(220)
        self.assertEqual(bar.value(), 50)
        viewer._on_follow_toggled(True)
        self.assertTrue(viewer.follow_timer.isActive())
        viewer.close()
        self.assertFalse(viewer.follow_timer.isActive())


class EditTests(QtTest):
    def test_edit_a_script(self) -> None:
        store = ScriptStore(self.tmp / "scripts.conf", AuditLog(self.tmp / "log"), self.tmp)
        (self.tmp / "a.sh").touch()
        for close, result in (("accept", ("new", str((self.tmp / "a.sh").resolve()))), ("reject", None)):
            edit = dialogs.ScriptEditDialog(None, store, self.tmp, Script("old", "/old.sh"))
            edit.name_entry.setText("a=b")
            self.assertFalse(edit.ok_btn.isEnabled())
            edit.name_entry.setText(" new ")
            edit.path_entry.setText("~/a.sh")
            self.assertTrue(edit.ok_btn.isEnabled())
            QtCore.QTimer.singleShot(0, getattr(edit, close))
            self.assertEqual(edit.run(), result)


class ThemeTests(QtTest):
    def test_palette_of_each_mode(self) -> None:
        self.addCleanup(self.app.setPalette, self.app.palette())
        self.addCleanup(self.app.setStyle, self.app.style().objectName())
        manager = theme.ThemeManager(self.app)
        manager._system_palette = theme.light_palette()
        for mode, desktop_dark, dark in (("dark", False, True), ("light", True, False),
                                         ("system", True, True), ("system", False, False)):
            with self.subTest(mode=mode, desktop_dark=desktop_dark), \
                    mock.patch.object(manager, "system_prefers_dark", return_value=desktop_dark):
                manager.set_mode(mode)
                self.assertEqual(theme.is_dark(self.app.palette()), dark)


class MainWindowTests(QtTest):
    """The real main window, with made-up services instead of systemd's."""

    def setUp(self) -> None:
        super().setUp()
        self.info = services.ServiceInfo("cron", "active", "enabled", "Regular jobs", pid=1)
        for name, value in (("list_unit_files", ["cron"]), ("query_services", {"cron": self.info}),
                            ("run_systemctl_action", services.ActionResult(True, ""))):
            patcher = mock.patch.object(services, name, return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)
        # Closing the window quits the application, which the other tests still need.
        patcher = mock.patch.object(QtWidgets.QApplication, "quit")
        patcher.start()
        self.addCleanup(patcher.stop)

    def open_window(self) -> MainWindow:
        options = parse_args(["--config", str(self.tmp / "services.conf"), "--log", str(self.tmp / "log")])
        window = MainWindow(options, PrefsStore(options.paths.prefs_file), mock.Mock())
        self.addCleanup(window.close)
        window.show()
        self.wait(lambda: window._refresher.loaded)
        return window

    def test_journal_viewer_uses_the_limits_of_the_setting(self) -> None:
        window = self.open_window()
        viewer = dialogs.TextViewerDialog(window, "t", "s", lambda n: "", with_lines=True)
        self.wait(lambda: not viewer._loading)
        spin = viewer.lines_spin
        self.assertEqual((spin.minimum(), spin.maximum()), JOURNAL_LINES_RANGE)
        self.assertEqual(spin.maximum(), 10000)  # reloaded every 2 s by Follow

    def test_description_is_shown_as_it_is(self) -> None:
        self.info.description = "Sound & <b>Video</b>"
        window = self.open_window()
        self.assertEqual(window.d_desc.text(), "Sound & <b>Video</b>")
        self.assertEqual(window.d_desc.textFormat(), Qt.TextFormat.PlainText)

    def test_unit_type_is_not_shown_twice(self) -> None:
        window = self.open_window()
        self.assertIn(".service", window.d_name.text())
        window.services.pinned = ["a.timer"]
        window._populate_services()
        window._select_service("a.timer")
        self.assertNotIn(".service", window.d_name.text())

    def test_the_window_provides_everything_the_shared_logic_needs(self) -> None:
        missing = [name for name, hook in vars(WindowHooks).items()
                   if inspect.isfunction(hook) and getattr(MainWindow, name) is hook]
        self.assertEqual(missing, [])

    def test_every_shortcut_has_an_action(self) -> None:
        window = self.open_window()
        for _title, items in SHORTCUTS:
            for keys, _description, action in items:
                if action is not None:
                    self.assertIn(action, window.act, keys)
        accels = [s.toString() for s in window.act["svc-toggle-active"].shortcuts()]
        self.assertEqual(sorted(accels), ["Ctrl+Enter", "Ctrl+Return"])
        self.assertIn("Ctrl+?", [s.toString() for s in window.act["shortcuts"].shortcuts()])

    def test_plain_keys(self) -> None:
        window = self.open_window()
        window._focus_current_list()

        def press(key: str) -> None:
            self.assertIn(key, window.plain_shortcuts)
            window.plain_shortcuts[key].activated.emit()

        press("a")
        self.assertEqual(window.services.pinned, ["cron"])
        press("Delete")
        self.assertEqual(window.services.pinned, [])
        press("slash")
        self.assertTrue(window.search_bar.isVisible())
        press("Escape")
        self.assertFalse(window.search_bar.isVisible())
        self.assertEqual(window.plain_shortcuts["question"].key().toString(), "?")
        with mock.patch.object(window, "_edit_script") as edit:
            press("s")
            press("a")
        edit.assert_called_once_with(None)

    def test_status_is_shown_as_it_is(self) -> None:
        window = self.open_window()
        window.set_status("Script 'a <b>x</b>' finished")
        self.assertEqual(window.status_label.toolTip(), "<span>Script 'a &lt;b&gt;x&lt;/b&gt;' finished</span>")
        for label in (window.status_label, window._pages["scripts"][3]):
            self.assertEqual(label.textFormat(), Qt.TextFormat.PlainText)

    def test_closing_logs_an_unfinished_action(self) -> None:
        window = self.open_window()
        window._run_in_thread = lambda work, done: None  # systemctl does not return
        window.on_svc_action("restart")
        window.close()
        self.assertIn('ACTION="restart" TARGET="cron" RESULT="UNKNOWN"', (self.tmp / "log").read_text())


if __name__ == "__main__":
    unittest.main()
