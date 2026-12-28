"""Scripts view behaviour shared by both main windows (a part of ``MainWindowLogic``)."""

from __future__ import annotations

from .audit import AuditLog
from .config import Paths
from .scripts import Script, ScriptStore
from .uicommon import C_ERROR, GAP, script_result_status, scripts_empty_text
from .windowhooks import WindowHooks


class ScriptsLogic(WindowHooks):
    """Lists, runs and edits the registered scripts; ``MainWindowLogic`` calls ``_init_scripts()``."""

    query: str  # the search filter

    def _init_scripts(self, paths: Paths, audit: AuditLog) -> None:
        self.scripts = ScriptStore(paths.scripts_config_file, audit, paths.real_home)
        self._run_dialogs: dict = {}  # script name -> its ScriptRunner

    def _update_actions(self) -> None:
        raise NotImplementedError

    def _update_counts(self) -> None:
        raise NotImplementedError

    def _populate_scripts(self, select: str | None = None) -> None:
        """Show the scripts that match the filter, with ``select`` or the previous selection."""
        selected = select or self.selected_script_name()
        visible = self.scripts.filtered(self.query)
        total = len(self.scripts.scripts)
        self._set_script_rows(visible)
        self._show_page("scripts", "list" if visible else "empty",
                        *scripts_empty_text(total, self.scripts.config_file), not total)
        if visible:
            self._select_script_row(next((i for i, s in enumerate(visible) if s.name == selected), 0))
        self._on_script_selected()
        self._update_counts()

    def _on_script_selected(self) -> None:
        script = self.selected_script()
        if script is None:
            self._show_script_details(self._dim("No script selected", 0.6))
        else:
            esc = self.markup_escape
            missing = "" if script.exists else f"{GAP} {self._colored('file not found', C_ERROR)}"
            self._show_script_details(f"<b>{esc(script.name)}</b>{GAP} {self._dim(esc(script.path), 0.7)}{missing}")
        self._update_actions()

    def selected_script(self) -> Script | None:
        name = self.selected_script_name()
        return self.scripts.find(name) if name else None

    def on_script_run(self, as_admin: bool = False) -> None:
        """Run the selected script in its run window (``sudo`` when ``as_admin``).

        A script that is already running is not started twice, nor is an entry
        whose path was edited while it runs; a finished window of the same
        entry is reused instead of opening another one.
        """
        script = self.selected_script()
        if script is None:
            return
        running = next((r for r in self._run_dialogs.values()
                        if r.running and (r.script.path == script.path
                                          or r.script.name == script.name)), None)
        if running is not None:
            running.present()
            self.set_status(f"Script '{script.name}' is already running.", "warning")
            return
        how = " as root (sudo)" if as_admin else ""
        self.set_status(f"Running script '{script.name}'{how}…", "info")
        # A copy: editing the entry later must not change what this window runs.
        to_run = Script(script.name, script.path)
        existing = self._run_dialogs.get(script.name)
        if existing is not None:
            existing.set_script(to_run, as_admin)
            existing.present()
            existing.start()
            return
        runner = self.ScriptRunner(self, to_run, self._on_script_finished,
                                   self.is_script_running, as_admin=as_admin)
        self._run_dialogs[script.name] = runner

        def forget() -> None:
            if self._run_dialogs.get(script.name) is runner:
                del self._run_dialogs[script.name]

        runner.connect_closed(forget)

    def _on_script_finished(self, script: Script, code: int | None, note: str,
                            as_admin: bool = False) -> None:
        """A run window's script ended: log it, and report it while the window is open."""
        self.scripts.log_run(script.name, code, note, as_admin)
        if self._is_closed():
            return
        self.set_status(*script_result_status(script.name, code, note))

    def running_scripts(self) -> list:
        """The run windows whose script is still running."""
        return [r for r in self._run_dialogs.values() if r.running]

    def is_script_running(self, path: str) -> bool:
        return any(r.running and r.script.path == path for r in self._run_dialogs.values())

    def on_script_add(self) -> None:
        self._edit_script(None)

    def on_script_edit(self) -> None:
        script = self.selected_script()
        if script is not None:
            self._edit_script(script)

    def on_script_remove(self) -> None:
        script = self.selected_script()
        if script is None:
            return
        self._confirm(f"Remove “{script.name}”?",
                      "The script is only removed from the list; the file "
                      f"<tt>{self.markup_escape(script.path)}</tt> is kept.",
                      "_Remove", lambda: self._remove_script(script))

    def _remove_script(self, script: Script) -> None:
        try:
            msg = self.scripts.remove(script.name)
        except OSError as exc:
            self.set_status(f"Error: cannot save {self.scripts.config_file}: {exc}", "error")
            return
        self._populate_scripts()
        self.set_status(msg)

    def _save_edited_script(self, script: Script | None, result: tuple[str, str] | None) -> None:
        """Store what the Add (``script`` None) / Edit dialog returned; None: cancelled."""
        if result is None:
            self.set_status("Add script cancelled." if script is None else "Edit script cancelled.")
            return
        name, path = result
        try:
            msg = self.scripts.add_or_update(name, path, old_name=script.name if script else None)
        except OSError as exc:
            self.set_status(f"Error: cannot save {self.scripts.config_file}: {exc}", "error")
            return
        self._populate_scripts(select=name)
        self.set_status(msg, "success")
