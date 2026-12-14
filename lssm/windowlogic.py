"""Main window behaviour shared by the GTK and Qt frontends.

:class:`MainWindowLogic` is a mixin for both ``MainWindow`` classes.  It holds
what does not depend on the toolkit; the window provides the widgets and the
members listed in the class docstring.
"""

from __future__ import annotations

from typing import Callable

from .scripts import Script
from .services import ServiceInfo, journal, status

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


class MainWindowLogic:
    """Shared ``MainWindow`` behaviour.

    The window sets ``services``, ``scripts``, ``settings``, ``paths``,
    ``query``, ``busy``, ``_run_dialogs``, ``_refresher`` and ``_initialized``,
    and the class attribute ``TextViewer`` (its ``TextViewerDialog``).  It
    provides ``current_view``, ``selected_service()``,
    ``selected_script_name()``, ``set_status()``, ``_populate_services()``,
    ``_populate_scripts()``, ``_select_service()``, ``_focus_current_list()``,
    ``on_svc_action()``, ``_edit_script()``, and the hooks ``_defer()``,
    ``_set_action_enabled()`` and ``_show_service_buttons()``.
    """

    TextViewer: type

    # -- settings ---------------------------------------------------------
    def save_setting(self, **changes) -> None:
        error = self.settings.update(**changes)
        if error:
            self.set_status(f"Error: {error}", "error")

    # -- views ------------------------------------------------------------
    def _apply_query(self, query: str) -> None:
        if query == self.query:
            return
        self.query = query
        self._populate_services()
        self._populate_scripts()

    def on_refresh(self) -> None:
        if self.current_view == "scripts":
            self.scripts.load()
            self._populate_scripts()
            self.set_status("Scripts configuration refreshed.")
        else:
            self.set_status("Refreshing systemd cache…", busy=True)
            self.refresh_services(then=lambda: self.set_status("Systemd cache and process metrics refreshed."))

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
        self._update_counts()
        self._defer(self._focus_current_list)

    def _update_actions(self) -> None:
        """Enable the actions that fit the selection; label the state-dependent ones."""
        # The views may not exist yet while the window is being built.
        name = self.selected_service() if hasattr(self, "svc_view") else None
        has_script = hasattr(self, "scr_view") and self.selected_script() is not None
        for key in SERVICE_CONTROL_ACTIONS:
            self._set_action_enabled(key, name is not None and name not in self.busy)
        for key in SERVICE_VIEW_ACTIONS:
            self._set_action_enabled(key, name is not None)
        for key in SCRIPT_ACTIONS:
            self._set_action_enabled(key, has_script)
        if name is not None:
            self._show_service_buttons(service_buttons(self.services.get(name),
                                                       self.services.is_pinned(name)))

    # -- services ---------------------------------------------------------
    def refresh_services(self, reload_units: bool = False, then: Callable[[], None] | None = None) -> None:
        """Re-query systemd in a worker thread (unit list too when ``reload_units``).

        Requests made while a refresh is running are merged and run afterwards.
        """
        self._refresher.request(reload_units, then)

    def _on_services_refreshed(self, error: BaseException | None) -> None:
        self._populate_services()
        if error is not None:
            self.set_status(f"Error: failed to query systemd: {error}", "error")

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

    def _svc_pin(self, name: str) -> None:
        try:
            msg = self.services.pin(name)
        except OSError as exc:
            self.set_status(f"Error: cannot save {self.paths.config_file}: {exc}", "error")
            return
        self._populate_services()
        self._select_service(name)
        self.set_status(msg, "success" if "pinned to top" in msg else "info")

    def _svc_unpin(self, name: str) -> None:
        try:
            msg = self.services.unpin(name)
        except OSError as exc:
            self.set_status(f"Error: cannot save {self.paths.config_file}: {exc}", "error")
            return
        self._populate_services()
        self._select_service(name)
        self.set_status(msg)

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

    # -- scripts ----------------------------------------------------------
    def selected_script(self) -> Script | None:
        name = self.selected_script_name()
        return self.scripts.find(name) if name else None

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
