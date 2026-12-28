"""Log viewer and script editor behaviour shared by the GTK and Qt frontends.

The classes are mixins for the dialogs of both, as
:class:`lssm.runlogic.ScriptRunLogic` is for the run window.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Callable

from .scripts import Script, ScriptStore, invalid_entry_reason, normalize_path
from .uicommon import script_edit_hints


class TextViewerLogic:
    """Loads the text of a viewer in the background and keeps the scroll position.

    The dialog calls ``_init_viewer()`` first and sets ``_closed`` when it is
    closed.  It provides ``_run_in_thread`` and the hooks ``_lines()`` (how
    many lines to load), ``_show_loading(loading)``, ``_scroll_state()``
    (position, whether that is the end), ``_show_text(text)`` and
    ``_scroll_to(position)`` (None: the end).
    """

    _run_in_thread: Callable

    def _init_viewer(self, loader: Callable[[int], str], scroll_to_end: bool,
                     on_lines_changed: Callable[[int], None] | None) -> None:
        self.loader = loader
        self.scroll_to_end = scroll_to_end
        self.on_lines_changed = on_lines_changed
        self._loading = False
        self._reload_pending = False
        self._closed = False
        self._text: str | None = None  # what is shown

    def _on_lines_changed(self, *_a) -> None:
        if self.on_lines_changed is not None:
            self.on_lines_changed(self._lines())
        self.reload()

    def reload(self) -> None:
        if self._loading:
            self._reload_pending = True  # run again with the latest settings when done
            return
        self._reload_pending = False
        self._loading = True
        self._show_loading(True)
        lines = self._lines()
        self._run_in_thread(lambda: self.loader(lines), self._on_loaded)

    def _on_loaded(self, text: object, error: BaseException | None) -> None:
        self._loading = False
        if self._closed:  # meanwhile
            return
        self._show_loading(False)
        text = str(error) if error else (text or "(no output)")
        if text != self._text:
            position, at_end = self._scroll_state()
            first, self._text = self._text is None, text
            self._show_text(text)
            # A reload keeps the place the user scrolled to.
            self._scroll_to(None if self.scroll_to_end and (first or at_end) else position)
        if self._reload_pending:
            self.reload()


class ScriptEditLogic:
    """Checks what is entered for a script.

    The dialog calls ``_init_edit()`` first.  It provides ``markup_escape``
    (escapes text for its markup) and the hooks ``_entered()`` (the texts of
    the name and path fields) and ``_show_hints(ok, notes)`` (whether the
    entry can be saved, and markup lines to show).
    """

    markup_escape: Callable[[str], str]

    def _init_edit(self, store: ScriptStore, home: Path, script: Script | None) -> None:
        self.store = store
        self.home = home
        self.original = script

    def _values(self) -> tuple[str, str]:
        name, path = (text.strip() for text in self._entered())
        return name, normalize_path(path, self.home) if path else ""

    def _validate(self, *_a) -> None:
        self._show_hints(*script_edit_hints(self.store, self.original, *self._values(),
                                            self._entered()[1].strip(), self.markup_escape))

    def _result(self) -> tuple[str, str] | None:
        """The (name, path) to save; None if they cannot be."""
        name, path = self._values()
        return (name, path) if name and path and invalid_entry_reason(name, path) is None else None

    def _browse_folder(self) -> str | None:
        """The folder of the entered path, if there is one."""
        folder = os.path.dirname(self._values()[1])
        return folder if folder and os.path.isdir(folder) else None
