"""File helpers that keep files in the invoking user's home owned by that user.

When the app runs under ``sudo``, config and log paths resolve to
``$SUDO_USER``'s home (see :mod:`lssm.config`).  Files and directories created
there as root would make later non-root runs fail with ``PermissionError``, so
everything we create or write inside that home is handed back to the user.
"""

from __future__ import annotations

import os
import pwd
import stat
import tempfile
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


def _umask() -> int:
    """The process umask, read without changing it (``os.umask`` is not thread-safe)."""
    try:
        with open("/proc/self/status", encoding="ascii") as fh:
            for line in fh:
                if line.startswith("Umask:"):
                    return int(line.split()[1], 8)
    except (OSError, ValueError, IndexError):
        pass
    return 0o022


def read_config(path: Path) -> str:
    """Text of a config file for display; one that cannot be read counts as empty."""
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def read_config_lines(path: Path) -> list[str]:
    """Lines of a config file to edit and save again with :func:`write_lines`.

    Only a missing file counts as empty: other errors are raised, so that an
    unreadable file is never overwritten.  Invalid UTF-8 survives the round trip.
    """
    try:
        return path.read_text(encoding="utf-8", errors="surrogateescape").splitlines()
    except FileNotFoundError:
        return []


def displayed(line: str) -> str:
    """A line of :func:`read_config_lines` as :func:`read_config` returns it."""
    return line.encode("utf-8", "surrogateescape").decode("utf-8", "replace")


def write_lines(path: Path, lines: list[str]) -> None:
    write_text(path, "".join(f"{line}\n" for line in lines))


def write_text(path: Path, text: str) -> None:
    """Create parent directories and replace ``path`` atomically.

    The text goes to a temporary file next to the target, which then replaces
    it, so a crash or a full disk never leaves a truncated config behind.  A
    symlinked config is written through (the link stays), and an existing
    file keeps its mode and owner.  Files in the sudo user's home stay theirs.
    """
    target = Path(os.path.realpath(path))
    ensure_dir(target.parent)
    try:
        old = os.stat(target)
    except FileNotFoundError:
        old = None
    try:
        fd, tmp_name = tempfile.mkstemp(dir=target.parent, prefix=f".{target.name}.", suffix=".tmp")
    except PermissionError:
        # The directory is not writable but the file may be: write it in place.
        target.write_text(text, encoding="utf-8", errors="surrogateescape")
        chown_to_user(target)
        return
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", errors="surrogateescape") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        if old is not None:
            os.chmod(tmp, stat.S_IMODE(old.st_mode))
            try:
                os.chown(tmp, old.st_uid, old.st_gid)
            except OSError:
                pass
        else:
            os.chmod(tmp, 0o666 & ~_umask())  # what a plain open() would have created
        os.replace(tmp, target)
    except BaseException:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise
    chown_to_user(target)


def append_text(path: Path, text: str) -> None:
    ensure_dir(path.parent)
    with path.open("a", encoding="utf-8", errors="surrogateescape") as fh:
        fh.write(text)
    chown_to_user(path)
