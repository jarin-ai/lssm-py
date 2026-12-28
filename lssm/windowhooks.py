"""What the GTK and Qt main windows provide for the behaviour they share."""

from __future__ import annotations

from pathlib import Path
from typing import Callable

from .scripts import Script


class WindowHooks:
    """The toolkit side of a main window; both ``MainWindow`` classes implement every method.

    They also set the class attributes and ``current_view`` ("services" or
    "scripts").  Texts called markup are Pango markup in GTK and HTML in Qt.
    """

    TextViewer: type  # its TextViewerDialog
    ScriptRunner: type  # its ScriptRunDialog
    markup_escape: Callable[[str], str]
    _run_in_thread: Callable
    current_view: str

    # -- the lists ----------------------------------------------------------
    def selected_service(self) -> str | None:
        raise NotImplementedError

    def selected_script_name(self) -> str | None:
        raise NotImplementedError

    def _set_service_rows(self, rows: list[str | None]) -> None:
        """Replace the rows of the services list; None is the divider."""
        raise NotImplementedError

    def _refresh_service_rows(self) -> None:
        """Draw the same rows again: the data behind them changed."""
        raise NotImplementedError

    def _select_service_row(self, position: int) -> None:
        raise NotImplementedError

    def _set_script_rows(self, scripts: list[Script]) -> None:
        raise NotImplementedError

    def _select_script_row(self, position: int) -> None:
        raise NotImplementedError

    def _show_page(self, view: str, page: str, title: str, subtitle: str, button: bool) -> None:
        """Show ``page`` ("loading", "list" or "empty") of the list ``view``.

        The texts and whether there is a button belong to the "empty" page.
        """
        raise NotImplementedError

    def _focus_current_list(self) -> object:
        raise NotImplementedError

    # -- the details --------------------------------------------------------
    def _dim(self, text: str, alpha: float) -> str:
        """Markup for ``text`` (itself markup) in a colour closer to the background."""
        raise NotImplementedError

    def _colored(self, text: str, color: str) -> str:
        raise NotImplementedError

    def _show_service_details(self, name: str, description: str, badges: str, metrics: str) -> None:
        """All are markup except ``description``."""
        raise NotImplementedError

    def _show_script_details(self, text: str) -> None:
        """``text`` is markup."""
        raise NotImplementedError

    # -- actions and status -------------------------------------------------
    def set_status(self, text: str, kind: str = "info", busy: bool = False) -> None:
        raise NotImplementedError

    def _show_counts(self, text: str) -> None:
        raise NotImplementedError

    def _show_refreshing(self, running: bool) -> None:
        raise NotImplementedError

    def _set_action_enabled(self, key: str, enabled: bool) -> None:
        raise NotImplementedError

    def _show_service_buttons(self, buttons: dict[str, tuple[str, str | None]]) -> None:
        """Show what ``service_buttons()`` returned."""
        raise NotImplementedError

    # -- dialogs and the rest -----------------------------------------------
    def _confirm(self, title: str, body: str, accept_label: str,
                 on_accept: Callable[[], None], on_cancel: Callable[[], None] | None = None) -> None:
        """Ask a yes/no question; call one of the callbacks once it is answered."""
        raise NotImplementedError

    def _edit_script(self, script: Script | None) -> None:
        """Open the Add (None) / Edit dialog; its result goes to ``_save_edited_script()``."""
        raise NotImplementedError

    def _open_folder(self, folder: Path) -> None:
        raise NotImplementedError

    def _run_auto_refresh(self, enabled: bool) -> None:
        """Start or stop the timer that calls ``_auto_refresh_tick()``."""
        raise NotImplementedError

    def _defer(self, callback: Callable[[], object]) -> None:
        """Call ``callback`` once the main loop is idle."""
        raise NotImplementedError

    def _is_closed(self) -> bool:
        raise NotImplementedError
