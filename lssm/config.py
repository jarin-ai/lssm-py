"""Command line parsing and resolution of config / log file paths.

Mirrors ``source.d/00_cli.sh`` and ``source.d/01_constants.sh`` of lssm-tui.
"""

from __future__ import annotations

import argparse
import os
import pwd
from dataclasses import dataclass
from pathlib import Path

from . import APP_NAME, __version__
from .prefs import PREFS_FILENAME
from .toolkits import TOOLKITS

_EPILOG = """\
Keyboard shortcuts (when the text cursor is not in a text field):
  s            Toggle between Services and Scripts view
  f, /, Ctrl+F Search (filters by name and description / path)
  Esc          Clear the search filter
  a            Pin service (services) / add script (scripts)
  x, Delete    Unpin service (services) / remove script (scripts)
  Enter        Show service status / run selected script
  Ctrl+Enter   Start or stop the selected service
  Ctrl+R       Restart the selected service
  Ctrl+E       Enable or disable the selected service
  j            Journal log viewer (services)
  i            systemctl status viewer (services)
  d            Toggle resource columns (CPU / Memory / PID)
  r, F5        Refresh systemd cache / reload scripts
  c            Clear config and audit log (asks for confirmation)
  h, F1        Keyboard shortcuts window
  q, Ctrl+Q    Quit

Examples:
  lssm-gui
  lssm-gui --no-log
  lssm-gui --toolkit qt
  lssm-gui --config /path/to/services.conf
  lssm-gui --log /path/to/audit.log --scripts /path/to/scripts.conf
"""


@dataclass(frozen=True)
class Paths:
    real_home: Path
    config_dir: Path
    config_file: Path
    scripts_config_file: Path
    log_dir: Path
    log_file: Path
    prefs_file: Path


@dataclass(frozen=True)
class Options:
    no_log: bool
    paths: Paths
    toolkit: str | None = None  # --toolkit: overrides the saved setting for this run


def _real_home() -> Path:
    """Home directory of the invoking user (honours ``sudo``)."""
    user = os.environ.get("SUDO_USER") or os.environ.get("USER") or ""
    if not user:
        try:
            user = pwd.getpwuid(os.getuid()).pw_name
        except KeyError:
            user = ""
    home = ""
    if user:
        try:
            home = pwd.getpwnam(user).pw_dir
        except KeyError:
            home = ""
    return Path(home or os.path.expanduser("~"))


def resolve_paths(config: str | None = None,
                  log: str | None = None,
                  scripts: str | None = None) -> Paths:
    home = _real_home()
    config_dir = home / ".config" / "service_manager"
    config_file = Path(config) if config else config_dir / "services.conf"

    if scripts:
        scripts_file = Path(scripts)
        if scripts_file.is_dir():
            scripts_file = scripts_file / "scripts.conf"
    else:
        # Default scripts.conf lives next to the (possibly overridden) services.conf.
        scripts_file = config_file.parent / "scripts.conf"

    log_dir = home / ".local" / "share" / "service_manager"
    log_file = Path(log) if log else log_dir / "service_manager.log"

    return Paths(
        real_home=home,
        config_dir=config_dir,
        config_file=config_file,
        scripts_config_file=scripts_file,
        log_dir=log_dir,
        log_file=log_file,
        # GUI settings live next to services.conf, like scripts.conf.
        prefs_file=config_file.parent / PREFS_FILENAME,
    )


def _non_empty_path(value: str) -> str:
    if not value:
        raise argparse.ArgumentTypeError("requires a path argument")
    return value


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="lssm-gui",
        description=(
            f"{APP_NAME} - GTK / Qt application to monitor, manage, inspect and log "
            "systemd services and to manage and run user scripts."
        ),
        epilog=_EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--no-log", "--nn-log", dest="no_log", action="store_true",
        help="Disable audit logging (no writes to the audit log file).",
    )
    parser.add_argument(
        "--config", metavar="PATH", type=_non_empty_path,
        help="Override the pinned services config file "
             "(default: ~/.config/service_manager/services.conf).",
    )
    parser.add_argument(
        "--log", metavar="PATH", type=_non_empty_path,
        help="Override the audit log file "
             "(default: ~/.local/share/service_manager/service_manager.log).",
    )
    parser.add_argument(
        "--scripts", metavar="PATH", type=_non_empty_path,
        help="Override the scripts config file; a directory means "
             "DIR/scripts.conf (default: ~/.config/service_manager/scripts.conf).",
    )
    parser.add_argument(
        "--toolkit", choices=TOOLKITS,
        help="GUI toolkit for this run only, overriding the Toolkit setting "
             "from the main menu (saved in lssm-gui.conf).",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    return parser


def parse_args(argv: list[str] | None = None) -> Options:
    ns = build_parser().parse_args(argv)
    return Options(
        no_log=ns.no_log,
        paths=resolve_paths(ns.config, ns.log, ns.scripts),
        toolkit=ns.toolkit,
    )
