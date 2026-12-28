"""Main window behaviour shared by the GTK and Qt frontends.

:class:`MainWindowLogic` is a mixin for both ``MainWindow`` classes.  It holds
what does not depend on the toolkit; the window provides the widgets and
implements :class:`lssm.windowhooks.WindowHooks`.
"""

from __future__ import annotations

from pathlib import Path
from typing import Callable

from . import fsutil
from .audit import AuditLog
from .config import Options
from .prefs import PrefsStore
from .refresh import ServiceRefresher
from .scriptslogic import ScriptsLogic
from .services import ServiceInfo, ServiceStore, journal, status, unit_suffix
from .uicommon import (AUTO_REFRESH_SECONDS, CONFIRMED_SERVICE_ACTIONS, GAP, UNIT_COLORS, active_color,
                       metric_texts, pin_result, scripts_count_text, service_action_cancelled,
                       service_action_question, service_action_result, service_action_running,
                       services_count_text, services_empty_text, unpin_result)

# Actions that need a selected service that has no action running.
SERVICE_CONTROL_ACTIONS = ("svc-toggle-active", "svc-restart", "svc-toggle-enabled")
# Actions that only need a selected service.
SERVICE_VIEW_ACTIONS = ("svc-pin", "svc-logs", "svc-status")
# Actions that need a selected script.
SCRIPT_ACTIONS = ("script-run", "script-run-admin", "script-edit", "script-remove")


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


class MainWindowLogic(ScriptsLogic):
    """Shared ``MainWindow`` behaviour, on top of what the window provides (``WindowHooks``).

    The window calls ``_init_logic()`` first, sets ``svc_view`` and
    ``scr_view`` (its lists) while it is built, and then calls ``_start()``.
    """

    def _init_logic(self, options: Options, settings: PrefsStore) -> None:
        self.options = options
        self.settings = settings
        self.paths = options.paths
        self.audit = AuditLog(self.paths.log_file, enabled=not options.no_log)
        self.services = ServiceStore(self.paths.config_file, self.audit)
        self._init_scripts(self.paths, self.audit)
        self.svc_view = self.scr_view = None  # until they are built
        self.query = ""
        self.busy: dict[str, str] = {}  # services with a running action -> that action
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
        name = (self.selected_service() if self.svc_view is not None and self.current_view == "services"
                else None)
        has_script = self.scr_view is not None and self.selected_script() is not None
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
            pin = f"{GAP}·{GAP}pinned" if self.services.is_pinned(name) else ""
            active = self._colored(f"● {esc(info.active)}", active_color(info.active) or "gray")
            unit = self._colored(esc(info.unit), UNIT_COLORS.get(info.unit, "gray"))
            metrics = f"{GAP} ".join(f"{self._dim(title, 0.7)} {text}" for title, text in
                                      zip(("CPU", "Memory", "PID"), metric_texts(info)))
            self._show_service_details(f"<b>{esc(name)}</b>{self._dim(unit_suffix(name) + pin, 0.6)}",
                                       info.description, f"{active}{GAP}{GAP}{unit}",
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
