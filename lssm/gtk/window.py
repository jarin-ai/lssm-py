"""Main application window."""

from __future__ import annotations

from typing import Callable

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
from gi.repository import Gdk, Gio, GLib, GObject, Gtk, Pango  # noqa: E402

from .. import APP_NAME  # noqa: E402
from .. import fsutil  # noqa: E402
from ..config import Options  # noqa: E402
from ..prefs import PrefsStore  # noqa: E402
from ..refresh import ServiceRefresher  # noqa: E402
from ..scripts import Script, ScriptStore  # noqa: E402
from ..services import ServiceStore, unit_suffix  # noqa: E402
from ..uicommon import (AUTO_REFRESH_SECONDS, C_ACCENT, C_ERROR, UNIT_COLORS,  # noqa: E402
                        active_color, audit_note, metric_texts, scripts_count_text, scripts_empty_text,
                        services_count_text, services_empty_text)
from ..windowlogic import MainWindowLogic  # noqa: E402
from . import dialogs  # noqa: E402
from .listview import CellUpdate, ListRow, ListView, text_cell  # noqa: E402

STATUS_ICONS = {
    "info": "dialog-information-symbolic",
    "success": "emblem-ok-symbolic",
    "warning": "dialog-warning-symbolic",
    "error": "dialog-error-symbolic",
}


def _icon_button(icon: str, label: str, tooltip: str, action: str) -> tuple[Gtk.Button, Gtk.Label, Gtk.Image]:
    image = Gtk.Image.new_from_icon_name(icon)
    text = Gtk.Label(label=label)
    box = Gtk.Box(spacing=6)
    box.append(image)
    box.append(text)
    button = Gtk.Button(action_name=action, tooltip_text=tooltip, child=box)
    return button, text, image


def _empty_state(icon: str, title: str, subtitle: str,
                 button: Gtk.Button | None = None) -> tuple[Gtk.Box, Gtk.Label, Gtk.Label]:
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12,
                  halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER)
    box.add_css_class("empty-state")
    image = Gtk.Image.new_from_icon_name(icon)
    image.set_pixel_size(96)
    image.add_css_class("dim-label")
    title_lbl = Gtk.Label(label=title)
    title_lbl.add_css_class("empty-title")
    sub_lbl = Gtk.Label(label=subtitle, wrap=True, justify=Gtk.Justification.CENTER)
    sub_lbl.add_css_class("dim-label")
    box.append(image)
    box.append(title_lbl)
    box.append(sub_lbl)
    if button is not None:
        button.set_halign(Gtk.Align.CENTER)
        button.set_margin_top(6)
        box.append(button)
    return box, title_lbl, sub_lbl


def _popover_at(menu: Gio.MenuModel, widget: Gtk.Widget, x: float, y: float) -> Gtk.PopoverMenu:
    """Show ``menu`` as a context menu at (x, y) in ``widget``'s coordinates.

    The popover is attached to the widget's parent: list widgets such as
    Gtk.ColumnView cannot host popover children (GTK reports a CSS node assertion).
    """
    parent = widget.get_parent()
    if hasattr(widget, "compute_point"):  # GTK >= 4.12
        from gi.repository import Graphene
        ok, point = widget.compute_point(parent, Graphene.Point().init(x, y))
        if ok:
            x, y = point.x, point.y
    else:
        x, y = widget.translate_coordinates(parent, x, y) or (x, y)
    popover = Gtk.PopoverMenu.new_from_model(menu)
    popover.set_parent(parent)
    popover.set_has_arrow(False)
    popover.set_halign(Gtk.Align.START)
    rect = Gdk.Rectangle()
    rect.x, rect.y, rect.width, rect.height = int(x), int(y), 1, 1
    popover.set_pointing_to(rect)
    # Unparent later: the chosen menu item activates its action after "closed".
    popover.connect("closed", lambda p: GLib.idle_add(p.unparent))
    popover.popup()
    return popover


def _set_label_markup(label: Gtk.Label, markup: str) -> None:
    """Set markup on a selectable label without the previous text's formatting.

    GTK 4.14 lays out a selectable label while its text changes, before the
    new markup's attributes are in place, and keeps that layout. The label then
    shows the new text with the old attributes ("<b>apache2</b>.service" followed
    by "<b>cups</b>.service" shows the bold "cups.se"). Setting the attributes
    after the text replaces that layout.
    """
    _ok, attrs, text, _accel = Pango.parse_markup(markup, -1, "\0")
    label.set_text(text)
    label.set_attributes(attrs)


