"""Main window behaviour shared by the GTK and Qt frontends.

:class:`MainWindowLogic` is a mixin for both ``MainWindow`` classes.  It holds
what does not depend on the toolkit; the window provides the widgets and the
members listed in the class docstring.
"""

from __future__ import annotations

from pathlib import Path
from typing import Callable

from . import fsutil
from .audit import AuditLog
from .config import Options
from .prefs import PrefsStore
from .refresh import ServiceRefresher
from .scripts import Script, ScriptStore
from .services import ServiceInfo, ServiceStore, journal, status, unit_suffix
from .uicommon import (AUTO_REFRESH_SECONDS, C_ERROR, CONFIRMED_SERVICE_ACTIONS, UNIT_COLORS, active_color,
                       metric_texts, pin_result, script_result_status, scripts_count_text, scripts_empty_text,
                       service_action_cancelled, service_action_question, service_action_result,
                       service_action_running, services_count_text, services_empty_text, unpin_result)

# Actions that need a selected service that has no action running.
SERVICE_CONTROL_ACTIONS = ("svc-toggle-active", "svc-restart", "svc-toggle-enabled")
# Actions that only need a selected service.
SERVICE_VIEW_ACTIONS = ("svc-pin", "svc-logs", "svc-status")
# Actions that need a selected script.
SCRIPT_ACTIONS = ("script-run", "script-run-admin", "script-edit", "script-remove")

_GAP = "\u00a0\u00a0"  # between parts of the details; HTML would merge normal spaces


def service_buttons(info: ServiceInfo, pinned: bool) -> dict[str, tuple[str, str | None]]:
    """Label (with a ``_`` mnemonic) and icon name of the actions that depend
    on the selected service's state; None keeps the icon."""
    return {
        "svc-toggle-active": ("_Stop", "media-playback-stop") if info.is_active
        else ("_Start", "media-playback-start"),
        "svc-toggle-enabled": ("_Disable", "process-stop") if info.is_enabled
        else ("_Enable", "object-select"),
        "svc-pin": ("Un_pin" if pinned else "_Pin", None),
    }


