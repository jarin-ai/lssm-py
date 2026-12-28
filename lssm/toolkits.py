"""GUI toolkit selection (GTK 4 or Qt 6), without importing either toolkit.

The toolkit is chosen once at startup from the ``toolkit`` setting (or the
``--toolkit`` option); only that toolkit's package is imported, so a Qt run
never loads GTK and vice versa.
"""

from __future__ import annotations

import importlib.util
import os
import shutil
from typing import Callable, Mapping

TOOLKIT_GTK = "gtk"
TOOLKIT_QT = "qt"
TOOLKITS = (TOOLKIT_GTK, TOOLKIT_QT)
LABELS = {TOOLKIT_GTK: "GTK", TOOLKIT_QT: "Qt"}

# Qt 6 bindings, in order of preference (QT_API can move one to the front).
QT_BINDINGS = ("PyQt6", "PySide6")

VTE = "vte"
# Packages to install: (Debian / Ubuntu, Fedora).
_PACKAGES = {
    TOOLKIT_GTK: ("python3-gi gir1.2-gtk-4.0 gir1.2-vte-3.91", "python3-gobject gtk4 vte291-gtk4"),
    TOOLKIT_QT: ("python3-pyqt6", "python3-pyqt6"),
    VTE: ("gir1.2-vte-3.91", "vte291-gtk4"),
}


def install_hint(what: str) -> str:
    """Command that installs a toolkit or ``VTE`` on this distribution."""
    debian, fedora = _PACKAGES[what]
    use_dnf = shutil.which("dnf") and not shutil.which("apt")
    return f"sudo dnf install {fedora}" if use_dnf else f"sudo apt install {debian}"


def label(toolkit: str) -> str:
    return LABELS.get(toolkit, toolkit)


def other(toolkit: str) -> str:
    return TOOLKIT_QT if toolkit == TOOLKIT_GTK else TOOLKIT_GTK


def qt_binding_candidates(env: Mapping[str, str] = os.environ) -> list[str]:
    """Qt bindings to try, honouring the common ``QT_API`` variable (``pyqt6`` / ``pyside6``)."""
    order = list(QT_BINDINGS)
    preferred = env.get("QT_API", "").strip().lower()
    for binding in QT_BINDINGS:
        if binding.lower() == preferred:
            order.remove(binding)
            order.insert(0, binding)
    return order


def _spec_exists(name: str, find_spec: Callable) -> bool:
    try:
        return find_spec(name) is not None
    except (ImportError, ValueError):
        return False


def is_available(toolkit: str, find_spec: Callable = importlib.util.find_spec) -> bool:
    """Cheap check whether the toolkit is installed (the toolkit itself is not imported)."""
    if toolkit == TOOLKIT_QT:
        return any(_spec_exists(b, find_spec) for b in QT_BINDINGS)
    try:  # "gi" alone is not enough: GTK 3 desktops have it too
        import gi
        gi.require_version("Gtk", "4.0")
    except (ImportError, ValueError):
        return False
    return True


# ---------------------------------------------------------------------------
# Restarting the application (to switch toolkits without leaving the app)
# ---------------------------------------------------------------------------

_restart_requested = False


def request_restart() -> None:
    """Ask :func:`lssm.__main__.main` to start the app again once the GUI has quit."""
    global _restart_requested
    _restart_requested = True


def restart_requested() -> bool:
    return _restart_requested


def _is_toolkit_option(arg: str) -> bool:
    """``--toolkit``, ``--toolkit=qt`` or an abbreviation argparse accepts (``--tool``)."""
    name = arg.split("=", 1)[0]
    return len(name) >= 3 and "--toolkit".startswith(name)


def restart_command(argv0: str, args: list[str], executable: str, frozen: bool = False,
                    no_user_site: bool = False) -> list[str]:
    """Command line that starts the app again with the same options.

    ``--toolkit`` is left out, so the restarted app uses the saved Toolkit
    setting: that is what a restart from the menu is for.  With
    ``no_user_site`` packages in ``~/.local`` stay ignored (``python3 -s``).
    """
    kept: list[str] = []
    skip_value = False
    for arg in args:
        if skip_value:
            skip_value = False
        elif _is_toolkit_option(arg):
            skip_value = "=" not in arg
        else:
            kept.append(arg)
    if frozen:  # a bundled executable: it is the program itself
        return [executable, *kept]
    python = [executable, "-s"] if no_user_site else [executable]
    if os.path.basename(argv0) == "__main__.py":  # started as ``python3 -m lssm``
        return [*python, "-m", __package__ or "lssm", *kept]
    return [*python, argv0, *kept]
