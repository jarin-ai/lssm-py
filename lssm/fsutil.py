"""File helpers that keep files in the invoking user's home owned by that user.

When the app runs under ``sudo``, config and log paths resolve to
``$SUDO_USER``'s home (see :mod:`lssm.config`).  Files and directories created
there as root would make later non-root runs fail with ``PermissionError``, so
everything we create or write inside that home is handed back to the user.
"""

from __future__ import annotations

import os
import pwd
from pathlib import Path


def _sudo_owner() -> tuple[int, int, Path] | None:
    """(uid, gid, home) of the sudo-invoking user, or None when not under sudo as root."""
    if os.geteuid() != 0:
        return None
    try:
        uid = int(os.environ["SUDO_UID"])
        gid = int(os.environ["SUDO_GID"])
    except (KeyError, ValueError):
        return None
    if uid == 0:
        return None
    try:
        home = Path(pwd.getpwuid(uid).pw_dir).resolve()
    except KeyError:
        return None
    return uid, gid, home


def _in_home(path: Path, home: Path) -> bool:
    try:
        path.resolve().relative_to(home)
    except ValueError:
        return False
    return path.resolve() != home


def chown_to_user(path: Path) -> None:
    """Give ``path`` to the sudo-invoking user if it lies inside their home."""
    owner = _sudo_owner()
    if owner is None:
        return
    uid, gid, home = owner
    if not _in_home(path, home):
        return
    try:
        os.chown(path, uid, gid)
    except OSError:
        pass


def ensure_dir(directory: Path) -> None:
    """``mkdir -p`` that hands each newly created directory to the sudo user."""
    missing: list[Path] = []
    current = directory
    while not current.exists() and current != current.parent:
        missing.append(current)
        current = current.parent
    directory.mkdir(parents=True, exist_ok=True)
    for created in reversed(missing):
        chown_to_user(created)


def write_text(path: Path, text: str) -> None:
    """Create parent directories and write ``path``, keeping user ownership under sudo."""
    ensure_dir(path.parent)
    path.write_text(text, encoding="utf-8")
    chown_to_user(path)


def append_text(path: Path, text: str) -> None:
    ensure_dir(path.parent)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(text)
    chown_to_user(path)
