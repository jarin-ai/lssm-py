"""Qt dialogs: confirmation, text viewers (journal / status), script editor and runner."""

from __future__ import annotations

import codecs
import fcntl
import html
import os
import struct
import subprocess
import termios
import threading
from pathlib import Path
from typing import Callable

from ..prefs import JOURNAL_LINES_RANGE
from ..runlogic import ScriptRunLogic
from ..scripts import Script, ScriptStore, invalid_entry_reason, normalize_path
from ..termtext import TerminalText
from ..uicommon import (C_SUCCESS, C_WARN, FOLLOW_SECONDS, STATUS_COLORS, classify_log_line, exit_code_from_returncode,
                        script_edit_hints)
from .compat import QtCore, QtGui, QtWidgets, Qt, Signal, enum_value
from .theme import icon

SP = QtWidgets.QStyle.StandardPixmap


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

class _Invoker(QtCore.QObject):
    """Lives on the GUI thread; worker threads emit ``call`` to run a callable there."""
    call = Signal(object)

    def __init__(self) -> None:
        super().__init__()
        self.call.connect(self._run)

    def _run(self, fn) -> None:
        fn()


_invoker: _Invoker | None = None


def run_in_thread(work: Callable[[], object], done: Callable[[object, BaseException | None], None]) -> None:
    """Run ``work`` in a daemon thread and deliver its result to ``done`` on the GUI thread."""
    global _invoker
    if _invoker is None:
        _invoker = _Invoker()  # first call happens on the GUI thread

    invoker = _invoker

    def worker() -> None:
        try:
            result, error = work(), None
        except Exception as exc:  # noqa: BLE001 - reported to the UI
            result, error = None, exc
        invoker.call.emit(lambda: done(result, error))

    threading.Thread(target=worker, daemon=True).start()


def mnemonic(label: str) -> str:
    """GTK-style ``_Label`` -> Qt ``&Label``."""
    return label.replace("&", "&&").replace("_", "&", 1)


def esc(text: str) -> str:
    return html.escape(text, quote=False)


def confirm(parent: QtWidgets.QWidget, title: str, body_html: str, accept_label: str,
            on_accept: Callable[[], None] | None = None, on_cancel: Callable[[], None] | None = None) -> bool:
    """Ask a yes/no question; calls ``on_accept`` or ``on_cancel`` once answered.

    Same arguments as the GTK ``confirm``.  The box is modal, so the callback
    has run when this returns; the result is also returned (True: accepted).
    """
    box = QtWidgets.QMessageBox(parent)
    box.setIcon(QtWidgets.QMessageBox.Icon.Question)
    box.setWindowTitle(title)
    box.setText(f"<b>{esc(title)}</b>")
    box.setInformativeText(body_html.replace("\n", "<br>"))
    box.setTextFormat(Qt.TextFormat.RichText)
    cancel = box.addButton(QtWidgets.QMessageBox.StandardButton.Cancel)
    accept = box.addButton(mnemonic(accept_label), QtWidgets.QMessageBox.ButtonRole.AcceptRole)
    accept.setIcon(icon(("edit-delete", "process-stop"), SP.SP_DialogDiscardButton))
    box.setDefaultButton(cancel)
    box.setEscapeButton(cancel)
    box.exec()
    accepted = box.clickedButton() == accept
    callback = on_accept if accepted else on_cancel
    if callback is not None:
        callback()
    return accepted


def dim_color(widget: QtWidgets.QWidget, alpha: float) -> str:
    """Text colour blended towards the background (like Pango's ``alpha``) as ``#rrggbb``."""
    pal = widget.palette()
    fg = pal.color(QtGui.QPalette.ColorRole.WindowText)
    bg = pal.color(QtGui.QPalette.ColorRole.Window)
    mix = [round(f * alpha + b * (1 - alpha)) for f, b in
           ((fg.red(), bg.red()), (fg.green(), bg.green()), (fg.blue(), bg.blue()))]
    return QtGui.QColor(*mix).name()


def fixed_font() -> QtGui.QFont:
    return QtGui.QFontDatabase.systemFont(QtGui.QFontDatabase.SystemFont.FixedFont)


