"""Entry point: ``python3 -m lssm [OPTIONS]``."""

from __future__ import annotations

import sys


def main(argv: list[str] | None = None) -> int:
    from .config import parse_args

    options = parse_args(argv)  # --help / errors exit here, before GTK is loaded

    try:
        import gi
        gi.require_version("Gtk", "3.0")
        from gi.repository import Gtk
    except (ImportError, ValueError) as exc:
        print(f"Error: GTK 3 for Python is not available ({exc}).\n"
              "Install it, e.g.: sudo apt install python3-gi gir1.2-gtk-3.0 gir1.2-vte-2.91",
              file=sys.stderr)
        return 1

    if not Gtk.init_check(sys.argv[:1])[0]:
        print("Error: cannot open display (no graphical session).", file=sys.stderr)
        return 1

    from .ui.app import Application

    return Application(options).run(sys.argv[:1])


if __name__ == "__main__":
    sys.exit(main())
