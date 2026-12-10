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
from ..scripts import Script, ScriptStore  # noqa: E402
from ..services import (ServiceStore, list_unit_files, merge_names,  # noqa: E402
                        past_tense, query_services)
from ..uicommon import (AUTO_REFRESH_SECONDS, C_ACCENT, C_ERROR, TERMINATED_NOTE,  # noqa: E402
                        UNIT_COLORS, active_color)
from . import dialogs  # noqa: E402

STATUS_ICONS = {
    "info": "dialog-information-symbolic",
    "success": "emblem-ok-symbolic",
    "warning": "dialog-warning-symbolic",
    "error": "dialog-error-symbolic",
}

# Services list model columns
COL_NAME, COL_SEP = 0, 1
# Scripts list model columns
SCOL_NAME, SCOL_PATH = 0, 1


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

    The popover is attached to the widget's parent: a Gtk.TreeView cannot
    host popover children (GTK reports a CSS node assertion).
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


class MainWindow(Gtk.ApplicationWindow):
    def __init__(self, app: Gtk.Application, options: Options, settings: PrefsStore,
                 notice: str | None = None) -> None:
        super().__init__(application=app, title=APP_NAME)
        self.options = options
        self.settings = settings
        self.paths = options.paths
        from ..audit import AuditLog
        self.audit = AuditLog(self.paths.log_file, enabled=not options.no_log)
        self.services = ServiceStore(self.paths.config_file, self.audit)
        self.scripts = ScriptStore(self.paths.scripts_config_file, self.audit)

        self.query = ""
        self.busy: set[str] = set()          # services with a running action
        self._run_dialogs: dict[str, dialogs.ScriptRunDialog] = {}
        self._refreshing = False
        self._pending_reload = False
        self._pending_thens: list[Callable[[], None]] = []
        self._initialized = False
        self._loaded = False
        self._auto_refresh_id = 0
        self._visible_services: tuple[list[str], list[str]] = ([], [])
        self._pinned_count = 0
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
        self.connect("destroy", self._on_destroy)

        self.scripts.load()
        self._populate_scripts()
        self._update_actions()
        self.set_status("Loading services…", "info", busy=True)
        self.refresh_services(reload_units=True, then=lambda: self.set_status(
            notice or "Ready.", "warning" if notice else "info"))
        self._initialized = True
        # GTK 4 would otherwise focus the first focusable widget: a selectable label.
        self.set_focus(self.svc_view)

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
        if self.options.no_log:
            nolog = Gtk.Label(label="audit log off")
            nolog.add_css_class("dim-label")
            nolog.set_tooltip_text("Started with --no-log: actions are not written to the audit log")
            status_box.append(nolog)
        status_box.append(self.counts_label)

        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        root.append(self.search_bar)
        root.append(self.stack)
        root.append(Gtk.Separator())
        root.append(status_box)
        self.set_child(root)

    # -- services page ----------------------------------------------------
    def _build_services_page(self) -> Gtk.Widget:
        self.svc_model = Gtk.ListStore(str, bool)
        tv = Gtk.TreeView(model=self.svc_model, enable_search=False, headers_visible=True,
                          activate_on_single_click=False)
        tv.get_selection().set_select_function(lambda sel, model, path, *_: not model[path][COL_SEP])
        tv.get_selection().connect("changed", lambda *_: (self._on_service_selected(), tv.queue_draw()))
        tv.connect("row-activated", self._on_service_activated)
        tv.connect("cursor-changed", self._on_service_cursor)
        self._last_cursor = 0
        self._populating = False
        self._add_context_menu(tv)
        self.svc_view = tv

        def col(title: str, renderer: Gtk.CellRenderer, func, expand=False, min_width=0,
                xalign: float | None = None) -> Gtk.TreeViewColumn:
            column = Gtk.TreeViewColumn(title)
            column.pack_start(renderer, True)
            column.set_cell_data_func(renderer, func)
            column.set_expand(expand)
            column.set_resizable(True)
            if min_width:
                column.set_min_width(min_width)
            if xalign is not None:
                renderer.set_property("xalign", xalign)
                column.set_alignment(xalign)
            tv.append_column(column)
            return column

        pin_r = Gtk.CellRendererPixbuf(icon_name="view-pin-symbolic")
        pin_col = Gtk.TreeViewColumn("")
        pin_col.pack_start(pin_r, False)
        pin_col.set_cell_data_func(pin_r, self._cell_pin)
        pin_col.set_fixed_width(28)
        pin_col.set_sizing(Gtk.TreeViewColumnSizing.FIXED)
        tv.append_column(pin_col)

        name_r = Gtk.CellRendererText(ellipsize=Pango.EllipsizeMode.END)
        col("Service", name_r, self._cell_name, min_width=200).set_fixed_width(240)
        col("State", Gtk.CellRendererText(), self._cell_active, min_width=110)
        col("Startup", Gtk.CellRendererText(), self._cell_unit, min_width=90)
        self.res_columns = [
            col("CPU", Gtk.CellRendererText(), self._cell_cpu, min_width=60, xalign=1.0),
            col("Memory", Gtk.CellRendererText(), self._cell_mem, min_width=80, xalign=1.0),
            col("PID", Gtk.CellRendererText(), self._cell_pid, min_width=60, xalign=1.0),
        ]
        col("Description", Gtk.CellRendererText(ellipsize=Pango.EllipsizeMode.END),
            self._cell_desc, expand=True, min_width=200)

        scrolled = Gtk.ScrolledWindow(hexpand=True, vexpand=True, child=tv)

        # Empty / loading states
        self.svc_stack = Gtk.Stack(vexpand=True)
        loading = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12,
                          halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER)
        spinner = Gtk.Spinner(spinning=True)
        spinner.set_size_request(32, 32)
        loading.append(spinner)
        loading.append(Gtk.Label(label="Querying systemd…"))
        clear_btn = Gtk.Button(label="Clear Search")
        clear_btn.connect("clicked", lambda *_: self.close_search())
        empty, _, _ = _empty_state("edit-find-symbolic", "No Matching Services",
                                   "No service name or description matches the search filter.",
                                   clear_btn)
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
        self.scr_model = Gtk.ListStore(str, str)
        tv = Gtk.TreeView(model=self.scr_model, enable_search=False)
        tv.get_selection().connect("changed", lambda *_: self._on_script_selected())
        tv.connect("row-activated", lambda *_: self.on_script_run())
        # Capture phase: Shift+Enter must be seen before the tree view's own key bindings.
        keys = Gtk.EventControllerKey(propagation_phase=Gtk.PropagationPhase.CAPTURE)
        keys.connect("key-pressed", self._on_scripts_key_press)
        tv.add_controller(keys)
        self._add_context_menu(tv)
        self.scr_view = tv

        icon_r = Gtk.CellRendererPixbuf()
        icon_col = Gtk.TreeViewColumn("")
        icon_col.pack_start(icon_r, False)
        icon_col.set_cell_data_func(icon_r, self._cell_script_icon)
        icon_col.set_fixed_width(28)
        icon_col.set_sizing(Gtk.TreeViewColumnSizing.FIXED)
        tv.append_column(icon_col)

        name_r = Gtk.CellRendererText(ellipsize=Pango.EllipsizeMode.END, weight=Pango.Weight.BOLD)
        name_col = Gtk.TreeViewColumn("Script", name_r, text=SCOL_NAME)
        name_col.set_resizable(True)
        name_col.set_min_width(200)
        tv.append_column(name_col)
        path_r = Gtk.CellRendererText(ellipsize=Pango.EllipsizeMode.MIDDLE)
        path_col = Gtk.TreeViewColumn("Path", path_r)
        path_col.set_cell_data_func(path_r, self._cell_script_path)
        path_col.set_expand(True)
        tv.append_column(path_col)

        scrolled = Gtk.ScrolledWindow(hexpand=True, vexpand=True, child=tv)

        add_btn = Gtk.Button(label="_Add Script…", use_underline=True, action_name="win.script-add")
        add_btn.add_css_class("suggested-action")
        none, self.scr_empty_title, self.scr_empty_sub = _empty_state(
            "utilities-terminal-symbolic", "No Scripts Yet",
            "Register shell scripts here to run them with one click.", add_btn)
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
    # Cell renderers
    # ------------------------------------------------------------------
    def _row_info(self, model, it):
        return self.services.get(model[it][COL_NAME])

    def _cell_pin(self, _c, cell, model, it, *_):
        cell.set_property("visible", not model[it][COL_SEP] and self.services.is_pinned(model[it][COL_NAME]))

    def _styled(self, cell, model, it, text: str, color: str | None = None,
                alpha: int | None = None, bold: bool = False) -> None:
        """Set cell markup; colours are dropped on the selected row for contrast."""
        attrs = ""
        if not self.svc_view.get_selection().iter_is_selected(it):
            if color:
                attrs += f' foreground="{color}"'
            if alpha:
                attrs += f' alpha="{alpha}%"'
        if bold:
            attrs += ' weight="bold"'
        esc = GLib.markup_escape_text(text)
        cell.set_property("markup", f"<span{attrs}>{esc}</span>" if attrs else esc)

    def _cell_name(self, _c, cell, model, it, *_):
        if model[it][COL_SEP]:
            cell.set_property("markup", '<small><span alpha="55%">▲ pinned · systemctl ▼</span></small>')
            return
        name = model[it][COL_NAME]
        if self.services.is_pinned(name):
            self._styled(cell, model, it, name, C_ACCENT, bold=True)
        else:
            self._styled(cell, model, it, name)

    def _cell_active(self, _c, cell, model, it, *_):
        if model[it][COL_SEP]:
            cell.set_property("text", "")
            return
        name = model[it][COL_NAME]
        info = self.services.get(name)
        if name in self.busy:
            self._styled(cell, model, it, "◌ working…", alpha=60)
            return
        color = active_color(info.active)
        if color:
            self._styled(cell, model, it, f"● {info.active}", color, bold=info.active == "failed")
        else:
            self._styled(cell, model, it, f"○ {info.active}", alpha=55)

    def _cell_unit(self, _c, cell, model, it, *_):
        if model[it][COL_SEP]:
            cell.set_property("text", "")
            return
        info = self._row_info(model, it)
        color = UNIT_COLORS.get(info.unit)
        self._styled(cell, model, it, info.unit, color, alpha=None if color else 55)

    def _metric_cell(self, cell, model, it, fmt: Callable) -> None:
        info = None if model[it][COL_SEP] else self._row_info(model, it)
        cell.set_property("text", fmt(info) if info is not None and info.pid else "")

    def _cell_cpu(self, _c, cell, model, it, *_):
        self._metric_cell(cell, model, it, lambda i: f"{i.cpu:.1f} %")

    def _cell_mem(self, _c, cell, model, it, *_):
        self._metric_cell(cell, model, it, lambda i: f"{i.mem_mb:.1f} MB")

    def _cell_pid(self, _c, cell, model, it, *_):
        self._metric_cell(cell, model, it, lambda i: str(i.pid))

    def _cell_desc(self, _c, cell, model, it, *_):
        if model[it][COL_SEP]:
            cell.set_property("text", "")
            return
        self._styled(cell, model, it, self._row_info(model, it).description, alpha=70)

    def _cell_script_icon(self, _c, cell, model, it, *_):
        exists = Script(model[it][SCOL_NAME], model[it][SCOL_PATH]).exists
        cell.set_property("icon-name", "utilities-terminal-symbolic" if exists else "dialog-warning-symbolic")

    def _cell_script_path(self, _c, cell, model, it, *_):
        path = model[it][SCOL_PATH]
        esc = GLib.markup_escape_text(path)
        if Script("", path).exists:
            cell.set_property("markup", f'<span alpha="70%">{esc}</span>')
        else:
            cell.set_property("markup", f'<span foreground="{C_ERROR}">{esc}  (missing)</span>')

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

    def _update_counts(self) -> None:
        if self.current_view == "services":
            pinned = self._pinned_count
            total = len(self._visible_services[0]) + len(self._visible_services[1])
            text = f"{total} services · {pinned} pinned"
        else:
            text = f"{len(self.scr_model)} of {len(self.scripts.scripts)} scripts"
        if self.query:
            text += f" · filter “{self.query}”"
        self.counts_label.set_text(text)

    # ------------------------------------------------------------------
    # Services: data
    # ------------------------------------------------------------------
    @property
    def current_view(self) -> str:
        return self.stack.get_visible_child_name() or "services"

    def refresh_services(self, reload_units: bool = False, then: Callable[[], None] | None = None) -> None:
        """Re-query systemd in a worker thread (unit list too when ``reload_units``).

        Requests made while a refresh is running are merged and run afterwards.
        """
        self._pending_reload = self._pending_reload or reload_units
        if then is not None:
            self._pending_thens.append(then)
        if self._refreshing:
            return
        reload_units, self._pending_reload = self._pending_reload, False
        thens, self._pending_thens = self._pending_thens, []
        self._refreshing = True
        self.refresh_btn.set_sensitive(False)

        # The worker only queries and returns data; the store is changed on the
        # GTK thread in done(), so pin/unpin made meanwhile cannot be overwritten.
        store = self.services
        pinned_snapshot = list(store.pinned)
        system_snapshot = list(store.system)

        def work():
            if reload_units:
                system = list_unit_files()
                pinned = store.read_pinned()
            else:
                system, pinned = system_snapshot, pinned_snapshot
            return system, query_services(merge_names(pinned, system))

        def done(res, error) -> None:
            self._refreshing = False
            self.refresh_btn.set_sensitive(True)
            self._loaded = True
            follow_up = False
            if not error:
                system, info = res
                if reload_units:
                    store.system = system
                    store.load_pinned()  # re-read here: includes pins saved during the query
                # A service pinned during the query may not have been queried yet.
                follow_up = any(n not in info for n in store.all_names())
                store.info = info
            self._populate_services()
            if error:
                self.set_status(f"Error: failed to query systemd: {error}", "error")
            else:
                for callback in thens:
                    callback()
            if follow_up or self._pending_reload or self._pending_thens:
                self.refresh_services()

        dialogs.run_in_thread(work, done)

    def _populate_services(self) -> None:
        pinned, system = self.services.filtered(self.query)
        visible = pinned + system
        # Compare both parts: moving the pinned/system boundary can leave the
        # concatenated list unchanged while the divider row must move.
        if (pinned, system) != self._visible_services:
            selected = self.selected_service()
            self._visible_services = (pinned, system)
            self._pinned_count = len(pinned)
            self._populating = True
            self.svc_model.clear()
            for name in pinned:
                self.svc_model.append([name, False])
            if pinned and system:
                self.svc_model.append(["", True])
            for name in system:
                self.svc_model.append([name, False])
            self._populating = False
            self._select_service(selected or (visible[0] if visible else None))
        else:
            self.svc_view.queue_draw()

        if not self._loaded:
            self.svc_stack.set_visible_child_name("loading")
        else:
            self.svc_stack.set_visible_child_name("list" if visible else "empty")
        self._on_service_selected()
        self._update_counts()

    def _select_service(self, name: str | None) -> None:
        sel = self.svc_view.get_selection()
        for row in self.svc_model:
            if not row[COL_SEP] and row[COL_NAME] == name:
                sel.select_iter(row.iter)
                self.svc_view.set_cursor(row.path, None, False)
                return
        for row in self.svc_model:
            if not row[COL_SEP]:
                sel.select_iter(row.iter)
                self.svc_view.set_cursor(row.path, None, False)
                return

    def _on_service_activated(self, _view, path, _column) -> None:
        if not self.svc_model[path][COL_SEP]:
            self.on_svc_status()

    def _on_service_cursor(self, view: Gtk.TreeView) -> None:
        """Keep the keyboard cursor off the divider row (skip over it)."""
        if self._populating:
            return
        path, _col = view.get_cursor()
        if path is None:
            return
        idx = path.get_indices()[0]
        if not self.svc_model[idx][COL_SEP]:
            self._last_cursor = idx
            return
        step = 1 if idx >= self._last_cursor else -1

        def skip() -> bool:
            cur, _c = view.get_cursor()
            if cur is None or cur.get_indices()[0] != idx or not self.svc_model[idx][COL_SEP]:
                return False  # cursor moved meanwhile
            target = idx + step if 0 <= idx + step < len(self.svc_model) else idx - step
            if 0 <= target < len(self.svc_model):
                view.set_cursor(Gtk.TreePath(target), None, False)
            return False

        GLib.idle_add(skip)

    def selected_service(self) -> str | None:
        model, it = self.svc_view.get_selection().get_selected()
        if it is None or model[it][COL_SEP]:
            return None
        return model[it][COL_NAME]

    def _on_service_selected(self) -> None:
        name = self.selected_service()
        if name is None:
            self.d_name.set_text("No service selected")
            self.d_desc.set_text("")
            self.d_badges.set_text("")
            self.d_metrics.set_text("")
        else:
            info = self.services.get(name)
            esc = GLib.markup_escape_text
            pin = "  ·  pinned" if self.services.is_pinned(name) else ""
            self.d_name.set_markup(f"<b>{esc(name)}</b><span alpha='60%'>.service{pin}</span>")
            self.d_desc.set_text(info.description)
            a_col = active_color(info.active) or "gray"
            u_col = UNIT_COLORS.get(info.unit, "gray")
            self.d_badges.set_markup(
                f"<span foreground='{a_col}'>● {esc(info.active)}</span>    "
                f"<span foreground='{u_col}'>{esc(info.unit)}</span>")
            if info.pid:
                self.d_metrics.set_markup(
                    f"<span alpha='70%'>CPU</span> {info.cpu:.1f} %   "
                    f"<span alpha='70%'>Memory</span> {info.mem_mb:.1f} MB   "
                    f"<span alpha='70%'>PID</span> {info.pid}")
            else:
                self.d_metrics.set_markup("<span alpha='60%'>No main process</span>")
        self._update_actions()

    # ------------------------------------------------------------------
    # Scripts: data
    # ------------------------------------------------------------------
    def _populate_scripts(self, select: str | None = None) -> None:
        selected = select or self.selected_script_name()
        self.scr_model.clear()
        visible = self.scripts.filtered(self.query)
        for s in visible:
            self.scr_model.append([s.name, s.path])
        if visible:
            self.scr_stack.set_visible_child_name("list")
            target = next((r for r in self.scr_model if r[SCOL_NAME] == selected), None)
            target = target or self.scr_model[0]
            self.scr_view.get_selection().select_iter(target.iter)
            self.scr_view.set_cursor(target.path, None, False)
        else:
            self.scr_stack.set_visible_child_name("empty")
            if self.scripts.scripts:
                self.scr_empty_title.set_text("No Matching Scripts")
                self.scr_empty_sub.set_text("No script name or path matches the search filter.")
                self.scr_empty_btn.set_visible(False)
            else:
                self.scr_empty_title.set_text("No Scripts Yet")
                self.scr_empty_sub.set_text(
                    f"Register shell scripts to run them with one click.\n"
                    f"They are stored in {self.scripts.config_file}")
                self.scr_empty_btn.set_visible(True)
        self._on_script_selected()
        self._update_counts()

    def selected_script_name(self) -> str | None:
        model, it = self.scr_view.get_selection().get_selected()
        return model[it][SCOL_NAME] if it is not None else None

    def selected_script(self) -> Script | None:
        name = self.selected_script_name()
        return self.scripts.find(name) if name else None

    def _on_script_selected(self) -> None:
        script = self.selected_script()
        if script is None:
            self.s_details.set_markup("<span alpha='60%'>No script selected</span>")
        else:
            esc = GLib.markup_escape_text
            state = "" if script.exists else f"   <span foreground='{C_ERROR}'>file not found</span>"
            self.s_details.set_markup(f"<b>{esc(script.name)}</b>   "
                                      f"<span alpha='70%'>{esc(script.path)}</span>{state}")
        self._update_actions()

    # ------------------------------------------------------------------
    # Action sensitivity / labels
    # ------------------------------------------------------------------
    def _update_actions(self) -> None:
        name = self.selected_service() if hasattr(self, "svc_view") else None
        has_svc = name is not None and name not in self.busy
        for key in ("svc-toggle-active", "svc-restart", "svc-toggle-enabled"):
            self.act[key].set_enabled(has_svc)
        for key in ("svc-pin", "svc-logs", "svc-status"):
            self.act[key].set_enabled(name is not None)

        if name is not None:
            info = self.services.get(name)
            if info.is_active:
                self.btn_active_lbl.set_text("Stop")
                self.btn_active_img.set_from_icon_name("media-playback-stop-symbolic")
            else:
                self.btn_active_lbl.set_text("Start")
                self.btn_active_img.set_from_icon_name("media-playback-start-symbolic")
            if info.is_enabled:
                self.btn_enabled_lbl.set_text("Disable")
                self.btn_enabled_img.set_from_icon_name("process-stop-symbolic")
            else:
                self.btn_enabled_lbl.set_text("Enable")
                self.btn_enabled_img.set_from_icon_name("object-select-symbolic")
            self.btn_pin_lbl.set_text("Unpin" if self.services.is_pinned(name) else "Pin")

        has_script = hasattr(self, "scr_view") and self.selected_script() is not None
        for key in ("script-run", "script-run-admin", "script-edit", "script-remove"):
            self.act[key].set_enabled(has_script)

    # ------------------------------------------------------------------
    # View switching & search
    # ------------------------------------------------------------------
    def toggle_view(self) -> None:
        self.stack.set_visible_child_name("scripts" if self.current_view == "services" else "services")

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
        GLib.idle_add(self._focus_current_list)

    def _focus_current_list(self) -> bool:
        (self.scr_view if self.current_view == "scripts" else self.svc_view).grab_focus()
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

    def _apply_query(self, query: str) -> None:
        if query == self.query:
            return
        self.query = query
        self._populate_services()
        self._populate_scripts()

    # ------------------------------------------------------------------
    # Global actions
    # ------------------------------------------------------------------
    def on_refresh(self) -> None:
        if self.current_view == "scripts":
            self.scripts.load()
            self._populate_scripts()
            self.set_status("Scripts configuration refreshed.")
        else:
            self.set_status("Refreshing systemd cache…", busy=True)
            self.refresh_services(then=lambda: self.set_status("Systemd cache and process metrics refreshed."))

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
    def save_setting(self, **changes) -> None:
        error = self.settings.update(**changes)
        if error:
            self.set_status(f"Error: {error}", "error")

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

    def _auto_refresh_tick(self) -> bool:
        if self.current_view == "services" and not self._refreshing:
            self.refresh_services()
        return True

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

    def on_clear_config(self) -> None:
        files = [self.paths.config_file, self.paths.scripts_config_file]
        if not self.options.no_log:
            files.append(self.paths.log_file)
        listing = "\n".join(f"<tt>{GLib.markup_escape_text(str(f))}</tt>" for f in files)
        dialogs.confirm(self, "Delete config and log files?",
                        f"The following files will be deleted:\n{listing}\n\n"
                        "Pinned services and registered scripts will be lost.",
                        "_Delete", self._clear_config,
                        lambda: self.set_status("Clear cancelled by user."))

    def _clear_config(self) -> None:
        self.services.delete_config()
        self.scripts.delete_config()
        self.audit.delete()
        self.scripts.load()
        self._populate_scripts()
        self.set_status("Re-initializing defaults…", busy=True)

        def after() -> None:
            self.audit.log("CLEAR", "CONFIG_AND_LOGS", "SUCCESS", "Deleted config and logs, reset to defaults")
            self.set_status("Config and log files deleted. Defaults re-initialized.", "success")

        self.refresh_services(reload_units=True, then=after)

    # ------------------------------------------------------------------
    # Service actions
    # ------------------------------------------------------------------
    def on_svc_toggle_active(self) -> None:
        name = self.selected_service()
        if name:
            self.on_svc_action("stop" if self.services.get(name).is_active else "start")

    def on_svc_toggle_enabled(self) -> None:
        name = self.selected_service()
        if name:
            self.on_svc_action("disable" if self.services.get(name).is_enabled else "enable")

    def on_svc_action(self, action: str) -> None:
        name = self.selected_service()
        if not name or name in self.busy:
            return
        if action in ("stop", "disable"):
            what = "stop the service" if action == "stop" else "disable start at boot for"
            dialogs.confirm(self, f"{action.capitalize()} “{name}”?",
                            f"Are you sure you want to {what} <b>{GLib.markup_escape_text(name)}</b>?",
                            f"_{action.capitalize()}",
                            lambda: self._run_svc_action(name, action),
                            lambda: self.set_status(f"Action cancelled: '{action}' on '{name}'."))
        else:
            self._run_svc_action(name, action)

    def _run_svc_action(self, name: str, action: str) -> None:
        if name in self.busy:
            return
        self.busy.add(name)
        self._update_actions()
        self.svc_view.queue_draw()
        self.set_status(f"Running systemctl {action} {name}…", busy=True)

        def done(result, error) -> None:
            self.busy.discard(name)
            if error:
                self.set_status(f"Error: Failed to {action} '{name}': {error}", "error")
            elif result.ok:
                self.set_status(f"Success: '{name}' {past_tense(action)}.", "success")
            elif result.cancelled:
                self.set_status(f"Action cancelled: '{action}' on '{name}' (authentication dismissed).",
                                "warning")
            else:
                self.set_status(f"Error: Failed to {action} '{name}': {result.message}", "error")
            self.refresh_services()

        dialogs.run_in_thread(lambda: self.services.execute(name, action), done)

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
            from ..services import journal
            dialogs.TextViewerDialog(self, f"Journal: {name}", "journalctl -u " + name,
                                     lambda n: journal(name, n), with_lines=True,
                                     default_lines=self.settings.prefs.journal_lines,
                                     scroll_to_end=True,
                                     on_lines_changed=lambda n: self.save_setting(journal_lines=n))

    def on_svc_status(self) -> None:
        name = self.selected_service()
        if name:
            from ..services import status
            dialogs.TextViewerDialog(self, f"Status: {name}", "systemctl status " + name,
                                     lambda _n: status(name))

    # ------------------------------------------------------------------
    # Script actions
    # ------------------------------------------------------------------
    def on_script_run(self, as_admin: bool = False) -> None:
        script = self.selected_script()
        if script is None:
            return
        if self.is_script_running(script.path):
            existing = next(r for r in self._run_dialogs.values()
                            if r.running and r.script.path == script.path)
            existing.dialog.present()
            self.set_status(f"Script '{script.name}' is already running.", "warning")
            return
        how = " as root (sudo)" if as_admin else ""
        self.set_status(f"Running script '{script.name}'{how}…", "info")
        existing = self._run_dialogs.get(script.name)
        if existing is not None:  # reuse the finished window instead of opening a second one
            existing.set_script(Script(script.name, script.path), as_admin)
            existing.dialog.present()
            existing.start()
            return
        runner = dialogs.ScriptRunDialog(self, Script(script.name, script.path), self.scripts,
                                         self._on_script_finished, self.is_script_running,
                                         as_admin=as_admin)
        self._run_dialogs[script.name] = runner
        runner.dialog.connect("destroy", lambda *_: self._run_dialogs.pop(script.name, None)
                              if self._run_dialogs.get(script.name) is runner else None)

    def is_script_running(self, path: str) -> bool:
        return any(r.running and r.script.path == path for r in self._run_dialogs.values())

    def running_scripts(self) -> list[dialogs.ScriptRunDialog]:
        return [r for r in self._run_dialogs.values() if r.running]

    def confirm_close(self, on_confirmed: Callable[[], None]) -> None:
        """Before quitting: confirm, terminate and log any running scripts, then call ``on_confirmed``."""
        running = self.running_scripts()
        if not running:
            on_confirmed()
            return
        if self._confirming_close:  # the question is already open
            return
        self._confirming_close = True
        names = ", ".join(f"<b>{GLib.markup_escape_text(r.script.name)}</b>" for r in running)

        def stop_all() -> None:
            self._confirming_close = False
            for runner in self.running_scripts():
                runner.terminate()
            on_confirmed()

        def keep() -> None:
            self._confirming_close = False

        dialogs.confirm(self, "Scripts are still running",
                        f"Quitting terminates {names}.", "_Stop and Quit", stop_all, keep)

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

    def _on_script_finished(self, script: Script, code: int | None, note: str,
                            as_admin: bool = False) -> None:
        self.scripts.log_run(script.name, code, note, as_admin)
        if note == TERMINATED_NOTE:
            self.set_status(f"Script '{script.name}' was terminated.", "warning")
        elif note:
            self.set_status(f"Error: script '{script.name}': {note}", "error")
        elif code == 0:
            self.set_status(f"Success: script '{script.name}' finished (exit 0).", "success")
        else:
            self.set_status(f"Script '{script.name}' exited with code {code}.", "warning")

    def on_script_add(self) -> None:
        self._edit_script(None)

    def on_script_edit(self) -> None:
        script = self.selected_script()
        if script is not None:
            self._edit_script(script)

    def _edit_script(self, script: Script | None) -> None:
        dialogs.ScriptEditDialog(self, self.scripts, self.paths.real_home, script,
                                 lambda result: self._on_script_edited(script, result))

    def _on_script_edited(self, script: Script | None, result: tuple[str, str] | None) -> None:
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

    def on_script_remove(self) -> None:
        script = self.selected_script()
        if script is None:
            return
        dialogs.confirm(self, f"Remove “{script.name}”?",
                        "The script is only removed from the list; the file "
                        f"<tt>{GLib.markup_escape_text(script.path)}</tt> is kept.",
                        "_Remove", lambda: self._remove_script(script))

    def _remove_script(self, script: Script) -> None:
        try:
            msg = self.scripts.remove(script.name)
        except OSError as exc:
            self.set_status(f"Error: cannot save {self.scripts.config_file}: {exc}", "error")
            return
        self._populate_scripts()
        self.set_status(msg)

    # ------------------------------------------------------------------
    # Context menu
    # ------------------------------------------------------------------
    def _add_context_menu(self, view: Gtk.TreeView) -> None:
        """Right click, the Menu key and Shift+F10 open the list's context menu."""
        click = Gtk.GestureClick(button=Gdk.BUTTON_SECONDARY)
        click.connect("pressed", self._on_list_right_click, view)
        view.add_controller(click)
        keys = Gtk.ShortcutController()
        keys.add_shortcut(Gtk.Shortcut.new(
            Gtk.ShortcutTrigger.parse_string("Menu|<Shift>F10"),
            Gtk.CallbackAction.new(lambda widget, *_: self._popup_context_menu(widget))))
        view.add_controller(keys)

    def _on_list_right_click(self, gesture: Gtk.GestureClick, _n: int, x: float, y: float,
                             view: Gtk.TreeView) -> None:
        gesture.set_state(Gtk.EventSequenceState.CLAIMED)
        bx, by = view.convert_widget_to_bin_window_coords(int(x), int(y))
        hit = view.get_path_at_pos(bx, by)
        if hit is not None:
            view.grab_focus()
            view.set_cursor(hit[0], None, False)
        self._popup_context_menu(view, (x, y))

    def _popup_context_menu(self, view: Gtk.TreeView, at: tuple[float, float] | None = None) -> bool:
        menu = Gio.Menu()
        if view is self.svc_view:
            name = self.selected_service()
            if name is None:
                return False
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

        if at is None:  # from the keyboard: below the selected row
            path, _col = view.get_cursor()
            x, y = view.get_width() / 2, view.get_height() / 2
            if path is not None:
                rect = view.get_cell_area(path, None)
                x, y = view.convert_bin_window_to_widget_coords(rect.x + 24, rect.y + rect.height)
            at = (x, y)
        _popover_at(menu, view, *at)
        return True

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
                name = self.selected_service()
                if name:
                    self._svc_pin(name)
            else:
                act("script-add")
        elif key in (Gdk.KEY_x, Gdk.KEY_Delete):
            if services:
                name = self.selected_service()
                if name:
                    self._svc_unpin(name)
            else:
                act("script-remove")
        elif key == Gdk.KEY_j and services:
            act("svc-logs")
        elif key == Gdk.KEY_i and services:
            act("svc-status")
        else:
            return False
        return True

    def _on_destroy(self, *_a) -> None:
        self._save_geometry()
        if self._auto_refresh_id:
            GLib.source_remove(self._auto_refresh_id)
            self._auto_refresh_id = 0
