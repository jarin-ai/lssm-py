"""Tests of the real Qt windows, without a display (skipped when Qt 6 is not installed)."""

from __future__ import annotations

import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from lssm.scripts import ElevationError, Script
from lssm.uicommon import TERMINATED_NOTE

try:
    from lssm.qt import dialogs
    from lssm.qt.compat import QtWidgets
except ImportError:
    dialogs = None


@unittest.skipIf(dialogs is None, "Qt 6 is not installed")
class ScriptRunTests(unittest.TestCase):
    """Runs real scripts in the run window (the shared part is lssm.runlogic)."""

    @classmethod
    def setUpClass(cls) -> None:
        with mock.patch.dict(os.environ, QT_QPA_PLATFORM="offscreen"):
            cls.app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(["test"])

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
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

    def wait(self, condition) -> None:
        end = time.monotonic() + 10
        while not condition():
            self.assertLess(time.monotonic(), end, "timed out")
            self.app.processEvents()
            time.sleep(0.005)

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

    def test_running_elsewhere(self) -> None:
        dialog = self.run_script("exit 0\n", is_running=lambda path: True)
        self.assertFalse(dialog.running)
        self.assertIn("another window", dialog.result_bar.text())
        self.assertEqual(self.finished, [])


if __name__ == "__main__":
    unittest.main()
