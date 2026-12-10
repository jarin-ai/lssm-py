"""Entry point: ``python3 -m lssm [OPTIONS]``.

The GUI toolkit (GTK 3 or Qt 6) comes from the ``toolkit`` setting in
``lssm-gui.conf`` or the ``--toolkit`` option.  Only the chosen toolkit is
imported.  If the saved choice is not installed, the other toolkit is used so
the app (and its settings menu) stays reachable; an explicit ``--toolkit`` is
never substituted.
"""

from __future__ import annotations

import sys


def _load_gtk() -> str | None:
    """Import GTK 3; returns an error message if it is not available."""
    try:
        import gi
        gi.require_version("Gtk", "3.0")
        from gi.repository import Gtk  # noqa: F401
    except (ImportError, ValueError) as exc:
        return f"GTK 3 for Python is not available ({exc})"
    return None


def _run_gtk(options, notice: str | None) -> int:
    from gi.repository import Gtk

    if not Gtk.init_check(sys.argv[:1])[0]:
        print("Error: cannot open display (no graphical session).", file=sys.stderr)
        return 1

    from .gtk.app import Application

    return Application(options, notice).run(sys.argv[:1])


def _load_qt() -> str | None:
    """Import a Qt 6 binding (PyQt6 or PySide6); returns an error message if none works."""
    try:
        from .qt import compat  # noqa: F401
    except ImportError as exc:
        return f"Qt 6 for Python is not available ({exc})"
    return None


def _run_qt(options, notice: str | None) -> int:
    from .qt.app import run

    return run(options, notice)


def main(argv: list[str] | None = None) -> int:
    from .config import parse_args
    from .prefs import load_prefs
    from .toolkits import INSTALL_HINTS, TOOLKIT_QT, label, other

    options = parse_args(argv)  # --help / errors exit here, before any toolkit is loaded

    wanted = options.toolkit or load_prefs(options.paths.prefs_file).toolkit
    candidates = [wanted] if options.toolkit else [wanted, other(wanted)]
    loaders = {TOOLKIT_QT: (_load_qt, _run_qt)}
    errors: list[str] = []
    for toolkit in candidates:
        load, run = loaders.get(toolkit, (_load_gtk, _run_gtk))
        error = load()
        if error is not None:
            errors.append(f"{error}.\nInstall it, e.g.: {INSTALL_HINTS[toolkit]}")
            continue
        notice = None
        if toolkit != wanted:
            notice = (f"{label(wanted)} is not available, so {label(toolkit)} is used. "
                      f"Install {label(wanted)} or switch the toolkit in the main menu.")
            print(f"Warning: {errors[0]}\n{notice}", file=sys.stderr)
        return run(options, notice)

    for error in errors:
        print(f"Error: {error}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
