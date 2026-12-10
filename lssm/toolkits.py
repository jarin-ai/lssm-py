"""GUI toolkit selection (GTK 3 or Qt 6), without importing either toolkit.

The toolkit is chosen once at startup from the ``toolkit`` setting (or the
``--toolkit`` option); only that toolkit's package is imported, so a Qt run
never loads GTK and vice versa.
"""

from __future__ import annotations

import importlib.util
import os
from typing import Callable, Mapping

TOOLKIT_GTK = "gtk"
TOOLKIT_QT = "qt"
TOOLKITS = (TOOLKIT_GTK, TOOLKIT_QT)
LABELS = {TOOLKIT_GTK: "GTK", TOOLKIT_QT: "Qt"}

# Qt 6 bindings, in order of preference (QT_API can move one to the front).
QT_BINDINGS = ("PyQt6", "PySide6")

INSTALL_HINTS = {
    TOOLKIT_GTK: "sudo apt install python3-gi gir1.2-gtk-3.0 gir1.2-vte-2.91",
    TOOLKIT_QT: "sudo apt install python3-pyqt6",
}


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
    """Cheap check whether the toolkit's Python bindings are installed (nothing is imported)."""
    if toolkit == TOOLKIT_QT:
        return any(_spec_exists(b, find_spec) for b in QT_BINDINGS)
    return _spec_exists("gi", find_spec)