class MainWindowLogic:
    """Shared ``MainWindow`` behaviour.

    The window calls ``_init_logic()`` first and ``_start()`` once its widgets
    exist.  It sets the class attributes ``TextViewer`` (its ``TextViewerDialog``), ``ScriptRunner``
    (its ``ScriptRunDialog``), ``markup_escape`` (escapes text for its
    markup) and ``_run_in_thread`` (its ``run_in_thread``).  It provides ``current_view``,
    ``selected_service()``, ``selected_script_name()``, ``set_status()``,
    ``_focus_current_list()``, ``_edit_script()``, and the hooks
    ``_confirm()``, ``_is_closed()``, ``_set_service_rows()``,
    ``_refresh_service_rows()``, ``_select_service_row()``,
    ``_set_script_rows()``, ``_select_script_row()``, ``_show_page()``,
    ``_show_service_details()``, ``_show_script_details()``, ``_dim()``,
    ``_colored()``, ``_defer()``, ``_set_action_enabled()``,
    ``_show_service_buttons()``, ``_show_refreshing()``,
    ``_run_auto_refresh()``, ``_show_counts()`` and ``_open_folder()``.

    ``_confirm(title, body, accept_label, on_accept, on_cancel=None)`` asks
    a yes/no question and calls one of the callbacks once it is answered.
    """

    TextViewer: type
    ScriptRunner: type
    markup_escape: Callable[[str], str]
    _run_in_thread: Callable

    def _init_logic(self, options: Options, settings: PrefsStore) -> None:
        self.options = options
        self.settings = settings
        self.paths = options.paths
        self.audit = AuditLog(self.paths.log_file, enabled=not options.no_log)
        self.services = ServiceStore(self.paths.config_file, self.audit)
        self.scripts = ScriptStore(self.paths.scripts_config_file, self.audit, self.paths.real_home)
        self.query = ""
        self.busy: dict[str, str] = {}  # services with a running action -> that action
        self._run_dialogs: dict = {}  # script name -> its ScriptRunner
        self._visible_services: tuple[list[str], list[str]] = ([], [])  # (pinned, system)
        self._service_rows: list[str | None] = []  # the same as rows; None: the divider
        self._initialized = False
        self._confirming_close = False
        self._refresher = ServiceRefresher(
            self.services, self._run_in_thread, on_busy=self._show_refreshing,
            on_done=self._on_services_refreshed, is_closed=self._is_closed)

    def _start(self, notice: str | None) -> None:
        """Load the lists; ``notice`` is shown once the services are there."""
        self.scripts.load()
        self._populate_scripts()
        self._update_actions()
        self.set_status("Loading services…", "info", busy=True)
        self.refresh_services(reload_units=True, then=lambda: self.set_status(
            notice or "Ready.", "warning" if notice else "info"))
        self._initialized = True

    # -- settings ---------------------------------------------------------
    def save_setting(self, **changes) -> None:
        error = self.settings.update(**changes)
        if error:
            self.set_status(f"Error: {error}", "error")

    def _set_auto_refresh(self, enabled: bool, save: bool = True) -> None:
        self._run_auto_refresh(enabled)
        if save:
            self.set_status(f"Auto-refresh every {AUTO_REFRESH_SECONDS} s enabled." if enabled
                            else "Auto-refresh disabled.")
            self.save_setting(auto_refresh=enabled)

    def on_open_config_dir(self) -> None:
        folder = self.paths.config_file.parent
        try:
            fsutil.ensure_dir(folder)
        except OSError as exc:
            self._show_open_error(folder, str(exc))
            return
        self._open_folder(folder)

    def _show_open_error(self, folder: Path, reason: str) -> None:
        self.set_status(f"Error: cannot open {folder}: {reason}", "error")

    # -- views ------------------------------------------------------------
    def _apply_query(self, query: str) -> None:
        if query == self.query:
            return
        self.query = query
        self._populate_services()
        self._populate_scripts()

    def _update_counts(self) -> None:
        if self.current_view == "services":
            pinned, system = self._visible_services
            text = services_count_text(len(pinned) + len(system), len(pinned), self.query)
        else:
            text = scripts_count_text(len(self.scripts.filtered(self.query)), len(self.scripts.scripts), self.query)
        self._show_counts(text)

    def on_refresh(self) -> None:
        if self.current_view == "scripts":
            self.scripts.load()
            self._populate_scripts()
            self.set_status("Scripts configuration refreshed.")
        else:
            self.set_status("Refreshing systemd cache…", busy=True)
            self.refresh_services(
                reload_units=True,
                then=lambda: self.set_status("Systemd cache and process metrics refreshed."))

    def _on_view_switched(self, *_a) -> None:
        if not self._initialized:
            return
        if self.current_view == "scripts":
            self.scripts.load()
            self._populate_scripts()
            self.set_status("Scripts view active.")
        else:
            self.set_status("Refreshing systemd cache…", busy=True)
            self.refresh_services(then=lambda: self.set_status("Services view active. Systemd cache refreshed."))
        self._update_actions()
        self._update_counts()
        self._defer(self._focus_current_list)

    def _update_actions(self) -> None:
        """Enable the actions that fit the selection; label the state-dependent ones."""
        # The views may not exist yet while the window is being built.
        # In the Scripts view the shortcuts must not act on the service selected in the hidden list.
        name = (self.selected_service() if hasattr(self, "svc_view") and self.current_view == "services"
                else None)
        has_script = hasattr(self, "scr_view") and self.selected_script() is not None
        for key in SERVICE_CONTROL_ACTIONS:
            self._set_action_enabled(key, name is not None and name not in self.busy)
        for key in SERVICE_VIEW_ACTIONS:
            self._set_action_enabled(key, name is not None)
        for key in SCRIPT_ACTIONS:
            self._set_action_enabled(key, has_script)
        if name is not None:
            info = self.services.get(name)
            if info.unit == "static" or info.is_missing:  # for static, "enable" does nothing but succeeds
                self._set_action_enabled("svc-toggle-enabled", False)
            if info.is_missing:  # its processes may still run: Stop stays available
                self._set_action_enabled("svc-restart", False)
                if not info.is_active:
                    self._set_action_enabled("svc-toggle-active", False)
            self._show_service_buttons(service_buttons(info, self.services.is_pinned(name)))

    # -- services: list and details ----------------------------------------
    def _populate_services(self) -> None:
        """Show the services that match the filter; the selection is kept if possible."""
        pinned, system = self.services.filtered(self.query)
        # Compare both parts: moving the pinned/system boundary can leave the
        # concatenated list unchanged while the divider row must move.
        if (pinned, system) != self._visible_services:
            selected = self.selected_service()
            self._visible_services = (pinned, system)
            self._service_rows = [*pinned, *([None] if pinned and system else []), *system]
            self._set_service_rows(self._service_rows)
            self._select_service(selected)
        else:
            self._refresh_service_rows()
        page = "loading" if not self._refresher.loaded else "list" if self._service_rows else "empty"
        self._show_page("services", page, *services_empty_text(self.query), bool(self.query))
        self._on_service_selected()
        self._update_counts()

    def _select_service(self, name: str | None) -> None:
        """Select ``name``, or the first service when it is not listed."""
        rows = self._service_rows
        if rows:  # the first row is never the divider
            self._select_service_row(rows.index(name) if name is not None and name in rows else 0)

    def _on_service_selected(self) -> None:
        name = self.selected_service()
        if name is None:
            self._show_service_details("No service selected", "", "", "")
        else:
            info, esc = self.services.get(name), self.markup_escape
            pin = f"{_GAP}·{_GAP}pinned" if self.services.is_pinned(name) else ""
            active = self._colored(f"● {esc(info.active)}", active_color(info.active) or "gray")
            unit = self._colored(esc(info.unit), UNIT_COLORS.get(info.unit, "gray"))
            metrics = f"{_GAP} ".join(f"{self._dim(title, 0.7)} {text}" for title, text in
                                      zip(("CPU", "Memory", "PID"), metric_texts(info)))
            self._show_service_details(f"<b>{esc(name)}</b>{self._dim(unit_suffix(name) + pin, 0.6)}",
                                       info.description, f"{active}{_GAP}{_GAP}{unit}",
                                       metrics if info.is_running else self._dim("Not running", 0.6))
        self._update_actions()

    # -- services: actions ------------------------------------------------
    def refresh_services(self, reload_units: bool = False, then: Callable[[], None] | None = None) -> None:
        """Re-query systemd in a worker thread (unit list too when ``reload_units``).

        Requests made while a refresh is running are merged and run afterwards.
        """
        self._refresher.request(reload_units, then)

    def _auto_refresh_tick(self) -> bool:
        if self.current_view == "services" and not self._refresher.running:
            self.refresh_services()
        return True  # GTK: keep the timer

    def _on_services_refreshed(self, error: BaseException | None) -> None:
        self._populate_services()
        if error is not None:
            self.set_status(f"Error: failed to query systemd: {error}", "error")

    def on_svc_action(self, action: str) -> None:
        """Run ``systemctl action`` on the selected service, asking first for stop/disable."""
        name = self.selected_service()
        if not name or name in self.busy:
            return
        if action in CONFIRMED_SERVICE_ACTIONS:
            title, body, accept = service_action_question(action, name, self.markup_escape)
            self._confirm(title, body, accept,
                          lambda: self._run_svc_action(name, action),
                          lambda: self.set_status(service_action_cancelled(action, name)))
        else:
            self._run_svc_action(name, action)

    def _run_svc_action(self, name: str, action: str) -> None:
        if name in self.busy:
            return
        self.busy[name] = action
        self._update_actions()
        self._refresh_service_rows()
        self.set_status(service_action_running(action, name), busy=True)

        def done(result, error) -> None:
            self.busy.pop(name, None)
            if self._is_closed():
                return
            self.set_status(*service_action_result(action, name, result, error))
            self.refresh_services()

        self._run_in_thread(lambda: self.services.execute(name, action), done)

    def _log_unfinished_actions(self) -> None:
        """Called when the window closes: the thread that logs the result ends with the app."""
        for name, action in self.busy.items():
            self.audit.log(action, name, "UNKNOWN", "The application was closed before systemctl finished")

    def on_svc_toggle_active(self) -> None:
        name = self.selected_service()
        if name:
            self.on_svc_action("stop" if self.services.get(name).is_active else "start")

    def on_svc_toggle_enabled(self) -> None:
        name = self.selected_service()
        if name:
            self.on_svc_action("disable" if self.services.get(name).is_enabled else "enable")

    def on_svc_pin_toggle(self) -> None:
        name = self.selected_service()
        if not name:
            return
        if self.services.is_pinned(name):
            self._svc_unpin(name)
        else:
            self._svc_pin(name)

    def _pin_selected(self) -> None:
        name = self.selected_service()
        if name:
            self._svc_pin(name)

    def _unpin_selected(self) -> None:
        name = self.selected_service()
        if name:
            self._svc_unpin(name)

    def _svc_pin(self, name: str) -> None:
        try:
            changed = self.services.pin(name)
        except OSError as exc:
            self.set_status(f"Error: cannot save {self.paths.config_file}: {exc}", "error")
            return
        self._populate_services()
        self._select_service(name)
        self.set_status(*pin_result(name, changed))

    def _svc_unpin(self, name: str) -> None:
        try:
            changed = self.services.unpin(name)
        except OSError as exc:
            self.set_status(f"Error: cannot save {self.paths.config_file}: {exc}", "error")
            return
        self._populate_services()
        self._select_service(name)
        self.set_status(*unpin_result(name, changed))

    def on_svc_logs(self) -> None:
        name = self.selected_service()
        if name:
            self.TextViewer(self, f"Journal: {name}", "journalctl -u " + name,
                            lambda n: journal(name, n), with_lines=True,
                            default_lines=self.settings.prefs.journal_lines,
                            scroll_to_end=True,
                            on_lines_changed=lambda n: self.save_setting(journal_lines=n))

    def on_svc_status(self) -> None:
        name = self.selected_service()
        if name:
            self.TextViewer(self, f"Status: {name}", "systemctl status " + name,
                            lambda _n: status(name))

    # -- config -----------------------------------------------------------
    def on_clear_config(self) -> None:
        files = [self.paths.config_file, self.paths.scripts_config_file]
        if not self.options.no_log:
            files.append(self.paths.log_file)
        listing = "\n".join(f"<tt>{self.markup_escape(str(f))}</tt>" for f in files)
        self._confirm("Delete config and log files?",
                      f"The following files will be deleted:\n{listing}\n\n"
                      "Pinned services and registered scripts will be lost.",
                      "_Delete", self._clear_config,
                      lambda: self.set_status("Clear cancelled by user."))

    def _clear_config(self) -> None:
        errors = []
        for delete in (self.services.delete_config, self.scripts.delete_config, self.audit.delete):
            try:
                delete()
            except OSError as exc:
                errors.append(str(exc))
        self.services.load_pinned()
        self._populate_services()
        self.scripts.load()
        self._populate_scripts()
        if errors:
            self.audit.log("CLEAR", "CONFIG_AND_LOGS", "FAILURE", "; ".join(errors))
            self.set_status(f"Error: not everything was deleted: {'; '.join(errors)}", "error")
            return
        self.audit.log("CLEAR", "CONFIG_AND_LOGS", "SUCCESS", "Deleted config and logs, reset to defaults")
        self.set_status("Config and log files deleted. Defaults re-initialized.", "success")

    def confirm_close(self, on_confirmed: Callable[[], None], restarting: bool = False) -> None:
        """Before quitting: confirm, terminate and log any running scripts, then call ``on_confirmed``.

        ``restarting`` words the question for Restart Application instead of Quit.

        Without running scripts ``on_confirmed`` is called right away; while
        the question is open, further calls do nothing.
        """
        running = self.running_scripts()
        if not running:
            on_confirmed()
            return
        if self._confirming_close:
            return
        self._confirming_close = True
        names = ", ".join(f"<b>{self.markup_escape(r.script.name)}</b>" for r in running)

        def stop_all() -> None:
            self._confirming_close = False
            for runner in self.running_scripts():  # as they are now, after the question
                runner.terminate()
            on_confirmed()

        def keep() -> None:
            self._confirming_close = False

        verb, button = ("Restarting", "_Stop and Restart") if restarting else ("Quitting", "_Stop and Quit")
        self._confirm("Scripts are still running", f"{verb} terminates {names}.", button, stop_all, keep)

    # -- scripts ----------------------------------------------------------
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
            missing = "" if script.exists else f"{_GAP} {self._colored('file not found', C_ERROR)}"
            self._show_script_details(f"<b>{esc(script.name)}</b>{_GAP} {self._dim(esc(script.path), 0.7)}{missing}")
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
