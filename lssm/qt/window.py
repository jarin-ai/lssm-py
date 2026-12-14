"""Qt main window (services and scripts views) - the counterpart of :mod:`lssm.gtk.window`."""

from __future__ import annotations

from typing import Callable

from .. import APP_NAME, __version__, fsutil
from ..audit import AuditLog
from ..config import Options
from ..prefs import THEMES, PrefsStore
from ..scripts import Script, ScriptStore
from ..services import (ServiceStore, journal, list_unit_files, merge_names, past_tense,
                        query_services, status)
from ..toolkits import TOOLKIT_QT, TOOLKITS, is_available, label
from ..uicommon import (AUTO_REFRESH_SECONDS, C_ACCENT, C_ERROR, SHORTCUTS, STATUS_COLORS,
                        TERMINATED_NOTE, UNIT_COLORS, accel_label, active_color,
                        toolkit_change_message)
from . import dialogs
from .compat import API, QT_VERSION, QtCore, QtGui, QtWidgets, Qt, enum_value
from .dialogs import dim_color, esc
from .theme import ThemeManager, icon, pin_icon

SP = QtWidgets.QStyle.StandardPixmap
_R = Qt.ItemDataRole
R_DISPLAY = enum_value(_R.DisplayRole)
R_DECORATION = enum_value(_R.DecorationRole)
R_FOREGROUND = enum_value(_R.ForegroundRole)
R_FONT = enum_value(_R.FontRole)
R_ALIGN = enum_value(_R.TextAlignmentRole)
R_TOOLTIP = enum_value(_R.ToolTipRole)
# Plain ints: both bindings convert them to the Qt::Alignment item views expect.
ALIGN_RIGHT = enum_value(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
ALIGN_CENTER = enum_value(Qt.AlignmentFlag.AlignCenter)
SELECTABLE = Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable

STATUS_ICONS = {
    "info": (("dialog-information",), SP.SP_MessageBoxInformation),
    "success": (("emblem-ok", "emblem-default", "dialog-ok"), SP.SP_DialogApplyButton),
    "warning": (("dialog-warning",), SP.SP_MessageBoxWarning),
    "error": (("dialog-error",), SP.SP_MessageBoxCritical),
}


def _bold(font: QtGui.QFont) -> QtGui.QFont:
    font = QtGui.QFont(font)
    font.setBold(True)
    return font


def _view_dim(view: QtWidgets.QWidget, alpha: float) -> QtGui.QColor:
    """Text colour of a list blended towards its background."""
    pal = view.palette()
    fg = pal.color(QtGui.QPalette.ColorRole.Text)
    bg = pal.color(QtGui.QPalette.ColorRole.Base)
    return QtGui.QColor(round(fg.red() * alpha + bg.red() * (1 - alpha)),
                        round(fg.green() * alpha + bg.green() * (1 - alpha)),
                        round(fg.blue() * alpha + bg.blue() * (1 - alpha)))


# ---------------------------------------------------------------------------
# Models
# ---------------------------------------------------------------------------

class ServiceModel(QtCore.QAbstractTableModel):
    HEADERS = ("", "Service", "State", "Startup", "CPU", "Memory", "PID", "Description")
    C_PIN, C_NAME, C_STATE, C_UNIT, C_CPU, C_MEM, C_PID, C_DESC = range(8)
    NUMERIC = (C_CPU, C_MEM, C_PID)
    DIVIDER = "▲ pinned · systemctl ▼"

    def __init__(self, win: "MainWindow") -> None:
        super().__init__(win)
        self.win = win
        self.rows: list[str | None] = []  # None = divider between pinned and system services
        self.pin_icon = pin_icon(C_ACCENT)

    def set_rows(self, rows: list[str | None]) -> None:
        self.beginResetModel()
        self.rows = rows
        self.endResetModel()

    def refresh(self) -> None:
        if self.rows:
            self.dataChanged.emit(self.index(0, 0), self.index(len(self.rows) - 1, len(self.HEADERS) - 1))

    def rowCount(self, parent=QtCore.QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent=QtCore.QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self.HEADERS)

    def headerData(self, section, orientation, role=R_DISPLAY):
        if orientation != Qt.Orientation.Horizontal:
            return None
        role = enum_value(role)
        if role == R_DISPLAY:
            return self.HEADERS[section]
        if role == R_ALIGN and section in self.NUMERIC:
            return ALIGN_RIGHT
        return None

    def flags(self, index):
        if not index.isValid() or self.rows[index.row()] is None:
            return Qt.ItemFlag.NoItemFlags  # the divider can't be selected or focused
        return SELECTABLE

    def data(self, index, role=R_DISPLAY):
        if not index.isValid():
            return None
        role, col = enum_value(role), index.column()
        name = self.rows[index.row()]
        view = self.win.svc_view
        if name is None:
            if col != self.C_PIN:  # the divider row spans all columns from the first one
                return None
            if role == R_DISPLAY:
                return self.DIVIDER
            if role == R_ALIGN:
                return ALIGN_CENTER
            if role == R_FOREGROUND:
                return _view_dim(view, 0.55)
            if role == R_FONT:
                font = QtGui.QFont(view.font())
                font.setPointSizeF(font.pointSizeF() * 0.85)
                return font
            return None

        services = self.win.services
        info = services.get(name)
        pinned = services.is_pinned(name)
        busy = name in self.win.busy
        if role == R_DISPLAY:
            if col == self.C_PIN:
                return None
            if col == self.C_NAME:
                return name
            if col == self.C_STATE:
                if busy:
                    return "◌ working…"
                return f"{'●' if active_color(info.active) else '○'} {info.active}"
            if col == self.C_UNIT:
                return info.unit
            if col == self.C_DESC:
                return info.description
            if not info.pid:
                return ""
            if col == self.C_CPU:
                return f"{info.cpu:.1f} %"
            if col == self.C_MEM:
                return f"{info.mem_mb:.1f} MB"
            return str(info.pid)
        if role == R_DECORATION:
            return self.pin_icon if col == self.C_PIN and pinned else None
        if role == R_FOREGROUND:
            if col == self.C_NAME and pinned:
                return QtGui.QColor(C_ACCENT)
            if col == self.C_STATE:
                color = None if busy else active_color(info.active)
                return QtGui.QColor(color) if color else _view_dim(view, 0.55)
            if col == self.C_UNIT:
                color = UNIT_COLORS.get(info.unit)
                return QtGui.QColor(color) if color else _view_dim(view, 0.55)
            if col == self.C_DESC:
                return _view_dim(view, 0.7)
            return None
        if role == R_FONT:
            if (col == self.C_NAME and pinned) or (col == self.C_STATE and not busy
                                                    and info.active == "failed"):
                return _bold(view.font())
            return None
        if role == R_ALIGN and col in self.NUMERIC:
            return ALIGN_RIGHT
        if role == R_TOOLTIP and col in (self.C_NAME, self.C_DESC):
            return f"{name}.service\n{info.description}"
        return None


class ScriptModel(QtCore.QAbstractTableModel):
    HEADERS = ("", "Script", "Path")
    C_ICON, C_NAME, C_PATH = range(3)

    def __init__(self, win: "MainWindow") -> None:
        super().__init__(win)
        self.win = win
        self.rows: list[tuple[Script, bool]] = []  # (script, file exists)
        self.ok_icon = icon(("utilities-terminal", "application-x-executable"), SP.SP_FileIcon)
        self.missing_icon = icon(("dialog-warning",), SP.SP_MessageBoxWarning)

    def set_scripts(self, scripts: list[Script]) -> None:
        self.beginResetModel()
        self.rows = [(s, s.exists) for s in scripts]
        self.endResetModel()

    def rowCount(self, parent=QtCore.QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent=QtCore.QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self.HEADERS)

    def headerData(self, section, orientation, role=R_DISPLAY):
        if orientation == Qt.Orientation.Horizontal and enum_value(role) == R_DISPLAY:
            return self.HEADERS[section]
        return None

    def flags(self, index):
        return SELECTABLE if index.isValid() else Qt.ItemFlag.NoItemFlags

    def data(self, index, role=R_DISPLAY):
        if not index.isValid():
            return None
        role, col = enum_value(role), index.column()
        script, exists = self.rows[index.row()]
        view = self.win.scr_view
        if role == R_DISPLAY:
            if col == self.C_NAME:
                return script.name
            if col == self.C_PATH:
                return script.path if exists else f"{script.path}  (missing)"
        elif role == R_DECORATION and col == self.C_ICON:
            return self.ok_icon if exists else self.missing_icon
        elif role == R_FOREGROUND and col == self.C_PATH:
            return _view_dim(view, 0.7) if exists else QtGui.QColor(C_ERROR)
        elif role == R_FONT and col == self.C_NAME:
            return _bold(view.font())
        elif role == R_TOOLTIP and col in (self.C_NAME, self.C_PATH):
            return script.path
        return None


class ListView(QtWidgets.QTreeView):
    """Flat, row-selecting list with a context menu signal positioned for mouse or keyboard."""

    def __init__(self, on_context_menu: Callable[["ListView", QtCore.QPoint], None]) -> None:
        super().__init__()
        self._on_context_menu = on_context_menu
        self.setRootIsDecorated(False)
        self.setItemsExpandable(False)
        self.setUniformRowHeights(True)
        self.setAllColumnsShowFocus(True)
        self.setSelectionMode(QtWidgets.QAbstractItemView.SelectionMode.SingleSelection)
        self.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectionBehavior.SelectRows)
        self.setEditTriggers(QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
        self.setSortingEnabled(False)

    def contextMenuEvent(self, event: QtGui.QContextMenuEvent) -> None:
        if event.reason() == QtGui.QContextMenuEvent.Reason.Mouse:
            index = self.indexAt(event.pos())
            if index.isValid() and index.flags() & Qt.ItemFlag.ItemIsSelectable:
                self.setCurrentIndex(index)
            pos = event.globalPos()
        else:  # Menu key / Shift+F10: open at the current row
            rect = self.visualRect(self.currentIndex())
            pos = self.viewport().mapToGlobal(rect.center() if rect.isValid() else QtCore.QPoint(16, 16))
        self._on_context_menu(self, pos)
        event.accept()


# ---------------------------------------------------------------------------
# Main window
# ---------------------------------------------------------------------------

class MainWindow(QtWidgets.QMainWindow):
    def __init__(self, options: Options, settings: PrefsStore, theme: ThemeManager,
                 notice: str | None = None) -> None:
        super().__init__()
        self.setWindowTitle(APP_NAME)
        self.options = options
        self.settings = settings
        self.theme = theme
        self.paths = options.paths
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
        self._closing = False
        self._shortcuts_dlg: QtWidgets.QDialog | None = None
        self._visible_services: tuple[list[str], list[str]] = ([], [])
        self._dim_labels: list[tuple[QtWidgets.QLabel, float]] = []
        self._status_icons: dict[str, QtGui.QIcon] = {}

        prefs = settings.prefs
        self.resize(prefs.window_width, prefs.window_height)
        self.auto_timer = QtCore.QTimer(self)
        self.auto_timer.setInterval(AUTO_REFRESH_SECONDS * 1000)
        self.auto_timer.timeout.connect(self._auto_refresh_tick)

        self._build_actions()
        self._build_ui()
        self._build_shortcuts()
        self._set_resource_columns(prefs.show_resources, save=False)
        if prefs.auto_refresh:
            self._set_auto_refresh(True, save=False)

        self.scripts.load()
        self._populate_scripts()
        self._update_actions()
        self.set_status("Loading services…", "info", busy=True)
        self.refresh_services(reload_units=True, then=lambda: self.set_status(
            notice or "Ready.", "warning" if notice else "info"))
        self._initialized = True

    # ------------------------------------------------------------------
    # Actions
    # ------------------------------------------------------------------
    def _action(self, text: str, slot: Callable, shortcuts: tuple[str, ...] = (),
                icon_: QtGui.QIcon | None = None, tip: str | None = None,
                checkable: bool = False, checked: bool = False) -> QtGui.QAction:
        action = QtGui.QAction(text, self)
        if icon_ is not None:
            action.setIcon(icon_)
        if shortcuts:
            action.setShortcuts([QtGui.QKeySequence(s) for s in shortcuts])
            action.setShortcutContext(Qt.ShortcutContext.WindowShortcut)
        if tip:
            action.setToolTip(tip)
        if checkable:
            action.setCheckable(True)
            action.setChecked(checked)
            action.toggled.connect(slot)
        else:
            action.triggered.connect(lambda _checked=False: slot())
        self.addAction(action)  # shortcuts work regardless of the visible page
        return action

    def _build_actions(self) -> None:
        a = self._action
        prefs = self.settings.prefs
        self.act = {
            "refresh": a("&Refresh", self.on_refresh, ("F5",)),
            "search": a("&Search", self.open_search, ("Ctrl+F",)),
            "clear-config": a("&Clear Config && Logs…", self.on_clear_config),
            "open-config-dir": a("&Open Config Folder", self.on_open_config_dir),
            "svc-toggle-active": a("&Start", self.on_svc_toggle_active, ("Ctrl+Return", "Ctrl+Enter"),
                                   icon("media-playback-start", SP.SP_MediaPlay),
                                   "Start / stop the service (Ctrl+Enter)"),
            "svc-restart": a("&Restart", lambda: self.on_svc_action("restart"), ("Ctrl+R",),
                             icon("view-refresh", SP.SP_BrowserReload), "Restart the service (Ctrl+R)"),
            "svc-toggle-enabled": a("&Enable", self.on_svc_toggle_enabled, ("Ctrl+E",),
                                    icon("object-select", SP.SP_DialogApplyButton),
                                    "Enable / disable start at boot (Ctrl+E)"),
            "svc-pin": a("&Pin", self.on_svc_pin_toggle, (), pin_icon(C_ACCENT),
                         "Pin to / unpin from the top of the list (a / x)"),
            "svc-logs": a("&Logs", self.on_svc_logs, (),
                          icon(("text-x-generic", "text-x-log"), SP.SP_FileDialogContentsView),
                          "Show journalctl logs (j)"),
            "svc-status": a("S&tatus", self.on_svc_status, (),
                            icon("dialog-information", SP.SP_MessageBoxInformation),
                            "Show systemctl status (i, Enter)"),
            "script-run": a("&Run", self.on_script_run, (),
                            icon("media-playback-start", SP.SP_MediaPlay),
                            "Run the selected script (Enter)"),
            "script-run-admin": a("Run as &Admin", lambda: self.on_script_run(as_admin=True), (),
                                  icon(("dialog-password", "security-high"), SP.SP_VistaShield),
                                  "Run the selected script as administrator with sudo (Shift+Enter)"),
            "script-add": a("&Add…", self.on_script_add, (),
                            icon("list-add", SP.SP_FileDialogNewFolder), "Add a script (a)"),
            "script-edit": a("&Edit…", self.on_script_edit, (),
                             icon(("document-edit", "document-properties"), SP.SP_FileDialogDetailedView),
                             "Edit the selected script"),
            "script-remove": a("Re&move", self.on_script_remove, (),
                               icon(("user-trash", "edit-delete"), SP.SP_TrashIcon),
                               "Remove the selected script from config (x, Delete)"),
            "shortcuts": a("&Keyboard Shortcuts", self.show_shortcuts, ("F1", "Ctrl+?")),
            "about": a("&About", self.show_about),
            "quit": a("&Quit", self.close, ("Ctrl+Q",)),
            "show-resources": a("Show &Resource Columns", self._set_resource_columns,
                                checkable=True, checked=prefs.show_resources),
            "auto-refresh": a(f"&Auto-refresh every {AUTO_REFRESH_SECONDS} s", self._set_auto_refresh,
                              checkable=True, checked=prefs.auto_refresh),
        }

        self.theme_group = QtGui.QActionGroup(self)
        self.theme_actions: dict[str, QtGui.QAction] = {}
        for key, text in zip(THEMES, ("Follow &System", "&Light", "&Dark")):
            action = QtGui.QAction(text, self.theme_group)
            action.setCheckable(True)
            action.setChecked(key == prefs.theme)
            action.triggered.connect(lambda _c=False, k=key: self._on_theme_selected(k))
            self.theme_actions[key] = action

        self.toolkit_group = QtGui.QActionGroup(self)
        for key in TOOLKITS:
            action = QtGui.QAction(f"&{label(key)}", self.toolkit_group)
            action.setCheckable(True)
            action.setChecked(key == prefs.toolkit)
            action.triggered.connect(lambda _c=False, k=key: self._on_toolkit_selected(k))

    def _build_shortcuts(self) -> None:
        """Single-key shortcuts from the TUI.

        Text fields and spin boxes claim printable keys first, so these never
        fire while typing.
        """
        def shortcut(keys: tuple[str, ...], slot: Callable[[], None]) -> None:
            for key in keys:
                sc = QtGui.QShortcut(QtGui.QKeySequence(key), self)
                sc.setContext(Qt.ShortcutContext.WindowShortcut)
                sc.activated.connect(slot)

        def act(name: str) -> Callable[[], None]:
            def run() -> None:
                if self.act[name].isEnabled():
                    self.act[name].trigger()
            return run

        services = lambda: self.current_view == "services"  # noqa: E731
        shortcut(("Q",), self.close)
        shortcut(("H", "?"), self.show_shortcuts)
        shortcut(("S",), self.toggle_view)
        shortcut(("F", "/"), self.open_search)
        shortcut(("R",), act("refresh"))
        shortcut(("C",), act("clear-config"))
        shortcut(("D",), self.act["show-resources"].toggle)
        shortcut(("P",), lambda: self.tabs.tabBar().setFocus(Qt.FocusReason.ShortcutFocusReason))
        shortcut(("Escape",), self._on_escape)
        shortcut(("A",), lambda: self._pin_selected() if services() else act("script-add")())
        shortcut(("X", "Delete"), lambda: self._unpin_selected() if services() else act("script-remove")())
        shortcut(("J",), lambda: services() and act("svc-logs")())
        shortcut(("I",), lambda: services() and act("svc-status")())

    # ------------------------------------------------------------------
    # UI construction
    # ------------------------------------------------------------------
    def _dim_label(self, text: str = "", alpha: float = 0.6) -> QtWidgets.QLabel:
        lbl = QtWidgets.QLabel(text)
        self._dim_labels.append((lbl, alpha))
        lbl.setStyleSheet(f"color: {dim_color(self, alpha)}")
        return lbl

    def _tool_button(self, action: QtGui.QAction) -> QtWidgets.QToolButton:
        button = QtWidgets.QToolButton()
        button.setDefaultAction(action)
        button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        return button

    def _icon_button(self, icon_: QtGui.QIcon, tip: str, checkable: bool = False) -> QtWidgets.QToolButton:
        button = QtWidgets.QToolButton()
        button.setIcon(icon_)
        button.setToolTip(tip)
        button.setCheckable(checkable)
        button.setAutoRaise(True)
        return button

    def _empty_state(self, icon_: QtGui.QIcon, title: str, subtitle: str,
                     button: QtWidgets.QPushButton | None = None
                     ) -> tuple[QtWidgets.QWidget, QtWidgets.QLabel, QtWidgets.QLabel]:
        page = QtWidgets.QWidget()
        box = QtWidgets.QVBoxLayout(page)
        box.addStretch(1)
        image = QtWidgets.QLabel()
        image.setPixmap(icon_.pixmap(96, 96))
        image.setAlignment(Qt.AlignmentFlag.AlignCenter)
        image.setEnabled(False)  # dimmed, like GTK's dim-label
        title_lbl = QtWidgets.QLabel(title)
        font = title_lbl.font()
        font.setPointSizeF(font.pointSizeF() * 1.5)
        font.setBold(True)
        title_lbl.setFont(font)
        title_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        sub_lbl = self._dim_label(subtitle)
        sub_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        sub_lbl.setWordWrap(True)
        for widget in (image, title_lbl, sub_lbl):
            box.addWidget(widget)
        if button is not None:
            box.addSpacing(6)
            box.addWidget(button, 0, Qt.AlignmentFlag.AlignHCenter)
        box.addStretch(1)
        return page, title_lbl, sub_lbl

    @staticmethod
    def _separator() -> QtWidgets.QFrame:
        line = QtWidgets.QFrame()
        line.setFrameShape(QtWidgets.QFrame.Shape.HLine)
        line.setFrameShadow(QtWidgets.QFrame.Shadow.Sunken)
        return line

    def _build_ui(self) -> None:
        # Tabs with the refresh button on the left and search / menu on the right.
        self.tabs = QtWidgets.QTabWidget()
        self.tabs.setDocumentMode(True)

        self.refresh_btn = self._icon_button(icon("view-refresh", SP.SP_BrowserReload),
                                             "Refresh systemd cache / reload scripts (r, F5)")
        self.refresh_btn.clicked.connect(self.on_refresh)
        self.tabs.setCornerWidget(self.refresh_btn, Qt.Corner.TopLeftCorner)

        self.search_btn = self._icon_button(icon("edit-find", SP.SP_FileDialogContentsView),
                                            "Search (f, /, Ctrl+F)", checkable=True)
        self.search_btn.toggled.connect(self._on_search_toggled)
        menu_btn = self._icon_button(icon(("open-menu", "application-menu", "format-justify-fill"),
                                          SP.SP_TitleBarMenuButton), "Main menu")
        menu_btn.setPopupMode(QtWidgets.QToolButton.ToolButtonPopupMode.InstantPopup)
        menu_btn.setMenu(self._build_main_menu())
        corner = QtWidgets.QWidget()
        corner_box = QtWidgets.QHBoxLayout(corner)
        corner_box.setContentsMargins(0, 0, 4, 0)
        corner_box.setSpacing(2)
        corner_box.addWidget(self.search_btn)
        corner_box.addWidget(menu_btn)
        self.tabs.setCornerWidget(corner, Qt.Corner.TopRightCorner)

        # Search bar (hidden until used).
        self.search_entry = QtWidgets.QLineEdit()
        self.search_entry.setPlaceholderText("Filter by name, description or path…")
        self.search_entry.setClearButtonEnabled(True)
        self.search_entry.setMaximumWidth(480)
        self.search_entry.textChanged.connect(lambda text: self._apply_query(text.strip()))
        self.search_entry.returnPressed.connect(self._focus_current_list)
        close_search = self._icon_button(icon("window-close", SP.SP_DialogCloseButton),
                                         "Clear the filter and close the search bar (Esc)")
        close_search.clicked.connect(self.close_search)
        self.search_bar = QtWidgets.QWidget()
        sbox = QtWidgets.QHBoxLayout(self.search_bar)
        sbox.setContentsMargins(8, 4, 8, 4)
        sbox.addStretch(1)
        sbox.addWidget(self.search_entry, 4)
        sbox.addStretch(1)
        sbox.addWidget(close_search)
        self.search_bar.hide()

        self.tabs.addTab(self._build_services_page(), "&Services")
        self.tabs.addTab(self._build_scripts_page(), "Scr&ipts")
        self.tabs.currentChanged.connect(self._on_view_switched)

        central = QtWidgets.QWidget()
        root = QtWidgets.QVBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        root.addWidget(self.search_bar)
        root.addWidget(self.tabs, 1)
        self.setCentralWidget(central)

        # Status bar.
        bar = self.statusBar()
        self.status_busy = dialogs.busy_indicator()
        self.status_icon = QtWidgets.QLabel()
        self.status_label = QtWidgets.QLabel()
        self.status_label.setSizePolicy(QtWidgets.QSizePolicy.Policy.Ignored,
                                        QtWidgets.QSizePolicy.Policy.Preferred)
        bar.addWidget(self.status_busy)
        bar.addWidget(self.status_icon)
        bar.addWidget(self.status_label, 1)
        if self.options.no_log:
            nolog = self._dim_label("audit log off")
            nolog.setToolTip("Started with --no-log: actions are not written to the audit log")
            bar.addPermanentWidget(nolog)
        self.counts_label = self._dim_label()
        bar.addPermanentWidget(self.counts_label)

    def _build_main_menu(self) -> QtWidgets.QMenu:
        menu = QtWidgets.QMenu(self)
        menu.addAction(self.act["show-resources"])
        menu.addAction(self.act["auto-refresh"])
        menu.addSection("Theme")
        for action in self.theme_group.actions():
            menu.addAction(action)
        menu.addSection("Toolkit (applies after restart)")
        for action in self.toolkit_group.actions():
            menu.addAction(action)
        menu.addSeparator()
        menu.addAction(self.act["open-config-dir"])
        menu.addAction(self.act["clear-config"])
        menu.addSeparator()
        menu.addAction(self.act["shortcuts"])
        menu.addAction(self.act["about"])
        menu.addAction(self.act["quit"])
        return menu

    # -- services page ----------------------------------------------------
    def _build_services_page(self) -> QtWidgets.QWidget:
        self.svc_model = ServiceModel(self)
        view = ListView(self._popup_context_menu)
        self.svc_view = view
        view.setModel(self.svc_model)
        view.setTextElideMode(Qt.TextElideMode.ElideRight)
        view.selectionModel().selectionChanged.connect(lambda *_: self._on_service_selected())
        view.doubleClicked.connect(self._on_service_activated)
        view.installEventFilter(self)
        header = view.header()
        header.setStretchLastSection(True)
        header.setSectionResizeMode(ServiceModel.C_PIN, QtWidgets.QHeaderView.ResizeMode.Fixed)
        for col, width in ((ServiceModel.C_PIN, 28), (ServiceModel.C_NAME, 240),
                           (ServiceModel.C_STATE, 120), (ServiceModel.C_UNIT, 90),
                           (ServiceModel.C_CPU, 70), (ServiceModel.C_MEM, 90), (ServiceModel.C_PID, 70)):
            header.resizeSection(col, width)

        # Loading / list / empty states.
        self.svc_stack = QtWidgets.QStackedWidget()
        loading = QtWidgets.QWidget()
        lbox = QtWidgets.QVBoxLayout(loading)
        lbox.addStretch(1)
        progress = dialogs.busy_indicator()
        progress.setFixedSize(160, 12)
        lbox.addWidget(progress, 0, Qt.AlignmentFlag.AlignHCenter)
        loading_lbl = QtWidgets.QLabel("Querying systemd…")
        loading_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lbox.addWidget(loading_lbl)
        lbox.addStretch(1)
        clear_btn = QtWidgets.QPushButton("Clear Search")
        clear_btn.clicked.connect(self.close_search)
        empty, _, _ = self._empty_state(icon("edit-find", SP.SP_FileDialogContentsView),
                                        "No Matching Services",
                                        "No service name or description matches the search filter.",
                                        clear_btn)
        self.svc_pages = {"loading": loading, "list": view, "empty": empty}
        for page in self.svc_pages.values():
            self.svc_stack.addWidget(page)

        # Details panel.
        self.d_name = QtWidgets.QLabel()
        self.d_desc = self._dim_label()
        self.d_badges = QtWidgets.QLabel()
        self.d_metrics = QtWidgets.QLabel()
        for lbl in (self.d_name, self.d_desc, self.d_badges, self.d_metrics):
            lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        for lbl in (self.d_name, self.d_desc):  # never let long text widen the window
            lbl.setSizePolicy(QtWidgets.QSizePolicy.Policy.Ignored, QtWidgets.QSizePolicy.Policy.Preferred)
        for lbl in (self.d_badges, self.d_metrics):
            lbl.setAlignment(Qt.AlignmentFlag.AlignRight)
        font = self.d_name.font()
        font.setPointSizeF(font.pointSizeF() * 1.05)
        self.d_name.setFont(font)
        details = QtWidgets.QGridLayout()
        details.setContentsMargins(14, 8, 14, 8)
        details.setHorizontalSpacing(18)
        details.addWidget(self.d_name, 0, 0)
        details.addWidget(self.d_desc, 1, 0)
        details.addWidget(self.d_badges, 0, 1)
        details.addWidget(self.d_metrics, 1, 1)
        details.setColumnStretch(0, 1)

        # Action bar.
        bar = QtWidgets.QHBoxLayout()
        bar.setContentsMargins(8, 4, 8, 8)
        for key in ("svc-toggle-active", "svc-restart"):
            bar.addWidget(self._tool_button(self.act[key]))
        bar.addSpacing(12)
        bar.addWidget(self._tool_button(self.act["svc-toggle-enabled"]))
        bar.addStretch(1)
        bar.addWidget(self._tool_button(self.act["svc-pin"]))
        bar.addSpacing(12)
        for key in ("svc-logs", "svc-status"):
            bar.addWidget(self._tool_button(self.act[key]))

        page = QtWidgets.QWidget()
        layout = QtWidgets.QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(self.svc_stack, 1)
        layout.addWidget(self._separator())
        layout.addLayout(details)
        layout.addLayout(bar)
        return page

    # -- scripts page -----------------------------------------------------
    def _build_scripts_page(self) -> QtWidgets.QWidget:
        self.scr_model = ScriptModel(self)
        view = ListView(self._popup_context_menu)
        self.scr_view = view
        view.setModel(self.scr_model)
        view.setTextElideMode(Qt.TextElideMode.ElideMiddle)
        view.selectionModel().selectionChanged.connect(lambda *_: self._on_script_selected())
        view.doubleClicked.connect(lambda *_: self.on_script_run())
        view.installEventFilter(self)
        header = view.header()
        header.setStretchLastSection(True)
        header.setSectionResizeMode(ScriptModel.C_ICON, QtWidgets.QHeaderView.ResizeMode.Fixed)
        header.resizeSection(ScriptModel.C_ICON, 28)
        header.resizeSection(ScriptModel.C_NAME, 220)

        add_btn = QtWidgets.QPushButton("&Add Script…")
        add_btn.setDefault(True)
        add_btn.clicked.connect(self.on_script_add)
        empty, self.scr_empty_title, self.scr_empty_sub = self._empty_state(
            icon(("utilities-terminal", "application-x-executable"), SP.SP_ComputerIcon),
            "No Scripts Yet", "Register shell scripts here to run them with one click.", add_btn)
        self.scr_empty_btn = add_btn
        self.scr_stack = QtWidgets.QStackedWidget()
        self.scr_stack.addWidget(view)
        self.scr_stack.addWidget(empty)
        self.scr_empty_page = empty

        self.s_details = QtWidgets.QLabel()
        self.s_details.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.s_details.setSizePolicy(QtWidgets.QSizePolicy.Policy.Ignored,
                                     QtWidgets.QSizePolicy.Policy.Preferred)
        details = QtWidgets.QHBoxLayout()
        details.setContentsMargins(14, 8, 14, 8)
        details.addWidget(self.s_details)

        bar = QtWidgets.QHBoxLayout()
        bar.setContentsMargins(8, 4, 8, 8)
        for key in ("script-run", "script-run-admin"):
            bar.addWidget(self._tool_button(self.act[key]))
        bar.addStretch(1)
        for key in ("script-add", "script-edit", "script-remove"):
            bar.addWidget(self._tool_button(self.act[key]))

        page = QtWidgets.QWidget()
        layout = QtWidgets.QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(self.scr_stack, 1)
        layout.addWidget(self._separator())
        layout.addLayout(details)
        layout.addLayout(bar)
        return page

    # ------------------------------------------------------------------
    # Status bar
    # ------------------------------------------------------------------
    def _status_icon(self, kind: str) -> QtGui.QIcon:
        if kind not in self._status_icons:
            names, fallback = STATUS_ICONS.get(kind, STATUS_ICONS["info"])
            self._status_icons[kind] = icon(names, fallback)
        return self._status_icons[kind]

    def set_status(self, text: str, kind: str = "info", busy: bool = False) -> None:
        self.status_label.setText(text)
        self.status_label.setToolTip(text)
        color = STATUS_COLORS.get(kind)
        style = f"color: {color};" if color else ""
        if kind == "error":
            style += " font-weight: bold;"
        self.status_label.setStyleSheet(style)
        self.status_busy.setVisible(busy)
        self.status_icon.setVisible(not busy)
        if not busy:
            self.status_icon.setPixmap(self._status_icon(kind).pixmap(16, 16))

    def _update_counts(self) -> None:
        if self.current_view == "services":
            pinned, system = self._visible_services
            text = f"{len(pinned) + len(system)} services · {len(pinned)} pinned"
        else:
            text = f"{len(self.scr_model.rows)} of {len(self.scripts.scripts)} scripts"
        if self.query:
            text += f" · filter “{self.query}”"
        self.counts_label.setText(text)

    # ------------------------------------------------------------------
    # Services: data
    # ------------------------------------------------------------------
    @property
    def current_view(self) -> str:
        return "scripts" if self.tabs.currentIndex() == 1 else "services"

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
        self.refresh_btn.setEnabled(False)

        # The worker only queries and returns data; the store is changed on the
        # GUI thread in done(), so pin/unpin made meanwhile cannot be overwritten.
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
            if self._closing:
                return
            self.refresh_btn.setEnabled(True)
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
            rows: list[str | None] = list(pinned)
            if pinned and system:
                rows.append(None)
            rows.extend(system)
            self.svc_model.set_rows(rows)
            if pinned and system:
                self.svc_view.setFirstColumnSpanned(len(pinned), QtCore.QModelIndex(), True)
            self._select_service(selected or (visible[0] if visible else None))
        else:
            self.svc_model.refresh()

        if not self._loaded:
            page = "loading"
        else:
            page = "list" if visible else "empty"
        self.svc_stack.setCurrentWidget(self.svc_pages[page])
        self._on_service_selected()
        self._update_counts()

    def _select_service(self, name: str | None) -> None:
        rows = self.svc_model.rows
        if not rows:
            return
        row = rows.index(name) if name is not None and name in rows else \
            next((i for i, n in enumerate(rows) if n is not None), None)
        if row is None:
            return
        index = self.svc_model.index(row, ServiceModel.C_NAME)
        self.svc_view.setCurrentIndex(index)
        self.svc_view.scrollTo(index)

    def _on_service_activated(self, index: QtCore.QModelIndex) -> None:
        if index.isValid() and self.svc_model.rows[index.row()] is not None:
            self.on_svc_status()

    def selected_service(self) -> str | None:
        rows = self.svc_view.selectionModel().selectedRows()
        if not rows or rows[0].row() >= len(self.svc_model.rows):
            return None
        return self.svc_model.rows[rows[0].row()]

    def _on_service_selected(self) -> None:
        name = self.selected_service()
        if name is None:
            self.d_name.setText("No service selected")
            for lbl in (self.d_desc, self.d_badges, self.d_metrics):
                lbl.setText("")
        else:
            info = self.services.get(name)
            dim = dim_color(self, 0.6)
            pin = "  ·  pinned" if self.services.is_pinned(name) else ""
            self.d_name.setText(f"<b>{esc(name)}</b><span style='color:{dim}'>.service{pin}</span>")
            self.d_desc.setText(esc(info.description))
            a_col = active_color(info.active) or "gray"
            u_col = UNIT_COLORS.get(info.unit, "gray")
            self.d_badges.setText(
                f"<span style='color:{a_col}'>● {esc(info.active)}</span>&nbsp;&nbsp;&nbsp;&nbsp;"
                f"<span style='color:{u_col}'>{esc(info.unit)}</span>")
            label_col = dim_color(self, 0.7)
            if info.pid:
                self.d_metrics.setText(
                    f"<span style='color:{label_col}'>CPU</span> {info.cpu:.1f} %&nbsp;&nbsp; "
                    f"<span style='color:{label_col}'>Memory</span> {info.mem_mb:.1f} MB&nbsp;&nbsp; "
                    f"<span style='color:{label_col}'>PID</span> {info.pid}")
            else:
                self.d_metrics.setText(f"<span style='color:{dim}'>No main process</span>")
        self._update_actions()

    # ------------------------------------------------------------------
    # Scripts: data
    # ------------------------------------------------------------------
    def _populate_scripts(self, select: str | None = None) -> None:
        selected = select or self.selected_script_name()
        visible = self.scripts.filtered(self.query)
        self.scr_model.set_scripts(visible)
        if visible:
            self.scr_stack.setCurrentWidget(self.scr_view)
            row = next((i for i, s in enumerate(visible) if s.name == selected), 0)
            index = self.scr_model.index(row, ScriptModel.C_NAME)
            self.scr_view.setCurrentIndex(index)
            self.scr_view.scrollTo(index)
        else:
            self.scr_stack.setCurrentWidget(self.scr_empty_page)
            if self.scripts.scripts:
                self.scr_empty_title.setText("No Matching Scripts")
                self.scr_empty_sub.setText("No script name or path matches the search filter.")
                self.scr_empty_btn.hide()
            else:
                self.scr_empty_title.setText("No Scripts Yet")
                self.scr_empty_sub.setText(
                    "Register shell scripts to run them with one click.\n"
                    f"They are stored in {self.scripts.config_file}")
                self.scr_empty_btn.show()
        self._on_script_selected()
        self._update_counts()

    def selected_script_name(self) -> str | None:
        rows = self.scr_view.selectionModel().selectedRows()
        if not rows or rows[0].row() >= len(self.scr_model.rows):
            return None
        return self.scr_model.rows[rows[0].row()][0].name

    def selected_script(self) -> Script | None:
        name = self.selected_script_name()
        return self.scripts.find(name) if name else None

    def _on_script_selected(self) -> None:
        script = self.selected_script()
        if script is None:
            self.s_details.setText(f"<span style='color:{dim_color(self, 0.6)}'>No script selected</span>")
        else:
            state = "" if script.exists else f"&nbsp;&nbsp; <span style='color:{C_ERROR}'>file not found</span>"
            self.s_details.setText(f"<b>{esc(script.name)}</b>&nbsp;&nbsp; "
                                   f"<span style='color:{dim_color(self, 0.7)}'>{esc(script.path)}</span>{state}")
        self._update_actions()

    # ------------------------------------------------------------------
    # Action sensitivity / labels
    # ------------------------------------------------------------------
    def _update_actions(self) -> None:
        name = self.selected_service() if hasattr(self, "svc_view") else None
        has_svc = name is not None and name not in self.busy
        for key in ("svc-toggle-active", "svc-restart", "svc-toggle-enabled"):
            self.act[key].setEnabled(has_svc)
        for key in ("svc-pin", "svc-logs", "svc-status"):
            self.act[key].setEnabled(name is not None)

        if name is not None:
            info = self.services.get(name)
            active = self.act["svc-toggle-active"]
            if info.is_active:
                active.setText("&Stop")
                active.setIcon(icon("media-playback-stop", SP.SP_MediaStop))
            else:
                active.setText("&Start")
                active.setIcon(icon("media-playback-start", SP.SP_MediaPlay))
            enabled = self.act["svc-toggle-enabled"]
            if info.is_enabled:
                enabled.setText("&Disable")
                enabled.setIcon(icon("process-stop", SP.SP_DialogCancelButton))
            else:
                enabled.setText("&Enable")
                enabled.setIcon(icon("object-select", SP.SP_DialogApplyButton))
            self.act["svc-pin"].setText("Un&pin" if self.services.is_pinned(name) else "&Pin")

        has_script = hasattr(self, "scr_view") and self.selected_script() is not None
        for key in ("script-run", "script-run-admin", "script-edit", "script-remove"):
            self.act[key].setEnabled(has_script)

    # ------------------------------------------------------------------
    # View switching & search
    # ------------------------------------------------------------------
    def toggle_view(self) -> None:
        self.tabs.setCurrentIndex(0 if self.current_view == "scripts" else 1)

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
        QtCore.QTimer.singleShot(0, self._focus_current_list)

    def _focus_current_list(self) -> None:
        (self.scr_view if self.current_view == "scripts" else self.svc_view).setFocus()

    def open_search(self) -> None:
        self.search_bar.show()
        self.search_btn.blockSignals(True)
        self.search_btn.setChecked(True)
        self.search_btn.blockSignals(False)
        self.search_entry.setFocus(Qt.FocusReason.ShortcutFocusReason)
        self.search_entry.selectAll()

    def close_search(self) -> None:
        had_query = bool(self.query)
        self.search_entry.clear()
        self._apply_query("")
        self.search_bar.hide()
        self.search_btn.blockSignals(True)
        self.search_btn.setChecked(False)
        self.search_btn.blockSignals(False)
        self._focus_current_list()
        if had_query:
            self.set_status("Search filter cleared.")

    def _on_search_toggled(self, checked: bool) -> None:
        if checked:
            self.open_search()
        else:
            self.close_search()

    def _on_escape(self) -> None:
        if self.query or self.search_bar.isVisible():
            self.close_search()
        else:
            self._focus_current_list()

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
        for col in ServiceModel.NUMERIC:
            self.svc_view.setColumnHidden(col, not visible)
        if save:
            self.save_setting(show_resources=visible)

    def _set_auto_refresh(self, enabled: bool, save: bool = True) -> None:
        if enabled:
            self.auto_timer.start()
        else:
            self.auto_timer.stop()
        if save:
            self.set_status(f"Auto-refresh every {AUTO_REFRESH_SECONDS} s enabled." if enabled
                            else "Auto-refresh disabled.")
            self.save_setting(auto_refresh=enabled)

    def _auto_refresh_tick(self) -> None:
        if self.current_view == "services" and not self._refreshing:
            self.refresh_services()

    def _on_theme_selected(self, theme: str) -> None:
        if theme == self.settings.prefs.theme:
            return
        self.theme.set_mode(theme)
        self.save_setting(theme=theme)

    def _on_toolkit_selected(self, toolkit: str) -> None:
        """Only saved here: the toolkit is chosen at startup, so it applies after a restart."""
        if toolkit == self.settings.prefs.toolkit:
            return
        self.save_setting(toolkit=toolkit)
        self.set_status(*toolkit_change_message(toolkit, TOOLKIT_QT, is_available(toolkit)))

    def on_open_config_dir(self) -> None:
        folder = self.paths.config_file.parent
        try:
            fsutil.ensure_dir(folder)
        except OSError as exc:
            self.set_status(f"Error: cannot open {folder}: {exc}", "error")
            return
        if not QtGui.QDesktopServices.openUrl(QtCore.QUrl.fromLocalFile(str(folder))):
            self.set_status(f"Error: cannot open {folder}", "error")

    def on_clear_config(self) -> None:
        files = [self.paths.config_file, self.paths.scripts_config_file]
        if not self.options.no_log:
            files.append(self.paths.log_file)
        listing = "<br>".join(f"<tt>{esc(str(f))}</tt>" for f in files)
        if not dialogs.confirm(self, "Delete config and log files?",
                               f"The following files will be deleted:<br>{listing}<br><br>"
                               "Pinned services and registered scripts will be lost.",
                               "_Delete"):
            self.set_status("Clear cancelled by user.")
            return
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

    def show_shortcuts(self) -> None:
        if self._shortcuts_dlg is not None:  # one window: pressing F1 again raises it
            self._shortcuts_dlg.show()
            self._shortcuts_dlg.raise_()
            self._shortcuts_dlg.activateWindow()
            return
        dlg = QtWidgets.QDialog(self)
        self._shortcuts_dlg = dlg
        dlg.destroyed.connect(self._on_shortcuts_destroyed)
        dlg.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        dlg.setWindowTitle("Keyboard Shortcuts")
        dlg.resize(620, 640)
        parts = []
        for title, items in SHORTCUTS:
            rows = "".join(f"<tr><td style='padding:3px 18px 3px 0'><b>{esc(accel_label(keys))}</b></td>"
                           f"<td style='padding:3px 0'>{esc(desc)}</td></tr>" for keys, desc in items)
            parts.append(f"<h3>{esc(title)}</h3><table>{rows}</table>")
        parts.append(f"<p style='color:{dim_color(self, 0.6)}'>Single-letter shortcuts work whenever "
                     "the text cursor is not in a text field.</p>")
        browser = QtWidgets.QTextBrowser()
        browser.setHtml("".join(parts))
        buttons = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(dlg.reject)
        layout = QtWidgets.QVBoxLayout(dlg)
        layout.addWidget(browser)
        layout.addWidget(buttons)
        dlg.show()

    def _on_shortcuts_destroyed(self, *_a) -> None:
        self._shortcuts_dlg = None

    def show_about(self) -> None:
        paths = self.paths
        log = esc(str(paths.log_file)) + (" (disabled)" if self.options.no_log else "")
        QtWidgets.QMessageBox.about(
            self, f"About {APP_NAME}",
            f"<h3>{esc(APP_NAME)} {esc(__version__)}</h3>"
            "<p>Monitor, manage, inspect and log systemd services, and manage and run user scripts.</p>"
            f"<p>Pinned services: <tt>{esc(str(paths.config_file))}</tt><br>"
            f"Scripts: <tt>{esc(str(paths.scripts_config_file))}</tt><br>"
            f"Settings: <tt>{esc(str(paths.prefs_file))}</tt><br>"
            f"Audit log: <tt>{log}</tt></p>"
            f"<p style='color:{dim_color(self, 0.6)}'>Qt {esc(QT_VERSION)} via {esc(API)}</p>")

    # ------------------------------------------------------------------
    # Persistent settings
    # ------------------------------------------------------------------
    def save_setting(self, **changes) -> None:
        error = self.settings.update(**changes)
        if error:
            self.set_status(f"Error: {error}", "error")

    def _save_geometry(self) -> None:
        maximized = self.isMaximized()
        if maximized:
            normal = self.normalGeometry()
            prefs = self.settings.prefs
            width, height = ((normal.width(), normal.height()) if normal.isValid() and normal.width() > 0
                             else (prefs.window_width, prefs.window_height))
        else:
            width, height = self.width(), self.height()
        self.save_setting(window_maximized=maximized, window_width=width, window_height=height)

    def changeEvent(self, event: QtCore.QEvent) -> None:
        super().changeEvent(event)
        if event.type() == QtCore.QEvent.Type.PaletteChange and self._initialized:
            # Colours derived from the palette (dimmed text) follow theme changes.
            for lbl, alpha in self._dim_labels:
                lbl.setStyleSheet(f"color: {dim_color(self, alpha)}")
            self._on_service_selected()
            self._on_script_selected()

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
            if not dialogs.confirm(self, f"{action.capitalize()} “{name}”?",
                                   f"Are you sure you want to {what} <b>{esc(name)}</b>?",
                                   f"_{action.capitalize()}"):
                self.set_status(f"Action cancelled: '{action}' on '{name}'.")
                return

        self.busy.add(name)
        self._update_actions()
        self.svc_model.refresh()
        self.set_status(f"Running systemctl {action} {name}…", busy=True)

        def done(result, error) -> None:
            self.busy.discard(name)
            if self._closing:
                return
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
            dialogs.TextViewerDialog(self, f"Journal: {name}", "journalctl -u " + name,
                                     lambda n: journal(name, n), with_lines=True,
                                     default_lines=self.settings.prefs.journal_lines,
                                     scroll_to_end=True,
                                     on_lines_changed=lambda n: self.save_setting(journal_lines=n))

    def on_svc_status(self) -> None:
        name = self.selected_service()
        if name:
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
            existing.raise_()
            existing.activateWindow()
            self.set_status(f"Script '{script.name}' is already running.", "warning")
            return
        how = " as root (sudo)" if as_admin else ""
        self.set_status(f"Running script '{script.name}'{how}…", "info")
        existing = self._run_dialogs.get(script.name)
        if existing is not None:  # reuse the finished window instead of opening a second one
            existing.script = Script(script.name, script.path)
            existing.as_admin = as_admin
            existing.raise_()
            existing.activateWindow()
            existing.start()
            return
        runner = dialogs.ScriptRunDialog(self, Script(script.name, script.path), self.scripts,
                                         self._on_script_finished, self.is_script_running,
                                         as_admin=as_admin)
        self._run_dialogs[script.name] = runner
        runner.destroyed.connect(lambda *_a, n=script.name, r=runner:
                                 self._run_dialogs.pop(n, None) if self._run_dialogs.get(n) is r else None)

    def is_script_running(self, path: str) -> bool:
        return any(r.running and r.script.path == path for r in self._run_dialogs.values())

    def running_scripts(self) -> list[dialogs.ScriptRunDialog]:
        return [r for r in self._run_dialogs.values() if r.running]

    def confirm_close(self) -> bool:
        """Before quitting: confirm, then terminate and log any running scripts."""
        running = self.running_scripts()
        if not running:
            return True
        names = ", ".join(f"<b>{esc(r.script.name)}</b>" for r in running)
        if not dialogs.confirm(self, "Scripts are still running",
                               f"Quitting terminates {names}.", "_Stop and Quit"):
            return False
        for runner in running:
            runner.terminate()
        return True

    def _on_script_finished(self, script: Script, code: int | None, note: str,
                            as_admin: bool = False) -> None:
        self.scripts.log_run(script.name, code, note, as_admin)
        if self._closing:
            return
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
        result = dialogs.ScriptEditDialog(self, self.scripts, self.paths.real_home, script).run()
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
        if not dialogs.confirm(self, f"Remove “{script.name}”?",
                               "The script is only removed from the list; the file "
                               f"<tt>{esc(script.path)}</tt> is kept.",
                               "_Remove"):
            return
        try:
            msg = self.scripts.remove(script.name)
        except OSError as exc:
            self.set_status(f"Error: cannot save {self.scripts.config_file}: {exc}", "error")
            return
        self._populate_scripts()
        self.set_status(msg)

    # ------------------------------------------------------------------
    # Context menu and list keys
    # ------------------------------------------------------------------
    def _popup_context_menu(self, view: ListView, pos: QtCore.QPoint) -> None:
        menu = QtWidgets.QMenu(self)
        if view is self.svc_view:
            if self.selected_service() is None:
                return
            for key in ("svc-toggle-active", "svc-restart", "svc-toggle-enabled", None,
                        "svc-status", "svc-logs", None, "svc-pin"):
                if key is None:
                    menu.addSeparator()
                else:
                    menu.addAction(self.act[key])
        else:
            if self.selected_script() is not None:
                for key in ("script-run", "script-run-admin", "script-edit", "script-remove"):
                    menu.addAction(self.act[key])
                menu.addSeparator()
            menu.addAction(self.act["script-add"])
        menu.exec(pos)
        menu.deleteLater()

    def eventFilter(self, obj: QtCore.QObject, event: QtCore.QEvent) -> bool:
        """Enter in the lists: service status / run script; Shift+Enter: run as admin."""
        if event.type() == QtCore.QEvent.Type.KeyPress and obj in (self.svc_view, self.scr_view):
            if event.key() in (enum_value(Qt.Key.Key_Return), enum_value(Qt.Key.Key_Enter)):
                mods = event.modifiers() & ~Qt.KeyboardModifier.KeypadModifier
                if mods == Qt.KeyboardModifier.NoModifier:
                    self.act["svc-status" if obj is self.svc_view else "script-run"].trigger()
                    return True
                if mods == Qt.KeyboardModifier.ShiftModifier and obj is self.scr_view:
                    self.act["script-run-admin"].trigger()
                    return True
        return super().eventFilter(obj, event)

    # ------------------------------------------------------------------
    # Closing
    # ------------------------------------------------------------------
    def closeEvent(self, event: QtGui.QCloseEvent) -> None:
        if not self.confirm_close():
            event.ignore()
            return
        self._closing = True
        self._save_geometry()
        self.auto_timer.stop()
        event.accept()
        QtWidgets.QApplication.quit()
