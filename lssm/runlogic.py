"""Script run window behaviour shared by the GTK and Qt frontends.

:class:`ScriptRunLogic` is a mixin for both ``ScriptRunDialog`` classes, as
:class:`lssm.windowlogic.MainWindowLogic` is for the main windows.
"""

from __future__ import annotations

import os
import threading
from typing import Callable

from .scripts import (ElevationError, Script, build_run_argv, kill_if_still_running, terminate_process_group,
                      wait_for_exit)
from .uicommon import MAY_RUN_NOTE, TERMINATED_NOTE, script_result_banner


class ScriptRunLogic:
    """Starts, stops and reports one script.

    The dialog calls ``_init_run()`` first.  It provides ``pid`` (None while
    there is no process) and the hooks ``_spawn(argv)`` (starts the script,
    returns an error message on failure; calls ``_finish(code)`` when the
    script ends), ``_interrupt()`` (types Ctrl+C), ``_show_running()``,
    ``_show_title(text)``, ``_show_path(path)`` and ``_show_result(text, kind)``.
    """

    pid: int | None

    def _init_run(self, script: Script, on_finished: Callable[[Script, int | None, str, bool], None],
                  is_running: Callable[[str], bool] | None, as_admin: bool) -> None:
        self.script = script
        self.as_admin = as_admin
        self.on_finished = on_finished
        self.is_running = is_running  # is this path already running in another window?
        self.running = False
        self._stop_requested = False

    def set_script(self, script: Script, as_admin: bool) -> None:
        """Point a finished window at a (possibly moved) script before running it again."""
        self.script = script
        self.as_admin = as_admin
        self._show_path(script.path)

    def _title(self, state: str) -> str:
        return f"{state} as root: {self.script.name}" if self.as_admin else f"{state}: {self.script.name}"

    def _set_state(self, running: bool, state: str) -> None:
        self.running = running
        self._show_running()
        self._show_title(self._title(state))

    def _build_argv(self) -> list[str]:
        """The command to run; raises ElevationError if it cannot run as administrator."""
        return build_run_argv(self.script.path, self.as_admin)

    def start(self) -> None:
        if self.running:
            return
        if self.is_running is not None and self.is_running(self.script.path):
            self._show_result("This script is already running in another window.", "warning")
            return
        self._stop_requested = False
        if not os.path.isfile(self.script.path):
            self._fail_before_start("file not found", f"Script file not found: {self.script.path}")
            return
        try:
            argv = self._build_argv()
        except ElevationError as exc:
            self._fail_before_start(str(exc))
            return
        self._set_state(True, "Running")
        try:
            error = self._spawn(argv)
        except OSError as exc:  # e.g. no free terminal, or the working directory was deleted
            error = str(exc)
        if error is not None:
            self._finish(None, f"failed to start: {error}")

    def _fail_before_start(self, note: str, message: str | None = None) -> None:
        """The script could not be started; ``note`` is logged, ``message`` shown."""
        self._set_state(False, "Not started")
        self._show_result(f"Error: {message or note}", "error")
        self.on_finished(self.script, None, note, self.as_admin)

    def _finish(self, code: int | None, note: str = "") -> None:
        if not self.running:
            return
        if self._stop_requested and not note and code != 0:
            note = TERMINATED_NOTE  # killed by Stop: not a script failure
        self._set_state(False, "Finished")
        self._show_result(*script_result_banner(code, note))
        self.on_finished(self.script, code, note, self.as_admin)

    def stop(self) -> None:
        if not self.running:
            return
        self._stop_requested = True
        if self.pid is not None:
            self._signal_stop(self.pid)

    def _signal_stop(self, pid: int) -> bool:
        """Ask the script to stop; False if it cannot be killed should it ignore that."""
        if terminate_process_group(pid):
            # Not a daemon thread: the app waits for it, so closing cannot leave the script running.
            threading.Thread(target=kill_if_still_running, args=(pid,)).start()
            return True
        # sudo runs as root, so a normal user may not signal it (EPERM).  Type
        # Ctrl+C instead: sudo relays SIGINT to the script, and it also
        # cancels a pending password prompt.
        self._interrupt()
        return False

    def terminate(self) -> None:
        """Stop the script and report it now (used when the window or app closes)."""
        if self.running:
            pid, self._stop_requested = self.pid, True
            ends = pid is None or self._signal_stop(pid) or wait_for_exit(pid, 0.5)
            self._finish(None, TERMINATED_NOTE if ends else MAY_RUN_NOTE)
