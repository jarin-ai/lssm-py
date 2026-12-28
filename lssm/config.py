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
from .scripts import expand_home
from .toolkits import TOOLKITS
from .uicommon import shortcuts_text

_EPILOG = f"""\
Keyboard shortcuts (single letters work when the text cursor is not in a text field)

{shortcuts_text()}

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
    log_file: Path
    prefs_file: Path


@dataclass(frozen=True)
class Options:
    no_log: bool
    paths: Paths
    toolkit: str | None = None  # --toolkit: overrides the saved setting for this run


def _real_home() -> Path:
    """Home directory of the invoking user (honours ``sudo``)."""
    # Not $USER: "su" to root keeps it, and root's files would end up in that user's home.
    uid = os.getuid()
    user = os.environ.get("SUDO_USER") if uid == 0 else None  # "sudo -u bob" sets it, too
    try:
        home = (pwd.getpwnam(user) if user else pwd.getpwuid(uid)).pw_dir
    except KeyError:
        home = ""
    return Path(home or os.path.expanduser("~"))


def resolve_paths(config: str | None = None,
                  log: str | None = None,
                  scripts: str | None = None) -> Paths:
    home = _real_home()

    def given(path: str) -> Path:
        # The shell leaves the "~" of "--config=~/x" as it is.
        return Path(expand_home(path, home)).absolute()

    config_dir = home / ".config" / "service_manager"
    config_file = given(config) if config else config_dir / "services.conf"

    if scripts:
        scripts_file = given(scripts)
        if scripts_file.is_dir():
            scripts_file = scripts_file / "scripts.conf"
    else:
        # Default scripts.conf lives next to the (possibly overridden) services.conf.
        scripts_file = config_file.parent / "scripts.conf"

    log_file = given(log) if log else home / ".local" / "share" / "service_manager" / "service_manager.log"

    return Paths(
        real_home=home,
        config_dir=config_dir,
        config_file=config_file,
        scripts_config_file=scripts_file,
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