def busy_indicator() -> QtWidgets.QProgressBar:
    bar = QtWidgets.QProgressBar()
    bar.setRange(0, 0)
    bar.setTextVisible(False)
    bar.setFixedSize(64, 10)
    return bar


# ---------------------------------------------------------------------------
# Text viewer (journalctl / systemctl status)
# ---------------------------------------------------------------------------

class LogHighlighter(QtGui.QSyntaxHighlighter):
    def __init__(self, document: QtGui.QTextDocument) -> None:
        super().__init__(document)
        self.formats = {}
        for tag, color, bold in (("error", STATUS_COLORS["error"], True),
                                 ("warn", STATUS_COLORS["warning"], False),
                                 ("ok", STATUS_COLORS["success"], True)):
            fmt = QtGui.QTextCharFormat()
            fmt.setForeground(QtGui.QColor(color))
            if bold:
                fmt.setFontWeight(QtGui.QFont.Weight.Bold)
            self.formats[tag] = fmt

    def highlightBlock(self, text: str) -> None:
        tag = classify_log_line(text)
        if tag:
            self.setFormat(0, len(text), self.formats[tag])


class TextViewerDialog(QtWidgets.QDialog):
    """Read-only monospace viewer with reload, optional line count and follow mode."""

    def __init__(self, parent: QtWidgets.QWidget, title: str, subtitle: str,
                 loader: Callable[[int], str], with_lines: bool = False,
                 default_lines: int = 30, scroll_to_end: bool = False,
                 on_lines_changed: Callable[[int], None] | None = None) -> None:
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setWindowTitle(title)
        self.resize(960, 620)
        self.loader = loader
        self.on_lines_changed = on_lines_changed
        self.scroll_to_end = scroll_to_end
        self._loading = False
        self._reload_pending = False
        self._closed = False
        self._text: str | None = None  # what is shown

        reload_btn = QtWidgets.QToolButton()
        reload_btn.setIcon(icon("view-refresh", SP.SP_BrowserReload))
        reload_btn.setToolTip("Reload (F5)")
        reload_btn.clicked.connect(self.reload)
        self.busy = busy_indicator()
        self.busy.hide()
        sub = QtWidgets.QLabel(esc(subtitle))
        sub.setFont(fixed_font())
        sub.setStyleSheet(f"color: {dim_color(self, 0.7)}")

        bar = QtWidgets.QHBoxLayout()
        bar.setContentsMargins(8, 6, 8, 6)
        bar.addWidget(reload_btn)
        bar.addWidget(sub)
        bar.addWidget(self.busy)
        bar.addStretch(1)

        self.lines_spin: QtWidgets.QSpinBox | None = None
        self.follow_timer = QtCore.QTimer(self)
        self.follow_timer.setInterval(FOLLOW_SECONDS * 1000)
        self.follow_timer.timeout.connect(self.reload)
        if with_lines:
            self.lines_spin = QtWidgets.QSpinBox()
            self.lines_spin.setRange(*JOURNAL_LINES_RANGE)
            self.lines_spin.setSingleStep(10)
            self.lines_spin.setValue(default_lines)
            self.lines_spin.setToolTip("Number of journal lines to show")
            self.lines_spin.setKeyboardTracking(False)
            self.lines_spin.valueChanged.connect(self._on_lines_changed)
            lines_lbl = QtWidgets.QLabel("&Lines")
            lines_lbl.setBuddy(self.lines_spin)
            follow = QtWidgets.QPushButton("&Follow")
            follow.setCheckable(True)
            follow.setToolTip(f"Reload automatically every {FOLLOW_SECONDS} seconds")
            follow.setAutoDefault(False)
            follow.toggled.connect(self._on_follow_toggled)
            bar.addWidget(lines_lbl)
            bar.addWidget(self.lines_spin)
            bar.addSpacing(8)
            bar.addWidget(follow)

        self.view = QtWidgets.QPlainTextEdit()
        self.view.setReadOnly(True)
        self.view.setLineWrapMode(QtWidgets.QPlainTextEdit.LineWrapMode.NoWrap)
        self.view.setFont(fixed_font())
        self.view.document().setDocumentMargin(10)
        self.highlighter = LogHighlighter(self.view.document())

        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addLayout(bar)
        layout.addWidget(self.view, 1)

        QtGui.QShortcut(QtGui.QKeySequence("F5"), self).activated.connect(self.reload)
        self.show()
        self.reload()

    def _lines(self) -> int:
        return self.lines_spin.value() if self.lines_spin is not None else 0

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
        self.busy.show()
        lines = self._lines()
        run_in_thread(lambda: self.loader(lines), self._on_loaded)

    def _on_loaded(self, text: object, error: BaseException | None) -> None:
        self._loading = False
        if self._closed:
            return
        self.busy.hide()
        text = str(error) if error else (text or "(no output)")
        if text != self._text:
            bar = self.view.verticalScrollBar()
            position = bar.value()
            at_end = position >= bar.maximum() - 2
            first, self._text = self._text is None, text
            self.view.setPlainText(text)
            if self.scroll_to_end and (first or at_end):
                bar.setValue(bar.maximum())
            else:  # a reload keeps the place the user scrolled to
                bar.setValue(min(position, bar.maximum()))
        if self._reload_pending:
            self.reload()

    def _on_follow_toggled(self, on: bool) -> None:
        if on:
            self.follow_timer.start()
            self.reload()
        else:
            self.follow_timer.stop()

    def done(self, result: int) -> None:
        self._closed = True
        self.follow_timer.stop()
        super().done(result)