class MainWindow(MainWindowLogic, Gtk.ApplicationWindow):
    TextViewer = dialogs.TextViewerDialog
    ScriptRunner = dialogs.ScriptRunDialog
    markup_escape = staticmethod(GLib.markup_escape_text)
    _run_in_thread = staticmethod(dialogs.run_in_thread)

    def __init__(self, app: Gtk.Application, options: Options, settings: PrefsStore,
                 notice: str | None = None) -> None:
        super().__init__(application=app, title=APP_NAME)
        self.options = options
        self.settings = settings
        self.paths = options.paths
        from ..audit import AuditLog
        self.audit = AuditLog(self.paths.log_file, enabled=not options.no_log)
        self.services = ServiceStore(self.paths.config_file, self.audit)
        self.scripts = ScriptStore(self.paths.scripts_config_file, self.audit, self.paths.real_home)

        self.query = ""
        self.busy: dict[str, str] = {}       # services with a running action -> that action
        self._run_dialogs: dict[str, dialogs.ScriptRunDialog] = {}
        self._initialized = False
        self._destroyed = False
        self._refresher = ServiceRefresher(
            self.services, dialogs.run_in_thread,
            on_busy=lambda running: self.refresh_btn.set_sensitive(not running),
            on_done=self._on_services_refreshed, is_closed=self._is_closed)
        self._auto_refresh_id = 0
        self._visible_services: tuple[list[str], list[str]] = ([], [])
        self._close_confirmed = False
        self._confirming_close = False

        prefs = settings.prefs
        # GTK 4 keeps the default size at the last non-maximized size.
        self.set_default_size(prefs.window_width, prefs.window_height)
        if prefs.window_maximized:
            self.maximize()
        self._maximized = prefs.window_maximized
        self.set_icon_name("preferences-system")
        self._build_actions()
        self._build_ui()
        self._set_resource_columns(prefs.show_resources, save=False)
        if prefs.auto_refresh:
            self._set_auto_refresh(True, save=False)
        self.connect("notify::maximized", self._on_maximized)
        keys = Gtk.EventControllerKey()
        keys.connect("key-pressed", self._on_key_press)
        self.add_controller(keys)
        self.connect("close-request", self._on_close_request)
        dialogs.connect_window_closed(self, self._on_closed)

        self.scripts.load()
        self._populate_scripts()
        self._update_actions()
        self.set_status("Loading services…", "info", busy=True)
        self.refresh_services(reload_units=True, then=lambda: self.set_status(
            notice or "Ready.", "warning" if notice else "info"))
        self._initialized = True
        # GTK 4 would otherwise focus the first focusable widget: a selectable label.
        self.set_focus(self.svc_view.widget)

    # ------------------------------------------------------------------
    # Actions
    # ------------------------------------------------------------------
    def _add_action(self, name: str, callback: Callable[[], None]) -> Gio.SimpleAction:
        action = Gio.SimpleAction.new(name, None)
        action.connect("activate", lambda *_: callback())
        self.add_action(action)
        return action

    def _add_toggle(self, name: str, initial: bool, callback: Callable[[bool], None]) -> Gio.SimpleAction:
        action = Gio.SimpleAction.new_stateful(name, None, GLib.Variant.new_boolean(initial))

        def on_change(act: Gio.SimpleAction, value: GLib.Variant) -> None:
            act.set_state(value)
            callback(value.get_boolean())

        action.connect("change-state", on_change)
        self.add_action(action)
        return action

    def _build_actions(self) -> None:
        a = self._add_action
        self.act = {
            "refresh": a("refresh", self.on_refresh),
            "search": a("search", self.open_search),
            "toggle-view": a("toggle-view", self.toggle_view),
            "clear-config": a("clear-config", self.on_clear_config),
            "svc-toggle-active": a("svc-toggle-active", self.on_svc_toggle_active),
            "svc-restart": a("svc-restart", lambda: self.on_svc_action("restart")),
            "svc-toggle-enabled": a("svc-toggle-enabled", self.on_svc_toggle_enabled),
            "svc-pin": a("svc-pin", self.on_svc_pin_toggle),
            "svc-logs": a("svc-logs", self.on_svc_logs),
            "svc-status": a("svc-status", self.on_svc_status),
            "script-run": a("script-run", self.on_script_run),
            "script-run-admin": a("script-run-admin", lambda: self.on_script_run(as_admin=True)),
            "script-add": a("script-add", self.on_script_add),
            "script-edit": a("script-edit", self.on_script_edit),
            "script-remove": a("script-remove", self.on_script_remove),
            "open-config-dir": a("open-config-dir", self.on_open_config_dir),
        }
        prefs = self.settings.prefs
        self.act["show-resources"] = self._add_toggle("show-resources", prefs.show_resources,
                                                      self._set_resource_columns)
        self.act["auto-refresh"] = self._add_toggle("auto-refresh", prefs.auto_refresh,
                                                    self._set_auto_refresh)

    # ------------------------------------------------------------------
    # UI construction
    # ------------------------------------------------------------------
    def _build_ui(self) -> None:
        # Header bar --------------------------------------------------
        header = Gtk.HeaderBar()
        self.set_titlebar(header)

        self.stack = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE, vexpand=True)
        switcher = Gtk.StackSwitcher(stack=self.stack)
        header.set_title_widget(switcher)
        self.switcher = switcher

        self.refresh_btn = Gtk.Button(icon_name="view-refresh-symbolic", action_name="win.refresh",
                                      tooltip_text="Refresh systemd cache / reload scripts (r, F5)")
        header.pack_start(self.refresh_btn)

        menu = Gio.Menu()
        view_section = Gio.Menu()
        view_section.append("Show _Resource Columns", "win.show-resources")
        view_section.append(f"_Auto-refresh every {AUTO_REFRESH_SECONDS} s", "win.auto-refresh")
        menu.append_section(None, view_section)
        theme_section = Gio.Menu()
        theme_section.append("Follow _System", "app.theme::system")
        theme_section.append("_Light", "app.theme::light")
        theme_section.append("_Dark", "app.theme::dark")
        menu.append_section("Theme", theme_section)
        toolkit_section = Gio.Menu()
        toolkit_section.append("_GTK", "app.toolkit::gtk")
        toolkit_section.append("_Qt", "app.toolkit::qt")
        toolkit_section.append("Restart _Application", "app.restart")
        menu.append_section("Toolkit (applies after restart)", toolkit_section)
        cfg_section = Gio.Menu()
        cfg_section.append("_Open Config Folder", "win.open-config-dir")
        cfg_section.append("_Clear Config & Logs…", "win.clear-config")
        menu.append_section(None, cfg_section)
        help_section = Gio.Menu()
        help_section.append("_Keyboard Shortcuts", "app.shortcuts")
        help_section.append("_About", "app.about")
        help_section.append("_Quit", "app.quit")
        menu.append_section(None, help_section)
        menu_btn = Gtk.MenuButton(menu_model=menu, icon_name="open-menu-symbolic",
                                  tooltip_text="Main menu")
        header.pack_end(menu_btn)

        self.search_btn = Gtk.ToggleButton(icon_name="edit-find-symbolic",
                                           tooltip_text="Search (f, /, Ctrl+F)")
        header.pack_end(self.search_btn)

        # Search bar ----------------------------------------------------
        self.search_entry = Gtk.SearchEntry(width_chars=40,
                                            placeholder_text="Filter by name, description or path…")
        self.search_entry.connect("search-changed", self._on_search_changed)
        self.search_entry.connect("activate", lambda *_: self._focus_current_list())
        self.search_entry.connect("stop-search", lambda *_: self.close_search())
        self.search_bar = Gtk.SearchBar(show_close_button=True, child=self.search_entry)
        self.search_bar.connect_entry(self.search_entry)
        self.search_bar.bind_property("search-mode-enabled", self.search_btn, "active",
                                      GObject.BindingFlags.BIDIRECTIONAL)
        self.search_bar.connect("notify::search-mode-enabled", self._on_search_mode)

        # Pages ---------------------------------------------------------
        self.stack.add_titled(self._build_services_page(), "services", "Services")
        self.stack.add_titled(self._build_scripts_page(), "scripts", "Scripts")
        self.stack.connect("notify::visible-child-name", self._on_view_switched)

        # Status bar ----------------------------------------------------
        self.status_icon = Gtk.Image()
        self.status_spinner = Gtk.Spinner(visible=False)
        self.status_label = Gtk.Label(xalign=0, ellipsize=Pango.EllipsizeMode.END, selectable=False,
                                      hexpand=True)
        self.counts_label = Gtk.Label(xalign=1)
        self.counts_label.add_css_class("dim-label")
        status_box = Gtk.Box(spacing=8)
        status_box.add_css_class("statusbar")
        status_box.append(self.status_spinner)
        status_box.append(self.status_icon)
        status_box.append(self.status_label)
        self.audit_label = Gtk.Label(visible=False)
        self.audit_label.add_css_class("dim-label" if self.options.no_log else "status-error")
        status_box.append(self.audit_label)
        status_box.append(self.counts_label)

        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        root.append(self.search_bar)
        root.append(self.stack)
        root.append(Gtk.Separator())
        root.append(status_box)
        self.set_child(root)

    # -- services page ----------------------------------------------------
    def _build_services_page(self) -> Gtk.Widget:
        view = ListView(self._popup_context_menu)
        view.selection.connect("selection-changed", self._on_service_selection_changed)
        view.widget.connect("activate", self._on_service_activated)
        self.svc_view = view

        col = view.add_column

        def metric(title: str, min_width: int, update: CellUpdate) -> Gtk.ColumnViewColumn:
            """A right-aligned numeric column (header included)."""
            return col(title, text_cell(min_width=min_width, xalign=1.0), update, align_end=True)

        col("", lambda: Gtk.Image(icon_name="view-pin-symbolic"), self._cell_pin,
            fixed_width=28, resizable=False)
        col("Service", text_cell(min_width=200), self._cell_name, fixed_width=240)
        col("State", text_cell(min_width=110), self._cell_active)
        col("Startup", text_cell(min_width=90), self._cell_unit)
        self.res_columns = [
            metric("CPU", 60, self._cell_cpu),
            metric("Memory", 80, self._cell_mem),
            metric("PID", 60, self._cell_pid),
        ]
        col("Description", text_cell(min_width=200), self._cell_desc, expand=True)

        scrolled = Gtk.ScrolledWindow(hexpand=True, vexpand=True, child=view.widget)

        # Empty / loading states
        self.svc_stack = Gtk.Stack(vexpand=True)
        loading = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12,
                          halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER)
        spinner = Gtk.Spinner(spinning=True)
        spinner.set_size_request(32, 32)
        loading.append(spinner)
        loading.append(Gtk.Label(label="Querying systemd…"))
        self.svc_empty_btn = Gtk.Button(label="Clear Search")
        self.svc_empty_btn.connect("clicked", lambda *_: self.close_search())
        empty, self.svc_empty_title, self.svc_empty_sub = _empty_state(
            "edit-find-symbolic", "", "", self.svc_empty_btn)
        self.svc_stack.add_named(loading, "loading")
        self.svc_stack.add_named(scrolled, "list")
        self.svc_stack.add_named(empty, "empty")

        # Details panel
        self.d_name = Gtk.Label(xalign=0, selectable=True, ellipsize=Pango.EllipsizeMode.END)
        self.d_name.add_css_class("details-title")
        self.d_desc = Gtk.Label(xalign=0, selectable=True, ellipsize=Pango.EllipsizeMode.END)
        self.d_desc.add_css_class("dim-label")
        self.d_metrics = Gtk.Label(xalign=1, selectable=True)
        self.d_badges = Gtk.Label(xalign=1)
        left = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, hexpand=True)
        left.append(self.d_name)
        left.append(self.d_desc)
        right = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        right.append(self.d_badges)
        right.append(self.d_metrics)
        details = Gtk.Box(spacing=18)
        details.add_css_class("details")
        details.append(left)
        details.append(right)

        # Action bar
        bar = Gtk.ActionBar()
        self.btn_active, self.btn_active_lbl, self.btn_active_img = _icon_button(
            "media-playback-start-symbolic", "Start", "Start / stop the service (Ctrl+Enter)",
            "win.svc-toggle-active")
        btn_restart, _, _ = _icon_button("view-refresh-symbolic", "Restart",
                                         "Restart the service (Ctrl+R)", "win.svc-restart")
        self.btn_enabled, self.btn_enabled_lbl, self.btn_enabled_img = _icon_button(
            "object-select-symbolic", "Enable", "Enable / disable start at boot (Ctrl+E)",
            "win.svc-toggle-enabled")
        lifecycle = Gtk.Box()
        lifecycle.add_css_class("linked")
        lifecycle.append(self.btn_active)
        lifecycle.append(btn_restart)
        bar.pack_start(lifecycle)
        bar.pack_start(self.btn_enabled)

        self.btn_pin, self.btn_pin_lbl, _ = _icon_button(
            "view-pin-symbolic", "Pin", "Pin to / unpin from the top of the list (a / x)", "win.svc-pin")
        btn_logs, _, _ = _icon_button("text-x-generic-symbolic", "Logs",
                                      "Show journalctl logs (j)", "win.svc-logs")
        btn_status, _, _ = _icon_button("dialog-information-symbolic", "Status",
                                        "Show systemctl status (i, Enter)", "win.svc-status")
        inspect = Gtk.Box()
        inspect.add_css_class("linked")
        inspect.append(btn_logs)
        inspect.append(btn_status)
        bar.pack_end(inspect)
        bar.pack_end(self.btn_pin)

        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        page.append(self.svc_stack)
        page.append(Gtk.Separator())
        page.append(details)
        page.append(bar)
        return page

    # -- scripts page -----------------------------------------------------
    def _build_scripts_page(self) -> Gtk.Widget:
        view = ListView(self._popup_context_menu)
        view.selection.connect("selection-changed", lambda *_: self._on_script_selected())
        view.widget.connect("activate", lambda *_: self.on_script_run())
        # Capture phase: Shift+Enter must be seen before the list's own key bindings.
        keys = Gtk.EventControllerKey(propagation_phase=Gtk.PropagationPhase.CAPTURE)
        keys.connect("key-pressed", self._on_scripts_key_press)
        view.widget.add_controller(keys)
        self.scr_view = view

        col = view.add_column
        col("", Gtk.Image, self._cell_script_icon, fixed_width=28, resizable=False)
        col("Script", text_cell(min_width=200), self._cell_script_name)
        col("Path", text_cell(ellipsize=Pango.EllipsizeMode.MIDDLE),
            self._cell_script_path, expand=True)

        scrolled = Gtk.ScrolledWindow(hexpand=True, vexpand=True, child=view.widget)

        add_btn = Gtk.Button(label="_Add Script…", use_underline=True, action_name="win.script-add")
        add_btn.add_css_class("suggested-action")
        none, self.scr_empty_title, self.scr_empty_sub = _empty_state(
            "utilities-terminal-symbolic", "", "", add_btn)
        self.scr_empty_btn = add_btn
        self.scr_stack = Gtk.Stack(vexpand=True)
        self.scr_stack.add_named(scrolled, "list")
        self.scr_stack.add_named(none, "empty")

        self.s_details = Gtk.Label(xalign=0, selectable=True, ellipsize=Pango.EllipsizeMode.MIDDLE,
                                   hexpand=True)
        details = Gtk.Box()
        details.add_css_class("details")
        details.append(self.s_details)

        bar = Gtk.ActionBar()
        run_btn, _, _ = _icon_button("media-playback-start-symbolic", "Run",
                                     "Run the selected script (Enter)", "win.script-run")
        run_btn.add_css_class("suggested-action")
        admin_btn, _, _ = _icon_button("dialog-password-symbolic", "Run as Admin",
                                       "Run the selected script as administrator with sudo "
                                       "(Shift+Enter)", "win.script-run-admin")
        run_group = Gtk.Box()
        run_group.add_css_class("linked")
        run_group.append(run_btn)
        run_group.append(admin_btn)
        bar.pack_start(run_group)
        add, _, _ = _icon_button("list-add-symbolic", "Add…", "Add a script (a)", "win.script-add")
        edit, _, _ = _icon_button("document-edit-symbolic", "Edit…", "Edit the selected script",
                                  "win.script-edit")
        remove, _, _ = _icon_button("user-trash-symbolic", "Remove",
                                    "Remove the selected script from config (x, Delete)",
                                    "win.script-remove")
        group = Gtk.Box()
        group.add_css_class("linked")
        for b in (add, edit, remove):
            group.append(b)
        bar.pack_end(group)

        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        page.append(self.scr_stack)
        page.append(Gtk.Separator())
        page.append(details)
        page.append(bar)
        return page

    # ------------------------------------------------------------------
    # Cell contents
    # ------------------------------------------------------------------
    def _cell_pin(self, image: Gtk.Image, row: ListRow, _selected: bool) -> None:
        image.set_visible(not row.separator and self.services.is_pinned(row.name))

    @staticmethod
    def _styled(label: Gtk.Label, selected: bool, text: str, color: str | None = None,
                alpha: int | None = None, bold: bool = False) -> None:
        """Set label markup; colours are dropped on the selected row for contrast."""
        attrs = ""
        if not selected:
            if color:
                attrs += f' foreground="{color}"'
            if alpha:
                attrs += f' alpha="{alpha}%"'
        if bold:
            attrs += ' weight="bold"'
        esc = GLib.markup_escape_text(text)
        label.set_markup(f"<span{attrs}>{esc}</span>" if attrs else esc)

    def _cell_name(self, label: Gtk.Label, row: ListRow, selected: bool) -> None:
        if row.separator:
            label.set_markup('<small><span alpha="55%">▲ pinned · systemctl ▼</span></small>')
        elif self.services.is_pinned(row.name):
            self._styled(label, selected, row.name, C_ACCENT, bold=True)
        else:
            self._styled(label, selected, row.name)

    def _cell_active(self, label: Gtk.Label, row: ListRow, selected: bool) -> None:
        if row.separator:
            label.set_text("")
            return
        if row.name in self.busy:
            self._styled(label, selected, "◌ working…", alpha=60)
            return
        info = self.services.get(row.name)
        color = active_color(info.active)
        if color:
            self._styled(label, selected, f"● {info.active}", color, bold=info.active == "failed")
        else:
            self._styled(label, selected, f"○ {info.active}", alpha=55)

    def _cell_unit(self, label: Gtk.Label, row: ListRow, selected: bool) -> None:
        if row.separator:
            label.set_text("")
            return
        info = self.services.get(row.name)
        color = UNIT_COLORS.get(info.unit)
        self._styled(label, selected, info.unit, color, alpha=None if color else 55)

    def _metric_cell(self, label: Gtk.Label, row: ListRow, index: int) -> None:
        label.set_text("" if row.separator else metric_texts(self.services.get(row.name))[index])

    def _cell_cpu(self, label: Gtk.Label, row: ListRow, _selected: bool) -> None:
        self._metric_cell(label, row, 0)

    def _cell_mem(self, label: Gtk.Label, row: ListRow, _selected: bool) -> None:
        self._metric_cell(label, row, 1)

    def _cell_pid(self, label: Gtk.Label, row: ListRow, _selected: bool) -> None:
        self._metric_cell(label, row, 2)

    def _cell_desc(self, label: Gtk.Label, row: ListRow, selected: bool) -> None:
        if row.separator:
            label.set_text("")
            return
        self._styled(label, selected, self.services.get(row.name).description, alpha=70)

    def _cell_script_icon(self, image: Gtk.Image, row: ListRow, _selected: bool) -> None:
        image.set_from_icon_name("utilities-terminal-symbolic" if row.exists else "dialog-warning-symbolic")

    def _cell_script_name(self, label: Gtk.Label, row: ListRow, _selected: bool) -> None:
        label.set_markup(f"<b>{GLib.markup_escape_text(row.name)}</b>")

    def _cell_script_path(self, label: Gtk.Label, row: ListRow, _selected: bool) -> None:
        esc = GLib.markup_escape_text(row.path)
        if row.exists:
            label.set_markup(f'<span alpha="70%">{esc}</span>')
        else:
            label.set_markup(f'<span foreground="{C_ERROR}">{esc}  (missing)</span>')

    # ------------------------------------------------------------------
    # Status bar
    # ------------------------------------------------------------------
    def set_status(self, text: str, kind: str = "info", busy: bool = False) -> None:
        self.status_label.set_text(text)
        for k in STATUS_ICONS:
            self.status_label.remove_css_class(f"status-{k}")
        self.status_label.add_css_class(f"status-{kind}")
        if busy:
            self.status_icon.set_visible(False)
            self.status_spinner.set_visible(True)
            self.status_spinner.start()
        else:
            self.status_spinner.stop()
            self.status_spinner.set_visible(False)
            self.status_icon.set_from_icon_name(STATUS_ICONS.get(kind, STATUS_ICONS["info"]))
            self.status_icon.set_visible(True)
        note, tooltip = audit_note(self.audit)  # every action ends with a status
        self.audit_label.set_text(note)
        self.audit_label.set_tooltip_text(tooltip)
        self.audit_label.set_visible(bool(note))

    def _update_counts(self) -> None:
        if self.current_view == "services":
            pinned, system = self._visible_services
            text = services_count_text(len(pinned) + len(system), len(pinned), self.query)
        else:
            text = scripts_count_text(self.scr_view.store.get_n_items(), len(self.scripts.scripts), self.query)
        self.counts_label.set_text(text)

    # ------------------------------------------------------------------
    # Services: data
    # ------------------------------------------------------------------
    @property
    def current_view(self) -> str:
        return self.stack.get_visible_child_name() or "services"

    def _populate_services(self) -> None:
        pinned, system = self.services.filtered(self.query)
        visible = pinned + system
        # Compare both parts: moving the pinned/system boundary can leave the
        # concatenated list unchanged while the divider row must move.
        if (pinned, system) != self._visible_services:
            selected = self.selected_service()
            self._visible_services = (pinned, system)
            rows = [ListRow(name) for name in pinned]
            if pinned and system:
                rows.append(ListRow("", separator=True))
            rows += [ListRow(name) for name in system]
            self.svc_view.set_rows(rows)
            self._select_service(selected or (visible[0] if visible else None))
        else:
            self.svc_view.refresh()

        if not self._refresher.loaded:
            self.svc_stack.set_visible_child_name("loading")
        else:
            title, subtitle = services_empty_text(self.query)
            self.svc_empty_title.set_text(title)
            self.svc_empty_sub.set_text(subtitle)
            self.svc_empty_btn.set_visible(bool(self.query))
            self.svc_stack.set_visible_child_name("list" if visible else "empty")
        self._on_service_selected()
        self._update_counts()

    def _select_service(self, name: str | None) -> None:
        """Select ``name``, or the first service when it is not listed."""
        if self.svc_view.store.get_n_items():  # the first row is never the divider
            position = next((i for i, row in enumerate(self.svc_view.store)
                             if row.name == name and not row.separator), 0)
            self.svc_view.select(position)

    def _on_service_selection_changed(self, selection: Gtk.SingleSelection,
                                      position: int, n_items: int) -> None:
        selected = selection.get_selected()
        if self.svc_view.is_divider(selected):
            # However the selection got here (arrows, Page Up/Down, Home/End, a
            # click), step over the divider in the direction of travel. The
            # changed range starts at the divider only when the selection moved
            # up onto it. Deferred: the list is still moving its cursor; high
            # priority: before the redraw.
            step = -1 if position == selected and n_items > 1 else 1
            GLib.idle_add(self._skip_divider, selected, step, priority=GLib.PRIORITY_HIGH_IDLE)
            return  # keep the details of the previous service meanwhile
        self._on_service_selected()

    def _skip_divider(self, position: int, step: int) -> bool:
        # The divider is never the first or last row: position + step is a service.
        if self.svc_view.selection.get_selected() == position and self.svc_view.is_divider(position):
            self.svc_view.select(position + step)
        return GLib.SOURCE_REMOVE

    def _on_service_activated(self, _view, position: int) -> None:
        if not self.svc_view.is_divider(position):
            self.on_svc_status()

    def selected_service(self) -> str | None:
        row = self.svc_view.selected_row
        if row is None or row.separator:
            return None
        return row.name

    def _on_service_selected(self) -> None:
        name = self.selected_service()
        if name is None:
            _set_label_markup(self.d_name, "No service selected")
            self.d_desc.set_text("")
            self.d_badges.set_text("")
            _set_label_markup(self.d_metrics, "")
        else:
            info = self.services.get(name)
            esc = GLib.markup_escape_text
            pin = "  ·  pinned" if self.services.is_pinned(name) else ""
            _set_label_markup(self.d_name, f"<b>{esc(name)}</b><span alpha='60%'>{unit_suffix(name)}{pin}</span>")
            self.d_desc.set_text(info.description)
            a_col = active_color(info.active) or "gray"
            u_col = UNIT_COLORS.get(info.unit, "gray")
            self.d_badges.set_markup(
                f"<span foreground='{a_col}'>● {esc(info.active)}</span>    "
                f"<span foreground='{u_col}'>{esc(info.unit)}</span>")
            if info.is_running:
                cpu, memory, pid = metric_texts(info)
                _set_label_markup(
                    self.d_metrics,
                    f"<span alpha='70%'>CPU</span> {cpu}   "
                    f"<span alpha='70%'>Memory</span> {memory}   "
                    f"<span alpha='70%'>PID</span> {pid}")
            else:
                _set_label_markup(self.d_metrics, "<span alpha='60%'>Not running</span>")
        self._update_actions()

    # ------------------------------------------------------------------
    # Scripts: data
    # ------------------------------------------------------------------
    def _populate_scripts(self, select: str | None = None) -> None:
        selected = select or self.selected_script_name()
        visible = self.scripts.filtered(self.query)
        self.scr_view.set_rows([ListRow(s.name, s.path, exists=s.exists) for s in visible])
        if visible:
            self.scr_stack.set_visible_child_name("list")
            position = next((i for i, s in enumerate(visible) if s.name == selected), 0)
            self.scr_view.select(position)
        else:
            self.scr_stack.set_visible_child_name("empty")
            title, subtitle = scripts_empty_text(len(self.scripts.scripts), self.scripts.config_file)
            self.scr_empty_title.set_text(title)
            self.scr_empty_sub.set_text(subtitle)
            self.scr_empty_btn.set_visible(not self.scripts.scripts)
        self._on_script_selected()
        self._update_counts()

    def selected_script_name(self) -> str | None:
        row = self.scr_view.selected_row
        return row.name if row is not None else None

    def _on_script_selected(self) -> None:
        script = self.selected_script()
        if script is None:
            _set_label_markup(self.s_details, "<span alpha='60%'>No script selected</span>")
        else:
            esc = GLib.markup_escape_text
            state = "" if script.exists else f"   <span foreground='{C_ERROR}'>file not found</span>"
            _set_label_markup(self.s_details, f"<b>{esc(script.name)}</b>   "
                                              f"<span alpha='70%'>{esc(script.path)}</span>{state}")
        self._update_actions()

    # ------------------------------------------------------------------
    # Action sensitivity / labels (hooks of MainWindowLogic._update_actions)
    # ------------------------------------------------------------------
    def _set_action_enabled(self, key: str, enabled: bool) -> None:
        self.act[key].set_enabled(enabled)

    def _show_service_buttons(self, buttons: dict[str, tuple[str, str | None]]) -> None:
        widgets = {"svc-toggle-active": (self.btn_active_lbl, self.btn_active_img),
                   "svc-toggle-enabled": (self.btn_enabled_lbl, self.btn_enabled_img),
                   "svc-pin": (self.btn_pin_lbl, None)}
        for key, (text, icon) in buttons.items():
            label, image = widgets[key]
            label.set_text(text.replace("_", ""))  # the action bar has no mnemonics
            if icon is not None and image is not None:
                image.set_from_icon_name(f"{icon}-symbolic")

    def _defer(self, callback: Callable[[], object]) -> None:
        """Call ``callback`` once the main loop is idle."""
        GLib.idle_add(lambda: (callback(), GLib.SOURCE_REMOVE)[1])

    # ------------------------------------------------------------------
    # View switching & search
    # ------------------------------------------------------------------
    def toggle_view(self) -> None:
        self.stack.set_visible_child_name("scripts" if self.current_view == "services" else "services")

    def _focus_current_list(self) -> bool:
        (self.scr_view if self.current_view == "scripts" else self.svc_view).widget.grab_focus()
        return False

    def open_search(self) -> None:
        self.search_bar.set_search_mode(True)
        self.search_entry.grab_focus()

    def close_search(self) -> None:
        had_query = bool(self.query)
        self.search_entry.set_text("")
        self._apply_query("")
        self.search_bar.set_search_mode(False)
        self._focus_current_list()
        if had_query:
            self.set_status("Search filter cleared.")

    def _on_search_mode(self, *_a) -> None:
        if not self.search_bar.get_search_mode() and self.query:
            self.search_entry.set_text("")
            self._apply_query("")

    def _on_search_changed(self, entry: Gtk.SearchEntry) -> None:
        self._apply_query(entry.get_text().strip())

    # ------------------------------------------------------------------
    # Global actions
    # ------------------------------------------------------------------
    def _set_resource_columns(self, visible: bool, save: bool = True) -> None:
        for column in self.res_columns:
            column.set_visible(visible)
        if save:
            self.save_setting(show_resources=visible)

    def _set_auto_refresh(self, enabled: bool, save: bool = True) -> None:
        if self._auto_refresh_id:
            GLib.source_remove(self._auto_refresh_id)
            self._auto_refresh_id = 0
        if enabled:
            self._auto_refresh_id = GLib.timeout_add_seconds(AUTO_REFRESH_SECONDS, self._auto_refresh_tick)
        if save:
            self.set_status(f"Auto-refresh every {AUTO_REFRESH_SECONDS} s enabled." if enabled
                            else "Auto-refresh disabled.")
            self.save_setting(auto_refresh=enabled)

    # ------------------------------------------------------------------
    # Persistent settings
    # ------------------------------------------------------------------
    def _on_maximized(self, *_a) -> None:
        # Tracked while mapped, so unmapping during destroy cannot reset it.
        if self.get_mapped():
            self._maximized = self.is_maximized()

    def _save_geometry(self) -> None:
        # GTK 4 updates the default size on resize, but not while maximized or
        # tiled, so it is the size to restore.
        width, height = self.get_default_size()
        prefs = self.settings.prefs
        self.save_setting(window_maximized=self._maximized,
                          window_width=width if width > 0 else prefs.window_width,
                          window_height=height if height > 0 else prefs.window_height)

    def on_open_config_dir(self) -> None:
        folder = self.paths.config_file.parent
        try:
            fsutil.ensure_dir(folder)
        except OSError as exc:
            self.set_status(f"Error: cannot open {folder}: {exc}", "error")
            return
        if not hasattr(Gtk, "FileLauncher"):  # GTK < 4.10
            Gtk.show_uri(self, folder.as_uri(), Gdk.CURRENT_TIME)
            return

        def launched(launcher: Gtk.FileLauncher, result: Gio.AsyncResult) -> None:
            try:
                launcher.launch_finish(result)
            except GLib.Error as exc:
                if not exc.matches(Gtk.dialog_error_quark(), Gtk.DialogError.DISMISSED):
                    self.set_status(f"Error: cannot open {folder}: {exc.message}", "error")

        Gtk.FileLauncher.new(Gio.File.new_for_path(str(folder))).launch(self, None, launched)

    # ------------------------------------------------------------------
    # Hooks of MainWindowLogic's service, config and script actions
    # ------------------------------------------------------------------
    def _confirm(self, title: str, body: str, accept_label: str,
                 on_accept: Callable[[], None], on_cancel: Callable[[], None] | None = None) -> None:
        dialogs.confirm(self, title, body, accept_label, on_accept, on_cancel)

    def _is_closed(self) -> bool:
        return self._destroyed

    def _refresh_service_rows(self) -> None:
        self.svc_view.refresh()

    # ------------------------------------------------------------------
    # Script actions
    # ------------------------------------------------------------------
    def _on_close_request(self, *_a) -> bool:
        """``True`` keeps the window open while the user decides about running scripts."""
        if self._close_confirmed or not self.running_scripts():
            return False

        def close_now() -> None:
            self._close_confirmed = True
            self.close()

        self.confirm_close(close_now)
        return True

    def _on_scripts_key_press(self, _ctrl, keyval: int, _keycode: int, state) -> bool:
        """Shift+Enter in the scripts list runs the script as administrator."""
        mods = state & Gtk.accelerator_get_default_mod_mask()
        if (keyval in (Gdk.KEY_Return, Gdk.KEY_KP_Enter, Gdk.KEY_ISO_Enter)
                and mods == Gdk.ModifierType.SHIFT_MASK):
            action = self.act["script-run-admin"]
            if action.get_enabled():
                action.activate(None)
            return True
        return False

    def _edit_script(self, script: Script | None) -> None:
        dialogs.ScriptEditDialog(self, self.scripts, self.paths.real_home, script,
                                 lambda result: self._save_edited_script(script, result))

    # ------------------------------------------------------------------
    # Context menu
    # ------------------------------------------------------------------
    def _popup_context_menu(self, view: ListView, x: float, y: float) -> None:
        menu = Gio.Menu()
        if view is self.svc_view:
            name = self.selected_service()
            if name is None:
                return
            info = self.services.get(name)
            life = Gio.Menu()
            life.append("Stop" if info.is_active else "Start", "win.svc-toggle-active")
            life.append("Restart", "win.svc-restart")
            life.append("Disable" if info.is_enabled else "Enable", "win.svc-toggle-enabled")
            menu.append_section(None, life)
            insp = Gio.Menu()
            insp.append("Show Status", "win.svc-status")
            insp.append("Show Logs", "win.svc-logs")
            menu.append_section(None, insp)
            pin = Gio.Menu()
            pin.append("Unpin" if self.services.is_pinned(name) else "Pin to Top", "win.svc-pin")
            menu.append_section(None, pin)
        else:
            if self.selected_script() is not None:
                top = Gio.Menu()
                top.append("Run", "win.script-run")
                top.append("Run as Administrator", "win.script-run-admin")
                top.append("Edit…", "win.script-edit")
                top.append("Remove", "win.script-remove")
                menu.append_section(None, top)
            more = Gio.Menu()
            more.append("Add Script…", "win.script-add")
            menu.append_section(None, more)

        _popover_at(menu, view.widget, x, y)

    # ------------------------------------------------------------------
    # Keyboard: single-letter shortcuts from the TUI (when not typing)
    # ------------------------------------------------------------------
    def _on_key_press(self, _ctrl, keyval: int, _keycode: int, state) -> bool:
        if isinstance(self.get_focus(), Gtk.Editable):  # typing in the search entry
            return False
        mods = state & Gtk.accelerator_get_default_mod_mask()
        if mods & ~Gdk.ModifierType.SHIFT_MASK:
            return False
        key = Gdk.keyval_to_lower(keyval)
        services = self.current_view == "services"
        app = self.get_application()

        def act(name: str) -> None:
            action = self.act.get(name)
            if action is not None and action.get_enabled():
                action.activate(None)

        if key == Gdk.KEY_q:
            app.activate_action("quit", None)
        elif key in (Gdk.KEY_h, Gdk.KEY_question):
            app.activate_action("shortcuts", None)
        elif key == Gdk.KEY_s:
            self.toggle_view()
        elif key in (Gdk.KEY_f, Gdk.KEY_slash):
            self.open_search()
        elif key == Gdk.KEY_r:
            act("refresh")
        elif key == Gdk.KEY_c:
            act("clear-config")
        elif key == Gdk.KEY_d:
            state = self.act["show-resources"].get_state().get_boolean()
            self.act["show-resources"].change_state(GLib.Variant.new_boolean(not state))
        elif key == Gdk.KEY_p:
            button = self.switcher.get_first_child()
            if button is not None and not services:
                button = button.get_next_sibling() or button
            if button is not None:
                button.grab_focus()
        elif key == Gdk.KEY_Escape:
            if self.query or self.search_bar.get_search_mode():
                self.close_search()
            else:
                self._focus_current_list()
        elif key == Gdk.KEY_a:
            if services:
                self._pin_selected()
            else:
                act("script-add")
        elif key in (Gdk.KEY_x, Gdk.KEY_Delete):
            if services:
                self._unpin_selected()
            else:
                act("script-remove")
        elif key == Gdk.KEY_j and services:
            act("svc-logs")
        elif key == Gdk.KEY_i and services:
            act("svc-status")
        else:
            return False
        return True

    def _on_closed(self) -> None:
        self._destroyed = True  # results of a refresh still running are dropped
        self._log_unfinished_actions()
        self._save_geometry()
        if self._auto_refresh_id:
            GLib.source_remove(self._auto_refresh_id)
            self._auto_refresh_id = 0
