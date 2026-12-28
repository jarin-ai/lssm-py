"""The list widget of the main window's two views - the counterpart of ``ListView`` in :mod:`lssm.qt.window`."""

from __future__ import annotations

from typing import Callable

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
from gi.repository import Gdk, Gio, GLib, GObject, Gtk, Pango  # noqa: E402


class ListRow(GObject.Object):
    """One row of the services or scripts list (a ``Gio.ListStore`` item)."""

    __gtype_name__ = "LssmListRow"

    def __init__(self, name: str, path: str = "", separator: bool = False,
                 exists: bool = True) -> None:
        super().__init__()
        self.name = name            # service or script name
        self.path = path            # script path (scripts list only)
        self.separator = separator  # the "pinned · systemctl" divider (services list only)
        # Whether the script file exists, checked when the list is filled
        # rather than on every cell bind (scripts list only).
        self.exists = exists


# Builds a cell widget / fills it from (widget, row, row is selected).
CellSetup = Callable[[], Gtk.Widget]
CellUpdate = Callable[[Gtk.Widget, ListRow, bool], None]


def text_cell(min_width: int = 0, xalign: float = 0.0,
              ellipsize: Pango.EllipsizeMode = Pango.EllipsizeMode.END) -> CellSetup:
    def setup() -> Gtk.Label:
        label = Gtk.Label(xalign=xalign, ellipsize=ellipsize)
        if min_width:
            label.set_size_request(min_width, -1)
        return label
    return setup


