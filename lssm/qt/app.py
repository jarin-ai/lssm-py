"""Qt application start-up (the counterpart of :mod:`lssm.gtk.app`)."""

from __future__ import annotations

import os
import signal
import sys

from .. import APP_ID, __version__
from ..config import Options
from ..prefs import PrefsStore
from .compat import QtWidgets
from .theme import ThemeManager, icon, install_icon_theme
from .window import MainWindow


def run(options: Options, notice: str | None = None) -> int:
    if not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")
            or os.environ.get("QT_QPA_PLATFORM")):
        # QApplication aborts the process without a display; fail politely instead.
        print("Error: cannot open display (no graphical session).", file=sys.stderr)
        return 1

    # Let Ctrl+C in the launching terminal quit (Python can't run handlers inside Qt's loop).
    signal.signal(signal.SIGINT, signal.SIG_DFL)

    app = QtWidgets.QApplication(sys.argv[:1])
    app.setApplicationName("lssm-gui")
    app.setApplicationVersion(__version__)
    app.setDesktopFileName(APP_ID)  # matches the installed .desktop file (Wayland app_id)
    install_icon_theme()
    app.setWindowIcon(icon("preferences-system"))

    settings = PrefsStore(options.paths.prefs_file)
    theme = ThemeManager(app)
    theme.set_mode(settings.prefs.theme)

    window = MainWindow(options, settings, theme, notice)
    if settings.prefs.window_maximized:
        window.showMaximized()
    else:
        window.show()
    return app.exec()
