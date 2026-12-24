"""Dialogs: confirmation, text viewers (journal / status), script editor and runner.

GTK 4 has no blocking ``dialog.run()``: dialogs report their result through
callbacks once the user answers.
"""

from __future__ import annotations

import codecs
import os
import re
import subprocess
import threading
from pathlib import Path
from typing import Callable

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
from gi.repository import Gdk, Gio, GLib, Gtk, Pango  # noqa: E402

try:  # VTE gives scripts a real, interactive terminal.
    gi.require_version("Vte", "3.91")  # the GTK 4 build of VTE
    from gi.repository import Vte  # noqa: E402
    HAVE_VTE = True
except (ValueError, ImportError):
    Vte = None
    HAVE_VTE = False

from ..scripts import (ElevationError, Script, ScriptStore, build_run_argv,  # noqa: E402
                       invalid_entry_reason, normalize_path, terminate_process_group)
from ..uicommon import (FOLLOW_SECONDS, STATUS_COLORS, TERMINATED_NOTE,  # noqa: E402
                        classify_log_line, exit_code_from_returncode, script_edit_hints,
                        script_result_banner)


def connect_window_closed(window: Gtk.Window, callback: Callable[[], None]) -> None:
    """Call ``callback`` when ``window`` is closed or destroyed.

    GTK 4 emits "destroy" only once the last reference goes, and Python keeps
    one, so a closed window would never report it before the app exits.  A
    destroyed window is unrealized at once (hiding one does not unrealize it).
    """
    window.connect("unrealize", lambda *_: callback())


def run_in_thread(work: Callable[[], object], done: Callable[[object, BaseException | None], None]) -> None:
    """Run ``work`` in a daemon thread and deliver its result to ``done`` on the GTK main loop."""
    def worker() -> None:
        try:
            result, error = work(), None
        except Exception as exc:  # noqa: BLE001 - reported to the UI
            result, error = None, exc
        GLib.idle_add(lambda: done(result, error) and False)
    threading.Thread(target=worker, daemon=True).start()


def confirm(parent: Gtk.Window, title: str, body: str, accept_label: str,
            on_accept: Callable[[], None], on_cancel: Callable[[], None] | None = None,
            destructive: bool = True) -> Gtk.Window:
    """Ask a yes/no question; calls ``on_accept`` or ``on_cancel`` once answered."""
    dialog = Gtk.MessageDialog(
        transient_for=parent, modal=True, message_type=Gtk.MessageType.QUESTION,
        buttons=Gtk.ButtonsType.NONE, text=title,
        secondary_text=body, secondary_use_markup=True,
    )
    dialog.add_button("_Cancel", Gtk.ResponseType.CANCEL)
    accept = dialog.add_button(accept_label, Gtk.ResponseType.ACCEPT)
    accept.add_css_class("destructive-action" if destructive else "suggested-action")
    dialog.set_default_response(Gtk.ResponseType.CANCEL)
    answered = False

    def on_response(_dialog: Gtk.Dialog, response: int) -> None:
        nonlocal answered
        if answered:
            return
        answered = True
        dialog.destroy()
        callback = on_accept if response == Gtk.ResponseType.ACCEPT else on_cancel
        if callback is not None:
            callback()

    dialog.connect("response", on_response)
    dialog.present()
    return dialog


class _Titles(Gtk.Box):
    """Header bar title with a subtitle (GTK 4's HeaderBar has no subtitle)."""

    def __init__(self, title: str, subtitle: str = "") -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL, valign=Gtk.Align.CENTER)
        self.title = Gtk.Label(label=title, ellipsize=Pango.EllipsizeMode.END, single_line_mode=True)
        self.title.add_css_class("title")
        self.subtitle = Gtk.Label(label=subtitle, ellipsize=Pango.EllipsizeMode.MIDDLE,
                                  single_line_mode=True, visible=bool(subtitle))
        self.subtitle.add_css_class("subtitle")
        self.subtitle.add_css_class("dim-label")
        self.append(self.title)
        self.append(self.subtitle)

    def set_subtitle(self, text: str) -> None:
        self.subtitle.set_text(text)
        self.subtitle.set_visible(bool(text))


