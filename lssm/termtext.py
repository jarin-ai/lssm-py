"""Minimal interpreter for terminal output, used by the Qt script runner.

The Qt frontend has no VTE, so scripts run on a pseudo-terminal whose output
is shown as plain text.  This turns the raw stream into lines: escape
sequences are dropped (a few cursor/erase ones are honoured on the current
line), ``\\r`` returns to the line start so progress bars overwrite
themselves, and ``\\b`` moves left like a terminal does when the tty echoes
an erased character.  No toolkit is involved, so it can be unit tested.
"""

from __future__ import annotations

import re

_NORMAL, _ESC, _CSI, _OSC, _OSC_ESC, _CHARSET = range(6)
# Longer lines are broken here: the unfinished line is redrawn on every output,
# which would freeze the window for a script that prints without line breaks.
_MAX_COLS = 4096
_PLAIN_RUN = re.compile(r"[^\x00-\x1f\x7f]{1,%d}" % _MAX_COLS)
_TAB = 8


class TerminalText:
    """Feed decoded output with :meth:`feed`; ``line`` is the unfinished current line."""

    def __init__(self) -> None:
        self.line = ""
        self.col = 0
        self._state = _NORMAL
        self._params = ""

    # -- current line editing ----------------------------------------------
    def _put(self, text: str) -> None:
        if self.col > len(self.line):
            self.line += " " * (self.col - len(self.line))
        self.line = self.line[:self.col] + text + self.line[self.col + len(text):]
        self.col += len(text)

    def _csi(self, final: str) -> None:
        try:
            nums = [int(p) if p else 0 for p in self._params.lstrip("?").split(";")]
        except ValueError:
            nums = [0]
        n = nums[0] if nums else 0
        if final == "K":
            if n == 0:
                self.line = self.line[:self.col]
            elif n == 1:
                self.line = " " * min(self.col, len(self.line)) + self.line[self.col:]
            else:
                self.line = ""
        elif final == "C":
            self.col = min(self.col + max(n, 1), _MAX_COLS)
        elif final == "D":
            self.col = max(0, self.col - max(n, 1))
        elif final == "G":
            self.col = min(max(0, n - 1), _MAX_COLS)
        # Everything else (colours, screen clearing, cursor addressing) is ignored.

    # -- input --------------------------------------------------------------
    def feed(self, text: str) -> list[str]:
        """Process ``text``; return the lines it completed (without newlines)."""
        done: list[str] = []
        i, length = 0, len(text)
        while i < length:
            if self._state == _NORMAL:
                m = _PLAIN_RUN.match(text, i)
                if m:
                    if self.col >= _MAX_COLS:
                        done.append(self.line)
                        self.line, self.col = "", 0
                    self._put(m.group())
                    i = m.end()
                    continue
            ch = text[i]
            i += 1
            state = self._state
            if state == _NORMAL:
                if ch == "\n":
                    done.append(self.line)
                    self.line, self.col = "", 0
                elif ch == "\r":
                    self.col = 0
                elif ch == "\b":
                    self.col = max(0, self.col - 1)
                elif ch == "\t" and self.col < _MAX_COLS:
                    self._put(" " * (_TAB - self.col % _TAB))
                elif ch == "\x1b":
                    self._state = _ESC
                # other control characters (bell, ...) are ignored
            elif state == _ESC:
                if ch == "[":
                    self._state, self._params = _CSI, ""
                elif ch == "]":
                    self._state = _OSC
                elif ch in "()*+":
                    self._state = _CHARSET
                else:
                    self._state = _NORMAL
            elif state == _CSI:
                if "@" <= ch <= "~":
                    self._csi(ch)
                    self._state = _NORMAL
                else:
                    self._params += ch
            elif state == _OSC:
                if ch == "\x07":
                    self._state = _NORMAL
                elif ch == "\x1b":
                    self._state = _OSC_ESC
            else:  # _OSC_ESC (string terminator ESC \) or _CHARSET designator
                self._state = _NORMAL
        return done