class ListView:
    """A ``Gtk.ColumnView`` (which cannot be subclassed) of :class:`ListRow` items.

    ``on_context_menu(view, x, y)`` is called for a right click, the Menu key
    and Shift+F10, with the place for the menu in the widget's coordinates.
    """

    def __init__(self, on_context_menu: Callable[["ListView", float, float], None]) -> None:
        self._on_context_menu = on_context_menu
        self.store = Gio.ListStore.new(ListRow)
        self.selection = Gtk.SingleSelection(model=self.store, autoselect=False, can_unselect=True)
        self.widget = Gtk.ColumnView(model=self.selection, reorderable=False)
        # Holds the scrolled list and its context menu; the window adds this one.
        self.frame = Gtk.Box()
        self.frame.append(Gtk.ScrolledWindow(hexpand=True, vexpand=True, child=self.widget))
        # Bound cells, each with the function that re-fills it.
        self._cells: dict[Gtk.ListItem, Callable[[Gtk.ListItem], None]] = {}
        self._popover: Gtk.PopoverMenu | None = None

        click = Gtk.GestureClick(button=Gdk.BUTTON_SECONDARY)
        # Not on "pressed": the release would go to the open menu, and GTK warns
        # about a release without a press ("Broken accounting of active state").
        click.connect("released", self._on_right_click)
        self.widget.add_controller(click)
        keys = Gtk.ShortcutController()
        keys.add_shortcut(Gtk.Shortcut.new(
            Gtk.ShortcutTrigger.parse_string("Menu|<Shift>F10"),
            Gtk.CallbackAction.new(lambda *_: self._on_menu_key())))
        self.widget.add_controller(keys)

    @property
    def selected_row(self) -> ListRow | None:
        return self.selection.get_selected_item()

    def set_rows(self, rows: list[ListRow]) -> None:
        self.store.splice(0, self.store.get_n_items(), rows)

    def add_column(self, title: str, setup: CellSetup, update: CellUpdate, *,
                   expand: bool = False, fixed_width: int = 0, resizable: bool = True,
                   align_end: bool = False) -> Gtk.ColumnViewColumn:
        """Append a column whose cells are built by ``setup`` and filled by ``update``.

        A cell is re-filled when its row is (un)selected, and bound cells are
        remembered so that refresh() can re-fill them when the data
        behind them (service state, …) changes.
        ``align_end`` right-aligns the header title (for right-aligned values).
        """
        cells = self._cells

        def fill(item: Gtk.ListItem) -> None:
            update(item.get_child(), item.get_item(), item.get_selected())

        def setup_cell(_f, item: Gtk.ListItem) -> None:
            item.set_child(setup())
            item.connect("notify::selected", lambda it, _p: it.get_item() is not None and fill(it))

        def bind(_f, item: Gtk.ListItem) -> None:
            cells[item] = fill
            fill(item)

        factory = Gtk.SignalListItemFactory()
        factory.connect("setup", setup_cell)
        factory.connect("bind", bind)
        factory.connect("unbind", lambda _f, item: cells.pop(item, None))
        column = Gtk.ColumnViewColumn(title=title, factory=factory, expand=expand, resizable=resizable)
        if fixed_width:
            column.set_fixed_width(fixed_width)
        self.widget.append_column(column)
        if align_end:
            self._align_header_end(title)
        return column

    def _align_header_end(self, title: str) -> None:
        """Right-align the header title ``title``.

        Gtk.ColumnViewColumn has no header alignment API, so this finds the
        title label inside the header row and moves its box to the end. It does
        nothing if GTK lays the header out differently.
        """
        pending = [self.widget.get_first_child()]  # the header row comes first
        while pending:
            widget = pending.pop()
            if widget is None:
                continue
            if isinstance(widget, Gtk.Label) and widget.get_label() == title:
                widget.get_parent().set_halign(Gtk.Align.END)
                return
            pending += [widget.get_first_child(), widget.get_next_sibling()]

    def refresh(self) -> None:
        """Re-fill the visible cells from the current data."""
        for item, fill in list(self._cells.items()):
            fill(item)

    def select(self, position: int) -> None:
        """Select ``position``, scroll it into view and move the keyboard cursor there."""
        if hasattr(self.widget, "scroll_to"):  # GTK >= 4.12
            self.widget.scroll_to(position, None, Gtk.ListScrollFlags.FOCUS | Gtk.ListScrollFlags.SELECT, None)
        else:
            self._select_compat(position)

    def _select_compat(self, position: int) -> None:
        """GTK < 4.12 version of select(): Gtk.ColumnView has no scroll_to()."""
        self.selection.set_selected(position)
        # The inner list's "list.scroll-to-item" action is reachable from any of its cells.
        anchor = next((item.get_child() for item in self._cells), None)
        if anchor is not None:
            anchor.activate_action("list.scroll-to-item", GLib.Variant("u", position))
        # Like scroll_to(FOCUS): move the keyboard cursor only if the list has the focus.
        if self.widget.get_state_flags() & Gtk.StateFlags.FOCUS_WITHIN:
            row = self._row_widget(position)
            if row is not None:
                row.grab_focus()

    def _rows(self) -> dict[Gtk.Widget, int]:
        """The row widgets that show bound items, with their positions."""
        rows: dict[Gtk.Widget, int] = {}
        for item in self._cells:
            widget = item.get_child()
            while widget is not None and widget is not self.widget:
                parent = widget.get_parent()
                if isinstance(parent, Gtk.ListView):  # the list inside the column view
                    rows[widget] = item.get_position()
                    break
                widget = parent
        return rows

    def _row_widget(self, position: int) -> Gtk.Widget | None:
        """The row widget showing ``position``, if that row is currently bound."""
        return next((row for row, pos in self._rows().items() if pos == position), None)

    def is_divider(self, position: int) -> bool:
        row = self.store.get_item(position) if position >= 0 else None
        return row is not None and row.separator

    def _row_at(self, x: float, y: float) -> int | None:
        """Position of the row at (x, y) in the widget's coordinates, if any."""
        rows = self._rows()
        widget = self.widget.pick(x, y, Gtk.PickFlags.DEFAULT)
        while widget is not None and widget is not self.widget:
            if widget in rows:
                return rows[widget]
            widget = widget.get_parent()
        return None

    def _row_bounds(self, position: int):
        """Bounds of the row at ``position`` in the widget's coordinates, if it is shown."""
        row = self._row_widget(position)
        if row is not None and row.get_mapped():
            ok, rect = row.compute_bounds(self.widget)
            if ok:
                return rect
        return None

    # -- context menu -------------------------------------------------------
    def show_menu(self, menu: Gio.MenuModel, x: float, y: float) -> None:
        """Show ``menu`` as a context menu at (x, y) in the widget's coordinates."""
        # The popover belongs to the frame: a Gtk.ColumnView cannot host popover
        # children (GTK reports a CSS node assertion), and a Gtk.ScrolledWindow does
        # not resize them when the menu adds its separators, which cuts off the end.
        parent = self.frame
        if hasattr(self.widget, "compute_point"):  # GTK >= 4.12
            from gi.repository import Graphene
            ok, point = self.widget.compute_point(parent, Graphene.Point().init(x, y))
            if ok:
                x, y = point.x, point.y
        else:
            x, y = self.widget.translate_coordinates(parent, x, y) or (x, y)
        if self._popover is None:
            # One popover, kept until the window closes: until the mouse moves,
            # GTK takes it to be inside a closed menu, and crashes if that is gone.
            self._popover = popover = Gtk.PopoverMenu.new_from_model(None)
            popover.set_parent(parent)
            popover.set_has_arrow(False)
            popover.set_halign(Gtk.Align.START)
            popover.connect("closed", lambda *_: self.widget.grab_focus())
            parent.connect("unrealize", lambda *_: popover.unparent())
        self._popover.set_menu_model(menu)
        rect = Gdk.Rectangle()
        rect.x, rect.y, rect.width, rect.height = int(x), int(y), 1, 1
        self._popover.set_pointing_to(rect)
        self._popover.popup()

    def _on_right_click(self, gesture: Gtk.GestureClick, _n: int, x: float, y: float) -> None:
        gesture.set_state(Gtk.EventSequenceState.CLAIMED)
        position = self._row_at(x, y)
        if position is not None and not self.is_divider(position):
            self.widget.grab_focus()
            self.select(position)
        self._on_context_menu(self, x, y)

    def _on_menu_key(self) -> bool:
        """Open the menu below the selected row."""
        rect = self._row_bounds(self.selection.get_selected())
        if rect is not None:
            self._on_context_menu(self, 24, rect.get_y() + rect.get_height())
        else:
            self._on_context_menu(self, self.widget.get_width() / 2, self.widget.get_height() / 2)
        return True