def _header_window(parent: Gtk.Window, title: str, subtitle: str,
                   width: int, height: int) -> tuple[Gtk.Window, Gtk.HeaderBar, _Titles]:
    window = Gtk.Window(transient_for=parent, modal=False, destroy_with_parent=True,
                        title=title, default_width=width, default_height=height)
    header = Gtk.HeaderBar()
    titles = _Titles(title, subtitle)
    header.set_title_widget(titles)
    window.set_titlebar(header)
    return window, header, titles


# A line and its terminator, as Gtk.TextBuffer splits lines.
_BUFFER_LINE_RE = re.compile("([^\r\n\u2029]*)(?:\r\n|[\r\n\u2029]|\\Z)")


def _iter_at_line(buffer: Gtk.TextBuffer, line: int) -> Gtk.TextIter:
    result = buffer.get_iter_at_line(line)  # GTK 4: (valid, iter)
    return result[1] if isinstance(result, tuple) else result


# ---------------------------------------------------------------------------
# Text viewer (journalctl / systemctl status)
# ---------------------------------------------------------------------------

class TextViewerDialog:
    """Read-only monospace viewer with reload, optional line count and follow mode."""

    def __init__(self, parent: Gtk.Window, title: str, subtitle: str,
                 loader: Callable[[int], str], with_lines: bool = False,
                 default_lines: int = 30, scroll_to_end: bool = False,
                 on_lines_changed: Callable[[int], None] | None = None) -> None:
        self.loader = loader
        self.on_lines_changed = on_lines_changed
        self.scroll_to_end = scroll_to_end
        self._follow_id = 0
        self._loading = False
        self._reload_pending = False
        self._closed = False
        self._text: str | None = None  # what is shown

        self.dialog, header, _ = _header_window(parent, title, subtitle, 960, 620)
        connect_window_closed(self.dialog, self._on_closed)
        keys = Gtk.EventControllerKey()
        keys.connect("key-pressed", self._on_key)
        self.dialog.add_controller(keys)

        reload_btn = Gtk.Button(icon_name="view-refresh-symbolic", tooltip_text="Reload (F5)")
        reload_btn.connect("clicked", lambda *_: self.reload())
        header.pack_start(reload_btn)

        self.spinner = Gtk.Spinner()
        header.pack_start(self.spinner)

        self.lines_spin = None
        self.follow_btn = None
        if with_lines:
            self.follow_btn = Gtk.ToggleButton(label="Follow")
            self.follow_btn.set_tooltip_text(f"Reload automatically every {FOLLOW_SECONDS} seconds")
            self.follow_btn.connect("toggled", self._on_follow_toggled)
            header.pack_end(self.follow_btn)

            self.lines_spin = Gtk.SpinButton.new_with_range(10, 100000, 10)
            self.lines_spin.set_value(default_lines)
            self.lines_spin.set_tooltip_text("Number of journal lines to show")
            self.lines_spin.connect("value-changed", self._on_lines_changed)
            box = Gtk.Box(spacing=6)
            box.append(Gtk.Label(label="Lines"))
            box.append(self.lines_spin)
            header.pack_end(box)

        self.buffer = Gtk.TextBuffer()
        self.buffer.create_tag("error", foreground=STATUS_COLORS["error"], weight=Pango.Weight.BOLD)
        self.buffer.create_tag("warn", foreground=STATUS_COLORS["warning"])
        self.buffer.create_tag("ok", foreground=STATUS_COLORS["success"], weight=Pango.Weight.BOLD)
        self._end = self.buffer.create_mark(None, self.buffer.get_end_iter(), False)
        view = Gtk.TextView(buffer=self.buffer, editable=False, cursor_visible=False,
                            monospace=True, wrap_mode=Gtk.WrapMode.NONE)
        view.set_left_margin(12)
        view.set_right_margin(12)
        view.set_top_margin(8)
        view.set_bottom_margin(8)
        self.view = view
        self.dialog.set_child(Gtk.ScrolledWindow(hexpand=True, vexpand=True, child=view))
        self.dialog.present()
        self.reload()

    def _on_lines_changed(self, *_a) -> None:
        if self.on_lines_changed is not None:
            self.on_lines_changed(self._lines())
        self.reload()

    def _lines(self) -> int:
        return int(self.lines_spin.get_value()) if self.lines_spin else 0

    def reload(self) -> None:
        if self._loading:
            self._reload_pending = True  # run again with the latest settings when done
            return
        self._reload_pending = False
        self._loading = True
        self.spinner.start()
        lines = self._lines()
        run_in_thread(lambda: self.loader(lines), self._on_loaded)

    def _on_loaded(self, text: object, error: BaseException | None) -> None:
        self._loading = False
        if self._closed:  # dialog closed meanwhile
            return
        self.spinner.stop()
        # set_text() stops at a NUL character; the highlighting offsets must match.
        text = (str(error) if error else (text or "(no output)")).replace("\0", "\ufffd")
        if text != self._text:
            adj = self.view.get_vadjustment()
            position = adj.get_value()
            # _scroll_end stops at the end of the text, above the margin.
            at_end = position >= adj.get_upper() - adj.get_page_size() - self.view.get_bottom_margin() - 2
            first, self._text = self._text is None, text
            self.buffer.set_text(text)
            self._highlight(text)
            if self.scroll_to_end and (first or at_end):
                GLib.idle_add(self._scroll_end)
            else:  # a reload keeps the place the user scrolled to (as in the Qt viewer)
                GLib.idle_add(self._scroll_to, position)
        if self._reload_pending:
            self.reload()

    def _scroll_end(self) -> bool:
        if not self._closed:
            # Unlike an iter, a mark is scrolled to once the new lines are measured.
            self.view.scroll_to_mark(self._end, 0.0, False, 0.0, 1.0)
        return False

    def _scroll_to(self, position: float) -> bool:
        if not self._closed:
            adj = self.view.get_vadjustment()
            adj.set_value(min(position, max(0.0, adj.get_upper() - adj.get_page_size())))
        return False

    def _highlight(self, text: str) -> None:
        """Tag the lines of ``text``, which is the buffer's whole content.

        Lines are classified in Python; the buffer is only touched once per
        run of consecutive lines with the same tag, located by character offset.
        """
        buffer = self.buffer
        runs: list[list] = []  # [tag, start, end of text, end of line break]
        for match in _BUFFER_LINE_RE.finditer(text):
            tag = classify_log_line(match.group(1))
            if tag is None:
                continue
            run = runs[-1] if runs else None
            if run is not None and run[0] == tag and run[3] == match.start():
                run[2], run[3] = match.end(1), match.end()
            else:
                runs.append([tag, match.start(), match.end(1), match.end()])
        for tag, start, end, _next in runs:
            buffer.apply_tag_by_name(tag, buffer.get_iter_at_offset(start),
                                     buffer.get_iter_at_offset(end))

    def _on_follow_toggled(self, btn: Gtk.ToggleButton) -> None:
        if btn.get_active() and not self._follow_id:
            self._follow_id = GLib.timeout_add_seconds(FOLLOW_SECONDS, self._follow_tick)
            self.reload()
        elif not btn.get_active() and self._follow_id:
            GLib.source_remove(self._follow_id)
            self._follow_id = 0

    def _follow_tick(self) -> bool:
        self.reload()
        return True

    def _on_key(self, _ctrl, keyval: int, _keycode: int, _state) -> bool:
        if keyval == Gdk.KEY_F5:
            self.reload()
            return True
        if keyval == Gdk.KEY_Escape:
            self.dialog.close()
            return True
        return False

    def _on_closed(self) -> None:
        self._closed = True
        if self._follow_id:
            GLib.source_remove(self._follow_id)
            self._follow_id = 0