# ---------------------------------------------------------------------------
# Add / edit script
# ---------------------------------------------------------------------------

class ScriptEditDialog(QtWidgets.QDialog):
    """Ask for a script name and a path. ``run()`` returns ``(name, path)`` or ``None``."""

    def __init__(self, parent: QtWidgets.QWidget, store: ScriptStore, home: Path,
                 script: Script | None = None) -> None:
        super().__init__(parent)
        self.store = store
        self.home = home
        self.original = script
        editing = script is not None
        self.setWindowTitle("Edit Script" if editing else "Add Script")
        self.setMinimumWidth(560)

        intro = QtWidgets.QLabel(
            "Register a shell script to run with <tt>bash</tt>.<br>"
            f"<small>Config file: <tt>{esc(str(store.config_file))}</tt></small>")
        intro.setWordWrap(True)
        intro.setStyleSheet(f"color: {dim_color(self, 0.7)}")

        self.name_entry = QtWidgets.QLineEdit()
        self.name_entry.setPlaceholderText("e.g. backup")
        self.path_entry = QtWidgets.QLineEdit()
        self.path_entry.setPlaceholderText("~/scripts/backup.sh")
        browse = QtWidgets.QPushButton("&Browse…")
        browse.setAutoDefault(False)
        browse.clicked.connect(self._on_browse)
        path_row = QtWidgets.QHBoxLayout()
        path_row.addWidget(self.path_entry, 1)
        path_row.addWidget(browse)

        self.hint = QtWidgets.QLabel()
        self.hint.setWordWrap(True)
        self.hint.setTextFormat(Qt.TextFormat.RichText)

        form = QtWidgets.QFormLayout()
        form.addRow(intro)
        form.addRow("&Name", self.name_entry)
        form.addRow("&Path", path_row)
        form.addRow("", self.hint)

        buttons = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.StandardButton.Cancel)
        self.ok_btn = buttons.addButton("&Save" if editing else "&Add",
                                        QtWidgets.QDialogButtonBox.ButtonRole.AcceptRole)
        self.ok_btn.setDefault(True)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)

        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(18, 18, 18, 12)
        layout.addLayout(form)
        layout.addWidget(buttons)

        if script:
            self.name_entry.setText(script.name)
            self.path_entry.setText(script.path)
        self.name_entry.textChanged.connect(self._validate)
        self.path_entry.textChanged.connect(self._validate)
        self._validate()

    def _values(self) -> tuple[str, str]:
        name = self.name_entry.text().strip()
        raw = self.path_entry.text().strip()
        return name, normalize_path(raw, self.home) if raw else ""

    def _validate(self, *_a) -> None:
        name, path = self._values()
        ok, notes = script_edit_hints(self.store, self.original, name, path,
                                      self.path_entry.text().strip(), esc)
        self.ok_btn.setEnabled(ok)
        self.hint.setText("<br>".join(notes))
        self.hint.setVisible(bool(notes))

    def _on_browse(self) -> None:
        current = self._values()[1]
        start = os.path.dirname(current) if current and os.path.isdir(os.path.dirname(current)) \
            else str(self.home)
        filename, _filter = QtWidgets.QFileDialog.getOpenFileName(
            self, "Select Script", start, "Shell scripts (*.sh *.bash);;All files (*)")
        if filename:
            self.path_entry.setText(filename)
            if not self.name_entry.text().strip():
                self.name_entry.setText(Path(filename).stem)

    def run(self) -> tuple[str, str] | None:
        if self.exec() != enum_value(QtWidgets.QDialog.DialogCode.Accepted):
            return None
        name, path = self._values()
        if name and path and invalid_entry_reason(name, path) is None:
            return name, path
        return None


