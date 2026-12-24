"""Qt binding selection: PyQt6 or PySide6 (``QT_API`` picks one when both exist).

Other Qt modules import ``QtCore``, ``QtGui``, ``QtWidgets`` and ``Signal`` from
here.  Only fully scoped enums (``Qt.ItemDataRole.DisplayRole``) are used,
which both bindings accept.
"""

from __future__ import annotations

import importlib

from ..toolkits import qt_binding_candidates

_errors: list[str] = []
for _name in qt_binding_candidates():
    try:
        QtCore = importlib.import_module(f"{_name}.QtCore")
        QtGui = importlib.import_module(f"{_name}.QtGui")
        QtWidgets = importlib.import_module(f"{_name}.QtWidgets")
    except ImportError as _exc:
        _errors.append(f"{_name}: {_exc}")
        continue
    API = _name
    break
else:
    raise ImportError("; ".join(_errors) or "no Qt binding found")

if API == "PyQt6":
    Signal = QtCore.pyqtSignal
    QT_VERSION = QtCore.QT_VERSION_STR
else:
    Signal = QtCore.Signal
    QT_VERSION = QtCore.qVersion()

Qt = QtCore.Qt


def enum_value(member) -> int:
    """Integer value of a Qt enum member (plain ``Enum`` in one binding, ``IntEnum`` in the other)."""
    return getattr(member, "value", member)