# ---------------------------------------------------------------------------
# Add / edit script
# ---------------------------------------------------------------------------

class ScriptEditDialog:
    """Ask for a script name and a path; ``on_done`` gets ``(name, path)`` or ``None``."""

    def __init__(self, parent: Gtk.Window, store: ScriptStore, home: Path,
                 script: Script | None, on_done: Callable[[tuple[str, str] | None], None]) -> None:
        self.store = store
        self.home = home
        self.original = script
        self.on_done = on_done
        self._chooser: Gtk.FileChooserNative | None = None
        self._answered = False
        editing = script is not None

        self.dialog = Gtk.Dialog(transient_for=parent, modal=True, use_header_bar=True,
                                 title="Edit Script" if editing else "Add Script")
        self.dialog.add_button("_Cancel", Gtk.ResponseType.CANCEL)
        self.ok_btn = self.dialog.add_button("_Save" if editing else "_Add", Gtk.ResponseType.OK)
        self.ok_btn.add_css_class("suggested-action")
        self.dialog.set_default_response(Gtk.ResponseType.OK)
        self.dialog.set_default_size(560, -1)

        grid = Gtk.Grid(row_spacing=10, column_spacing=12, margin_top=18, margin_bottom=18,
                        margin_start=18, margin_end=18)

        intro = Gtk.Label(xalign=0, wrap=True)
        intro.set_markup("Register a shell script to run with <tt>bash</tt>.\n"
                         f"<small>Config file: <tt>{GLib.markup_escape_text(str(store.config_file))}</tt></small>")
        intro.add_css_class("dim-label")
        grid.attach(intro, 0, 0, 3, 1)

        self.name_entry = Gtk.Entry(hexpand=True, activates_default=True,
                                    placeholder_text="e.g. backup")
        grid.attach(Gtk.Label(label="_Name", use_underline=True, xalign=1,
                              mnemonic_widget=self.name_entry), 0, 1, 1, 1)
        grid.attach(self.name_entry, 1, 1, 2, 1)

        self.path_entry = Gtk.Entry(hexpand=True, activates_default=True,
                                    placeholder_text="~/scripts/backup.sh")
        grid.attach(Gtk.Label(label="_Path", use_underline=True, xalign=1,
                              mnemonic_widget=self.path_entry), 0, 2, 1, 1)
        grid.attach(self.path_entry, 1, 2, 1, 1)
        browse = Gtk.Button(label="_Browse…", use_underline=True)
        browse.connect("clicked", self._on_browse)
        grid.attach(browse, 2, 2, 1, 1)

        self.hint = Gtk.Label(xalign=0, wrap=True)
        self.hint.add_css_class("dim-label")
        grid.attach(self.hint, 1, 3, 2, 1)

        self.dialog.get_content_area().append(grid)

        if script:
            self.name_entry.set_text(script.name)
            self.path_entry.set_text(script.path)
        self.name_entry.connect("changed", self._validate)
        self.path_entry.connect("changed", self._validate)
        self._validate()
        self.dialog.connect("response", self._on_response)
        self.dialog.present()

    def _values(self) -> tuple[str, str]:
        name = self.name_entry.get_text().strip()
        raw = self.path_entry.get_text().strip()
        return name, normalize_path(raw, self.home) if raw else ""

    def _validate(self, *_a) -> None:
        name, path = self._values()
        ok, notes = script_edit_hints(self.store, self.original, name, path,
                                      self.path_entry.get_text().strip(), GLib.markup_escape_text)
        self.ok_btn.set_sensitive(ok)
        self.hint.set_markup("\n".join(notes))
        self.hint.set_visible(bool(notes))

    def _on_browse(self, _btn: Gtk.Button) -> None:
        if self._chooser is not None:
            return
        chooser = Gtk.FileChooserNative(title="Select Script", transient_for=self.dialog,
                                        modal=True, action=Gtk.FileChooserAction.OPEN)
        sh_filter = Gtk.FileFilter()
        sh_filter.set_name("Shell scripts")
        sh_filter.add_pattern("*.sh")
        sh_filter.add_pattern("*.bash")
        chooser.add_filter(sh_filter)
        all_filter = Gtk.FileFilter()
        all_filter.set_name("All files")
        all_filter.add_pattern("*")
        chooser.add_filter(all_filter)
        current = self._values()[1]
        if current and os.path.isdir(os.path.dirname(current)):
            try:
                chooser.set_current_folder(Gio.File.new_for_path(os.path.dirname(current)))
            except GLib.Error:
                pass
        chooser.connect("response", self._on_browse_response)
        self._chooser = chooser  # keep a reference while it is shown
        chooser.show()

    def _on_browse_response(self, chooser: Gtk.FileChooserNative, response: int) -> None:
        self._chooser = None
        file = chooser.get_file() if response == Gtk.ResponseType.ACCEPT else None
        filename = file.get_path() if file is not None else None
        chooser.destroy()
        if filename:
            self.path_entry.set_text(filename)
            if not self.name_entry.get_text().strip():
                self.name_entry.set_text(Path(filename).stem)

    def _on_response(self, dialog: Gtk.Dialog, response: int) -> None:
        if self._answered:
            return
        self._answered = True
        result = None
        if response == Gtk.ResponseType.OK:
            name, path = self._values()
            if name and path and invalid_entry_reason(name, path) is None:
                result = (name, path)
        dialog.destroy()
        self.on_done(result)