# ---------------------------------------------------------------------------
# Pseudo-terminal widget
# ---------------------------------------------------------------------------

def _key_sequences() -> dict[int, bytes]:
    k = Qt.Key
    table = {
        k.Key_Return: b"\r", k.Key_Enter: b"\r", k.Key_Backspace: b"\x7f", k.Key_Tab: b"\t",
        k.Key_Escape: b"\x1b", k.Key_Up: b"\x1b[A", k.Key_Down: b"\x1b[B", k.Key_Right: b"\x1b[C",
        k.Key_Left: b"\x1b[D", k.Key_Home: b"\x1b[H", k.Key_End: b"\x1b[F",
        k.Key_Delete: b"\x1b[3~", k.Key_PageUp: b"\x1b[5~", k.Key_PageDown: b"\x1b[6~",
    }
    return {enum_value(key): seq for key, seq in table.items()}


# Output is read and shown in bounded steps so that a script printing without
# pause cannot starve the event loop: at most _READ_BUDGET bytes per wake-up,
# shown in batches (when _READ_BUDGET characters are waiting, or _FLUSH_MS
# after the first one).  A writer faster than that blocks, as in a terminal.
_READ_CHUNK = 16384
_READ_BUDGET = 65536
_FLUSH_MS = 40
# Characters at which Qt starts a new line although TerminalText does not.
_QT_LINE_BREAKS = dict.fromkeys((0x2029, 0xfdd0, 0xfdd1), "\ufffd")


class PtyTerminal(QtWidgets.QPlainTextEdit):
    """Runs a command on a pseudo-terminal and shows its output as text.

    Typed keys go to the program, so scripts can read input and ``sudo`` can
    ask for a password.  Escape sequences are stripped (see
    :class:`lssm.termtext.TerminalText`); Ctrl+Shift+C / Ctrl+Shift+V copy and
    paste.
    """

    exited = Signal(int)  # shell-style exit code

    def __init__(self, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self.setReadOnly(True)
        self.setAttribute(Qt.WidgetAttribute.WA_InputMethodEnabled)  # off in a read-only widget
        self.setUndoRedoEnabled(False)
        self.setFont(fixed_font())
        self.setMaximumBlockCount(10000)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.document().setDocumentMargin(8)
        self._keys = _key_sequences()
        self._fd: int | None = None
        self._proc: subprocess.Popen | None = None
        self._notifier: QtCore.QSocketNotifier | None = None
        self._write_notifier: QtCore.QSocketNotifier | None = None  # enabled while _unsent waits
        self._unsent = b""
        self._decoder = codecs.getincrementaldecoder("utf-8")("replace")
        self._text = TerminalText()
        self._poll = QtCore.QTimer(self)
        self._poll.setInterval(100)
        self._poll.timeout.connect(self._check_exit)
        self._pending: list[str] = []
        self._pending_len = 0
        self._flush_timer = QtCore.QTimer(self)
        self._flush_timer.setSingleShot(True)
        self._flush_timer.setInterval(_FLUSH_MS)
        self._flush_timer.timeout.connect(self._flush)

    # -- process ------------------------------------------------------------
    @property
    def pid(self) -> int | None:
        return self._proc.pid if self._proc is not None else None

    def start(self, argv: list[str]) -> str | None:
        """Spawn ``argv`` on a new pty; returns an error message on failure."""
        self.clear()
        self._text = TerminalText()
        self._decoder.reset()
        self._drop_pending()
        master, slave = os.openpty()
        self._fd = master
        self._update_winsize()
        env = dict(os.environ, TERM="dumb")

        def make_controlling_tty() -> None:  # runs in the child, after setsid()
            fcntl.ioctl(0, termios.TIOCSCTTY, 0)

        try:
            self._proc = subprocess.Popen(argv, stdin=slave, stdout=slave, stderr=slave,
                                          start_new_session=True, env=env,
                                          preexec_fn=make_controlling_tty)
        except (OSError, subprocess.SubprocessError) as exc:  # the latter: preexec_fn failed
            self._close_master()
            return str(exc)
        finally:
            os.close(slave)
        os.set_blocking(master, False)
        self._notifier = QtCore.QSocketNotifier(master, QtCore.QSocketNotifier.Type.Read, self)
        self._notifier.activated.connect(self._on_readable)
        self._unsent = b""
        self._write_notifier = QtCore.QSocketNotifier(master, QtCore.QSocketNotifier.Type.Write, self)
        self._write_notifier.setEnabled(False)
        self._write_notifier.activated.connect(self._send)
        self._poll.start()
        self.setFocus()
        return None

    def write(self, data: bytes) -> None:
        if self._fd is not None:
            self._unsent += data
            self._send()

    def _send(self, *_a) -> None:
        """Send what the terminal takes now; the rest of a large paste follows when it has room."""
        try:
            self._unsent = self._unsent[os.write(self._fd, self._unsent):]
        except BlockingIOError:
            pass
        except OSError:
            self._unsent = b""
        self._write_notifier.setEnabled(bool(self._unsent))

    def interrupt(self) -> None:
        """Type Ctrl+C, as a user would (works for root-owned ``sudo`` children too)."""
        self.write(b"\x03")

    def _read_available(self, budget: int = _READ_BUDGET) -> bool:
        """Read buffered output, at most ``budget`` bytes; False once at end of file."""
        total = 0
        while self._fd is not None and total < budget:
            try:
                data = os.read(self._fd, _READ_CHUNK)
            except BlockingIOError:
                return True
            except OSError:  # EIO: every slave fd is closed
                return False
            if not data:
                return False
            total += len(data)
            self._queue(self._decoder.decode(data))
        return self._fd is not None

    def _on_readable(self, *_a) -> None:
        if not self._read_available():
            # Only stop listening: a script that redirected all its output is still
            # running, and closing the terminal would kill it with SIGHUP.  It may also
            # open the terminal again (sudo asks for the password there): see _check_exit.
            self._finish_output()
            self._notifier.setEnabled(False)

    def _check_exit(self) -> None:
        if self._proc is None:
            return
        if self._proc.poll() is None:
            if not self._notifier.isEnabled() and self._read_available():
                self._notifier.setEnabled(True)
            return
        code = self._proc.returncode
        # Output written just before exiting.  Bounded: a background child
        # that inherited the pty may still be writing.
        self._read_available(16 * _READ_BUDGET)
        self._finish_output()
        self._close_master()
        self._proc = None
        self._poll.stop()
        self.exited.emit(exit_code_from_returncode(code))

    def _close_master(self) -> None:
        for notifier in (self._notifier, self._write_notifier):
            if notifier is not None:
                notifier.setEnabled(False)
                notifier.deleteLater()
        self._notifier = self._write_notifier = None
        if self._fd is not None:
            try:
                os.close(self._fd)
            except OSError:
                pass
            self._fd = None

    def shutdown(self) -> None:
        """Stop watching the process (the window is going away)."""
        self._poll.stop()
        self._drop_pending()
        self._close_master()  # a child still running gets SIGHUP
        proc, self._proc = self._proc, None
        if proc is not None and proc.poll() is None:
            threading.Thread(target=proc.wait, daemon=True).start()  # reap it, no zombie

    # -- display ------------------------------------------------------------
    def _queue(self, text: str) -> None:
        """Collect output; it is shown by :meth:`_flush`."""
        if text:
            self._pending.append(text)
            self._pending_len += len(text)
        if self._pending_len >= _READ_BUDGET:
            self._flush()
        elif self._pending and not self._flush_timer.isActive():
            self._flush_timer.start()

    def _flush(self) -> None:
        self._flush_timer.stop()
        if self._pending:
            text = "".join(self._pending)
            self._pending.clear()
            self._pending_len = 0
            self._show(text)

    def _finish_output(self) -> None:
        """End of output: show what is left, including an incomplete UTF-8 sequence."""
        self._queue(self._decoder.decode(b"", final=True))
        self._flush()

    def _drop_pending(self) -> None:
        self._flush_timer.stop()
        self._pending.clear()
        self._pending_len = 0

    def _show(self, text: str) -> None:
        before = self._text.line
        done = self._text.feed(text.translate(_QT_LINE_BREAKS))
        if not done and before == self._text.line:
            return
        bar = self.verticalScrollBar()
        at_end = bar.value() >= bar.maximum() - 2
        cursor = QtGui.QTextCursor(self.document())
        cursor.movePosition(QtGui.QTextCursor.MoveOperation.End)
        cursor.movePosition(QtGui.QTextCursor.MoveOperation.StartOfBlock,
                            QtGui.QTextCursor.MoveMode.KeepAnchor)
        cursor.insertText("\n".join(done + [self._text.line]))
        if at_end:
            bar.setValue(bar.maximum())

    def _update_winsize(self) -> None:
        if self._fd is None:
            return
        metrics = QtGui.QFontMetrics(self.font())
        cols = max(20, (self.viewport().width() - 16) // max(1, metrics.horizontalAdvance("M")))
        rows = max(5, (self.viewport().height() - 16) // max(1, metrics.lineSpacing()))
        try:
            fcntl.ioctl(self._fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))
        except OSError:
            pass

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._update_winsize()

    # -- input --------------------------------------------------------------
    def focusNextPrevChild(self, next_: bool) -> bool:
        if self._fd is not None:
            return False  # Tab goes to the program
        return super().focusNextPrevChild(next_)

    def keyPressEvent(self, event: QtGui.QKeyEvent) -> None:
        if self._fd is None:
            super().keyPressEvent(event)
            return
        mods = event.modifiers()
        ctrl = bool(mods & Qt.KeyboardModifier.ControlModifier)
        shift = bool(mods & Qt.KeyboardModifier.ShiftModifier)
        key = event.key()
        if ctrl and shift and key == enum_value(Qt.Key.Key_C):
            self.copy()
            return
        if ctrl and shift and key == enum_value(Qt.Key.Key_V):
            self.write(QtWidgets.QApplication.clipboard().text().encode())
            return
        seq = self._keys.get(key)
        if seq is None and ctrl and enum_value(Qt.Key.Key_A) <= key <= enum_value(Qt.Key.Key_Z):
            seq = bytes([key - enum_value(Qt.Key.Key_A) + 1])
        if seq is None and event.text() and not ctrl:
            seq = event.text().encode()
        if seq is None:
            super().keyPressEvent(event)
            return
        self._type(seq)

    def inputMethodEvent(self, event: QtGui.QInputMethodEvent) -> None:
        """Text composed from several keys, e.g. with a dead key."""
        if event.commitString():
            self._type(event.commitString().encode())
        event.accept()

    def _type(self, data: bytes) -> None:
        self.write(data)
        bar = self.verticalScrollBar()
        bar.setValue(bar.maximum())


# ---------------------------------------------------------------------------
# Script runner
# ---------------------------------------------------------------------------

_BANNER_STYLES = {
    "info": ("#1c71d8", "#ffffff"),
    "warning": (C_WARN, "#000000"),
    "error": ("#c01c28", "#ffffff"),
}


class ScriptRunDialog(ScriptRunLogic, QtWidgets.QDialog):
    """Runs ``bash <path>`` in an embedded pseudo-terminal and reports the exit code.

    With ``as_admin`` the script runs through ``sudo``; the password prompt
    appears in the terminal.
    """

    def __init__(self, parent: QtWidgets.QWidget, script: Script,
                 on_finished: Callable[[Script, int | None, str, bool], None],
                 is_running: Callable[[str], bool] | None = None,
                 as_admin: bool = False) -> None:
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.resize(900, 560)
        self._init_run(script, on_finished, is_running, as_admin)

        self.again_btn = QtWidgets.QPushButton("Run &Again")
        self.again_btn.setIcon(icon("media-playback-start", SP.SP_MediaPlay))
        self.again_btn.setAutoDefault(False)
        self.again_btn.clicked.connect(self.start)
        self.running_lbl = QtWidgets.QLabel()
        self.running_lbl.setStyleSheet(f"color: {C_SUCCESS}; font-weight: bold")
        self.path_lbl = QtWidgets.QLabel()
        self.path_lbl.setTextFormat(Qt.TextFormat.PlainText)
        self.path_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.stop_btn = QtWidgets.QPushButton("&Stop")
        self.stop_btn.setIcon(icon("process-stop", SP.SP_MediaStop))
        self.stop_btn.setAutoDefault(False)
        self.stop_btn.clicked.connect(self.stop)

        bar = QtWidgets.QHBoxLayout()
        bar.setContentsMargins(8, 6, 8, 6)
        bar.addWidget(self.again_btn)
        bar.addWidget(self.running_lbl)
        bar.addStretch(1)
        bar.addWidget(self.path_lbl)
        bar.addStretch(1)
        bar.addWidget(self.stop_btn)

        self.result_bar = QtWidgets.QLabel()
        self.result_bar.setTextFormat(Qt.TextFormat.PlainText)
        self.result_bar.setContentsMargins(12, 6, 12, 6)
        self.result_bar.hide()

        self.terminal = PtyTerminal()
        self.terminal.exited.connect(self._finish)

        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addLayout(bar)
        layout.addWidget(self.result_bar)
        layout.addWidget(self.terminal, 1)

        self._show_path(script.path)
        self.show()
        self.start()

    # -- hooks of ScriptRunLogic ------------------------------------------
    @property
    def pid(self) -> int | None:
        return self.terminal.pid

    def _spawn(self, argv: list[str]) -> str | None:
        return self.terminal.start(argv)

    def _interrupt(self) -> None:
        self.terminal.interrupt()

    def _show_running(self) -> None:
        self.stop_btn.setVisible(self.running)
        self.again_btn.setVisible(not self.running)
        self.running_lbl.setText("● running as root" if self.as_admin else "● running")
        self.running_lbl.setVisible(self.running)
        if self.running:
            self.result_bar.hide()

    def _show_title(self, title: str) -> None:
        self.setWindowTitle(title)
        self.path_lbl.setStyleSheet(f"color: {dim_color(self, 0.7)}")  # the theme may have changed

    def _show_path(self, path: str) -> None:
        self.path_lbl.setText(path)

    def present(self) -> None:
        """Show the window and bring it to the front."""
        self.show()
        self.raise_()
        self.activateWindow()

    def connect_closed(self, callback: Callable[[], None]) -> None:
        """Call ``callback`` once the window is gone (it is deleted on close)."""
        self.destroyed.connect(lambda *_: callback())

    def _show_result(self, text: str, kind: str) -> None:
        bg, fg = _BANNER_STYLES[kind]
        self.result_bar.setText(text)
        self.result_bar.setStyleSheet(f"background: {bg}; color: {fg}")
        self.result_bar.show()

    def terminate(self) -> None:
        super().terminate()
        self.terminal.shutdown()

    # -- closing ------------------------------------------------------------
    def reject(self) -> None:  # Escape: go through closeEvent (confirmation)
        self.close()

    def closeEvent(self, event: QtGui.QCloseEvent) -> None:
        if self.running:
            if not confirm(self, "Script is still running",
                           "Closing this window terminates the script.", "_Stop and Close"):
                event.ignore()
                return
        self.terminate()
        event.accept()