# ---------------------------------------------------------------------------
# Script runner
# ---------------------------------------------------------------------------

def _exit_code(wait_status: int) -> int:
    try:
        code = os.waitstatus_to_exitcode(wait_status)
    except ValueError:
        return wait_status
    return 128 - code if code < 0 else code  # signals reported like bash (128+N)


# Without VTE, output is read by a thread and shown by one pending main-loop
# callback at a time.  The reader pauses once this much text is waiting, so a
# script printing without pause neither floods the main loop nor eats memory.
_OUTPUT_BACKLOG = 262144
_OUTPUT_MAX_LINES = 10000  # like the VTE scrollback

# Message kinds of uicommon's messages -> result bar types.
_MESSAGE_TYPES = {"info": Gtk.MessageType.INFO, "warning": Gtk.MessageType.WARNING,
                  "error": Gtk.MessageType.ERROR}


class ScriptRunDialog:
    """Runs ``bash <path>`` in an embedded terminal and reports the exit code.

    With ``as_admin`` the script runs through ``sudo``; the password prompt
    appears in the embedded terminal.
    """

    def __init__(self, parent: Gtk.Window, script: Script, store: ScriptStore,
                 on_finished: Callable[[Script, int | None, str, bool], None],
                 is_running: Callable[[str], bool] | None = None,
                 as_admin: bool = False) -> None:
        self.script = script
        self.store = store
        self.as_admin = as_admin
        self.on_finished = on_finished
        self.is_running = is_running  # is this path already running in another window?
        self.pid: int | None = None
        self.running = False
        self._stop_requested = False
        self._proc: subprocess.Popen | None = None
        self._closed = False
        self._out_lock = threading.Lock()
        self._out_pending: list[str] = []
        self._out_len = 0
        self._out_scheduled = False
        self._out_room = threading.Event()  # set while the backlog has room
        self._out_room.set()
        self._confirming_close = False

        self.dialog, header, self.titles = _header_window(
            parent, self._title("Running"), script.path, 900, 560)
        self.dialog.connect("close-request", self._on_close_request)
        connect_window_closed(self.dialog, self._on_closed)

        self.stop_btn = Gtk.Button(label="_Stop", use_underline=True)
        self.stop_btn.add_css_class("destructive-action")
        self.stop_btn.connect("clicked", lambda *_: self.stop())
        header.pack_end(self.stop_btn)

        self.again_btn = Gtk.Button(label="Run _Again", use_underline=True)
        self.again_btn.connect("clicked", lambda *_: self.start())
        header.pack_start(self.again_btn)

        # A static indicator: an animated Gtk.Spinner starves VTE's pty processing.
        self.running_lbl = Gtk.Label(label="● running", visible=False)
        self.running_lbl.add_css_class("running-indicator")
        header.pack_start(self.running_lbl)

        self.result_bar = Gtk.InfoBar(show_close_button=False, visible=False)
        self.result_label = Gtk.Label(xalign=0, wrap=True, margin_top=6, margin_bottom=6,
                                      margin_start=12, margin_end=12)
        self.result_bar.add_child(self.result_label)

        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        content.append(self.result_bar)

        if HAVE_VTE:
            self.terminal = Vte.Terminal(hexpand=True, vexpand=True)
            self.terminal.set_scrollback_lines(10000)
            self.terminal.connect("child-exited", self._on_child_exited)
            box = Gtk.Box(vexpand=True)
            box.append(self.terminal)
            box.append(Gtk.Scrollbar(orientation=Gtk.Orientation.VERTICAL,
                                     adjustment=self.terminal.get_vadjustment()))
            content.append(box)
        else:
            self.terminal = None
            self.buffer = Gtk.TextBuffer()
            view = Gtk.TextView(buffer=self.buffer, editable=False, monospace=True,
                                cursor_visible=False)
            view.set_left_margin(8)
            self.text_view = view
            content.append(Gtk.ScrolledWindow(hexpand=True, vexpand=True, child=view))

        self.dialog.set_child(content)
        self.dialog.present()
        self.start()

    # -- lifecycle --------------------------------------------------------
    def _title(self, state: str) -> str:
        return f"{state} as root: {self.script.name}" if self.as_admin else f"{state}: {self.script.name}"

    def _set_running(self, running: bool) -> None:
        self.running = running
        self.stop_btn.set_visible(running)
        self.again_btn.set_visible(not running)
        self.running_lbl.set_text("● running as root" if self.as_admin else "● running")
        self.running_lbl.set_visible(running)
        if running:
            self.result_bar.set_visible(False)

    def _set_title(self, state: str) -> None:
        title = self._title(state)
        self.titles.title.set_text(title)
        self.dialog.set_title(title)

    def set_script(self, script: Script, as_admin: bool) -> None:
        """Point a finished window at a (possibly moved) script before running it again."""
        self.script = script
        self.as_admin = as_admin
        self.titles.set_subtitle(script.path)

    def present(self) -> None:
        """Show the window and bring it to the front."""
        self.dialog.present()

    def connect_closed(self, callback: Callable[[], None]) -> None:
        """Call ``callback`` once the window is gone."""
        connect_window_closed(self.dialog, callback)

    def _show_result(self, text: str, kind: str) -> None:
        """Show the result bar; ``kind`` is "info", "warning" or "error"."""
        self.result_label.set_text(text)
        self.result_bar.set_message_type(_MESSAGE_TYPES[kind])
        self.result_bar.set_visible(True)

    def start(self) -> None:
        if self.running:
            return
        if self.is_running is not None and self.is_running(self.script.path):
            self._show_result("This script is already running in another window.", "warning")
            return
        self._stop_requested = False
        if not os.path.isfile(self.script.path):
            self._fail_before_start("file not found", f"Script file not found: {self.script.path}")
            return

        try:
            argv = build_run_argv(self.script.path, self.as_admin)
        except ElevationError as exc:
            self._fail_before_start(str(exc))
            return
        if self.terminal is None and os.path.basename(argv[0]) == "sudo":
            # sudo needs a terminal to ask for the password.
            self._fail_before_start("running as administrator needs VTE (gir1.2-vte-3.91)")
            return
        self._set_running(True)
        self._set_title("Running")
        if self.terminal is not None:
            self.terminal.reset(True, True)
            self.terminal.spawn_async(
                Vte.PtyFlags.DEFAULT, os.getcwd(), argv, None,
                GLib.SpawnFlags.DEFAULT, None, None, -1, None, self._on_spawned, None)
            self.terminal.grab_focus()
        else:
            self.buffer.set_text("(VTE is not installed: output only, the script cannot read input)\n\n")
            try:
                self._proc = subprocess.Popen(
                    argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT, start_new_session=True)
            except OSError as exc:
                self._finish(None, str(exc))
                return
            self.pid = self._proc.pid
            threading.Thread(target=self._pump_output, args=(self._proc,), daemon=True).start()

    def _fail_before_start(self, note: str, message: str | None = None) -> None:
        """The script could not be started; ``note`` is logged, ``message`` shown."""
        self._set_running(False)
        self._set_title("Not started")
        self._show_result(f"Error: {message or note}", "error")
        self.on_finished(self.script, None, note, self.as_admin)

    def _on_spawned(self, _terminal, pid: int, error, *_user) -> None:
        if error is not None or pid < 0:
            self._finish(None, f"failed to start: {error.message if error else 'unknown error'}")
            return
        self.pid = pid
        if self._stop_requested:  # Stop / close happened before the spawn completed
            self._signal_stop(pid)

    def _on_child_exited(self, _terminal, status: int) -> None:
        self._finish(_exit_code(status))

    def _pump_output(self, proc: subprocess.Popen) -> None:
        """Reader thread (no VTE): pass output to the main loop, then the exit code."""
        assert proc.stdout is not None
        decoder = codecs.getincrementaldecoder("utf-8")("replace")
        for chunk in iter(lambda: proc.stdout.read1(65536), b""):
            self._post_output(decoder.decode(chunk))
        self._post_output(decoder.decode(b"", final=True))
        code = exit_code_from_returncode(proc.wait())
        GLib.idle_add(lambda: self._flush_output() or self._finish(code))

    def _post_output(self, text: str) -> None:
        """Reader thread: queue ``text``; wait while too much is still unshown."""
        if not text:
            return
        with self._out_lock:
            self._out_pending.append(text)
            self._out_len += len(text)
            schedule, self._out_scheduled = not self._out_scheduled, True
            if self._out_len >= _OUTPUT_BACKLOG:
                self._out_room.clear()
        if schedule:
            GLib.idle_add(self._flush_output)
        while not self._out_room.wait(0.25):
            if self._closed:  # nobody will drain it any more
                return

    def _flush_output(self) -> bool:
        with self._out_lock:
            text = "".join(self._out_pending)
            self._out_pending.clear()
            self._out_len = 0
            self._out_scheduled = False
            self._out_room.set()
        if text and not self._closed:
            end = self.buffer.get_end_iter()
            self.buffer.insert(end, text)
            extra = self.buffer.get_line_count() - _OUTPUT_MAX_LINES
            if extra > 0:
                self.buffer.delete(self.buffer.get_start_iter(), _iter_at_line(self.buffer, extra))
            self.text_view.scroll_to_iter(self.buffer.get_end_iter(), 0.0, False, 0.0, 1.0)
        return GLib.SOURCE_REMOVE

    def _finish(self, code: int | None, note: str = "") -> bool:
        if not self.running:
            return False
        if self._stop_requested and not note:
            note = TERMINATED_NOTE  # killed by Stop: not a script failure
        self.pid = None
        self._proc = None
        self._set_running(False)
        self._set_title("Finished")
        self._show_result(*script_result_banner(code, note))
        self.on_finished(self.script, code, note, self.as_admin)
        return False

    def _signal_stop(self, pid: int) -> None:
        if terminate_process_group(pid) or self.terminal is None:
            return
        # sudo runs as root, so a normal user may not signal it (EPERM).  Type
        # Ctrl+C into the terminal instead: sudo relays SIGINT to the script,
        # and it also cancels a pending password prompt.
        self.terminal.feed_child(b"\x03")

    def stop(self) -> None:
        if not self.running:
            return
        self._stop_requested = True
        if self.pid is not None:
            self._signal_stop(self.pid)

    def terminate(self) -> None:
        """Stop the script and report it now (used when the window or app closes)."""
        if not self.running:
            return
        self.stop()
        # Report now; the child-exited signal may not arrive after destroy.
        self._finish(None, TERMINATED_NOTE)

    def _on_close_request(self, *_a) -> bool:
        """Closing a running script's window asks first (``True`` keeps it open)."""
        if not self.running:
            return False
        if not self._confirming_close:
            self._confirming_close = True

            def stop_and_close() -> None:
                self._confirming_close = False
                self.terminate()
                self.dialog.destroy()

            def keep_open() -> None:
                self._confirming_close = False

            confirm(self.dialog, "Script is still running",
                    "Closing this window terminates the script.", "_Stop and Close",
                    stop_and_close, keep_open)
        return True

    def _on_closed(self) -> None:
        self._closed = True
