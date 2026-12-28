"""systemd service data: unit discovery, pinned services, metrics and actions.

Mirrors ``source.d/04_data.sh`` and the service parts of ``06_modals.sh``.
All functions that call external programs are safe to run in a worker
thread; they never touch GTK.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping

from . import fsutil
from .audit import AuditLog

# ActiveState values and UnitFileState values are used by the UI for colouring.
TRANSITIONAL_STATES = {"activating", "reloading", "deactivating"}
NOT_FOUND = "not-found"  # systemd's LoadState, shown in place of the UnitFileState

# How long the first query watches the CPU counters (later ones compare with the query before).
CPU_SAMPLE_SECONDS = 0.5


@dataclass
class ServiceInfo:
    name: str
    active: str = "unknown"
    unit: str = "unknown"
    description: str = "Service metadata unavailable"
    pid: int = 0
    # Of the whole service, child processes included; None: not running or not known.
    cpu: float | None = None  # percent of one core since the previous query
    mem_mb: float | None = None
    cpu_ns: int | None = None  # CPU time used so far, read at time.monotonic() == sampled_at
    sampled_at: float = 0.0

    @property
    def is_active(self) -> bool:
        """Running or on the way there: it can be stopped rather than started."""
        return self.active in ("active", "activating", "reloading")

    @property
    def is_running(self) -> bool:
        """Has processes (an "active" service may have finished: "active (exited)")."""
        return self.pid > 0 or self.mem_mb is not None

    @property
    def is_enabled(self) -> bool:
        return self.unit == "enabled"

    @property
    def is_missing(self) -> bool:
        """Has no unit file, e.g. a pinned service that was uninstalled."""
        return self.unit == NOT_FOUND


@dataclass
class ActionResult:
    ok: bool
    message: str
    cancelled: bool = False


def _run(cmd: list[str], timeout: float | None = 60) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout,
                          stdin=subprocess.DEVNULL, errors="replace")


def _query(cmd: list[str]) -> str:
    """Output of a query command; raises OSError if it failed without giving any."""
    proc = _run(cmd)
    if proc.returncode != 0 and not proc.stdout.strip():
        raise OSError(_reason(proc))
    return proc.stdout


# What systemctl may print before the error itself.
_NOTICES = ("Warning: ", "Synchronizing state of ", "Executing: ")


def _reason(proc: subprocess.CompletedProcess) -> str:
    """What a failed command reported, in one line."""
    lines = (proc.stderr or proc.stdout or "").strip().splitlines()
    errors = [line for line in lines if not line.startswith(_NOTICES)]
    return next(iter(errors or lines), f"exit code {proc.returncode}")


_UNIT_TYPE = re.compile(r"\.(service|socket|target|device|mount|automount|swap|timer|path|slice|scope)$")


def strip_service_suffix(name: str) -> str:
    """``cron.service`` -> ``cron``; ``foo.socket.service`` stays: ``foo.socket`` is another unit."""
    short = name.removesuffix(".service")
    return name if _UNIT_TYPE.search(short) else short


def unit_suffix(name: str) -> str:
    """What :func:`strip_service_suffix` removed; empty if ``name`` includes the unit type."""
    return "" if _UNIT_TYPE.search(name) else ".service"


# ---------------------------------------------------------------------------
# systemctl queries
# ---------------------------------------------------------------------------

def list_unit_files() -> list[str]:
    """Enabled/disabled non-template service units (without ``.service``)."""
    out = _query(["systemctl", "list-unit-files", "--type=service",
                  "--state=enabled,disabled", "--no-legend", "--no-pager"])
    units: list[str] = []
    for line in out.splitlines():
        line = line.strip()
        if not line:
            continue
        unit = line.split()[0]
        if "@" in unit:
            continue
        unit = strip_service_suffix(unit)
        if unit:
            units.append(unit)
    return units


def parse_show_output(text: str) -> list[dict[str, str]]:
    """Split ``systemctl show`` output into property blocks."""
    blocks: list[dict[str, str]] = []
    block: dict[str, str] = {}
    for line in text.splitlines():
        line = line.rstrip("\r")
        if not line:
            if block:
                blocks.append(block)
                block = {}
            continue
        if "=" in line:
            key, value = line.split("=", 1)
            block[key] = value
    if block:
        blocks.append(block)
    return blocks


def _number(block: dict[str, str], key: str) -> int | None:
    """A numeric property; None for "[not set]", which older systemd shows as 2^64-1."""
    value = block.get(key, "")
    return int(value) if value.isdecimal() and int(value) < 2**64 - 1 else None


def _apply_show_block(info: ServiceInfo, block: dict[str, str]) -> None:
    info.active = block.get("ActiveState") or "inactive"
    info.unit = (NOT_FOUND if block.get("LoadState") == NOT_FOUND
                 else block.get("UnitFileState") or "disabled")
    info.description = block.get("Description") or "No description available"
    info.pid = _number(block, "MainPID") or 0
    memory = _number(block, "MemoryCurrent")
    info.mem_mb = None if memory is None else memory / 1024**2
    if info.is_running:  # systemd keeps the CPU time of a finished service
        info.cpu_ns = _number(block, "CPUUsageNSec")


# Templates ("foo@") and names without a prefix ("@x") are no units that can be queried.
_NOT_A_UNIT = re.compile(r"^@|@(\.\w+)?$")
_MAX_NAME = 255 - len(".service")


def _is_queryable(name: str) -> bool:
    """False for names that make ``systemctl show`` give up, along with all names after them."""
    return 0 < len(name) <= _MAX_NAME and not _NOT_A_UNIT.search(name)


def _read_services(names: list[str]) -> dict[str, ServiceInfo]:
    """Batched ``systemctl show`` for the given services (all but the CPU percentage)."""
    infos = {name: ServiceInfo(name) for name in names}

    lookup: dict[str, str] = {}
    for name in names:
        lookup[name] = name
        lookup[strip_service_suffix(name)] = name

    out = _query(["systemctl", "show",
                  "--property=Id,Names,LoadState,ActiveState,UnitFileState,Description,MainPID,"
                  "MemoryCurrent,CPUUsageNSec",
                  "--", *filter(_is_queryable, names)])
    sampled_at = time.monotonic()

    for block in parse_show_output(out):
        unit_id = block.get("Id", "")
        if not unit_id:
            continue
        # An alias (e.g. ``syslog`` -> ``rsyslog.service``) reports the real unit
        # as Id; it is listed in Names, so match the queried name through those.
        candidates = [unit_id, *block.get("Names", "").split()]
        matched = {svc for n in candidates
                   for svc in (lookup.get(n), lookup.get(strip_service_suffix(n))) if svc}
        for svc in matched:
            _apply_show_block(infos[svc], block)
            infos[svc].sampled_at = sampled_at

    return infos


def _cpu_percent(before: ServiceInfo | None, now: ServiceInfo) -> float | None:
    """CPU use between two samples of a service (100 = one core); None if one is missing."""
    if before is None or before.cpu_ns is None or now.cpu_ns is None:
        return None
    # The counter starts again from zero when the service is restarted.
    used = now.cpu_ns - before.cpu_ns if now.cpu_ns >= before.cpu_ns else now.cpu_ns
    return used / 1e7 / max(now.sampled_at - before.sampled_at, 0.001)


def query_services(names: list[str],
                   previous: Mapping[str, ServiceInfo] | None = None) -> dict[str, ServiceInfo]:
    """State, memory and CPU use of the given services.

    CPU use is measured since ``previous``, the result of the last query.
    Without one, it is measured over ``CPU_SAMPLE_SECONDS`` now.
    """
    if not names:
        return {}
    if not previous:
        previous = _read_services(names)
        time.sleep(CPU_SAMPLE_SECONDS)
    infos = _read_services(names)
    for name, info in infos.items():
        info.cpu = _cpu_percent(previous.get(name), info)
    return infos


def journal(service: str, lines: int = 30) -> str:
    try:
        proc = _run(["journalctl", "-u", service, "-n", str(lines), "--no-pager"])
    except (OSError, subprocess.SubprocessError) as exc:
        return f"Failed to retrieve journal logs for {service}: {exc}"
    text = (proc.stdout or "") + (proc.stderr or "")
    if proc.returncode != 0 and not text.strip():
        return f"Failed to retrieve journal logs for {service}"
    return text


def status(service: str) -> str:
    try:
        proc = _run(["systemctl", "status", "--no-pager", "--", service])
    except (OSError, subprocess.SubprocessError) as exc:
        return f"Failed to run systemctl status for {service}: {exc}"
    return (proc.stdout or "") + (proc.stderr or "")


_AUTH_NEEDED_MARKERS = ("interactive authentication required",)


def run_systemctl_action(action: str, service: str) -> ActionResult:
    """Run ``systemctl <action> <service>`` with privilege escalation.

    As root: plain systemctl.  Otherwise systemctl is tried first (polkit asks
    the desktop's authentication agent for the password); when no agent is
    available the command is retried through ``pkexec``.
    """
    cmd = ["systemctl", action, "--", service]
    try:
        proc = _run(cmd, timeout=None)
    except OSError as exc:
        return ActionResult(False, str(exc))
    if proc.returncode == 0:
        return ActionResult(True, "")

    err = (proc.stderr or proc.stdout or "").strip()
    if os.geteuid() != 0 and "access denied" in err.lower():
        # A dismissed password dialog and a missing permission give the same message.
        return ActionResult(False, "password prompt dismissed or access denied", cancelled=True)
    needs_auth = any(m in err.lower() for m in _AUTH_NEEDED_MARKERS)
    if os.geteuid() != 0 and needs_auth and shutil.which("pkexec"):
        try:
            proc = _run(["pkexec", *cmd], timeout=None)
        except OSError as exc:
            return ActionResult(False, str(exc))
        if proc.returncode == 0:
            return ActionResult(True, "")
        if proc.returncode == 126:
            return ActionResult(False, "authentication dismissed", cancelled=True)

    return ActionResult(False, _reason(proc))


def past_tense(action: str) -> str:
    if action == "stop":
        return "stopped"
    return f"{action}d" if action.endswith("e") else f"{action}ed"


# ---------------------------------------------------------------------------
# Store
# ---------------------------------------------------------------------------

def _sort_key(name: str) -> tuple[str, str]:
    return (name.lower(), name)


def _pinned_name(line: str) -> str:
    """The service a line of the pinned config names; "" for a comment or an empty line."""
    line = fsutil.displayed(line).strip()
    return "" if line.startswith("#") else strip_service_suffix(line)


def merge_names(pinned: list[str], system: list[str]) -> list[str]:
    """Pinned names first, then system units, without duplicates."""
    seen: set[str] = set()
    out: list[str] = []
    for name in pinned + system:
        if name not in seen:
            seen.add(name)
            out.append(name)
    return out


class ServiceStore:
    """Holds pinned + system services, cached metadata and the search filter."""

    def __init__(self, config_file: Path, audit: AuditLog) -> None:
        self.config_file = config_file
        self.audit = audit
        self.system: list[str] = []
        self.pinned: list[str] = []
        self.info: dict[str, ServiceInfo] = {}

    # -- loading ----------------------------------------------------------
    def read_pinned(self) -> list[str]:
        """Parse the pinned config file without changing the store (thread-safe)."""
        names = {_pinned_name(line) for line in fsutil.read_config(self.config_file).splitlines()}
        return sorted(names - {""}, key=_sort_key)

    def load_pinned(self) -> None:
        self.pinned = self.read_pinned()

    def all_names(self) -> list[str]:
        return merge_names(self.pinned, self.system)

    def get(self, name: str) -> ServiceInfo:
        return self.info.get(name) or ServiceInfo(name)

    # -- pinned config ----------------------------------------------------
    def is_pinned(self, name: str) -> bool:
        return name in self.pinned

    # Changes edit the lines of the file as it is now: lssm-tui may have
    # changed it, and it may hold comments.  A failed write changes nothing.
    def pin(self, name: str) -> bool:
        """Pin ``name``; False if it already was."""
        lines = fsutil.read_config_lines(self.config_file)
        if name in map(_pinned_name, lines):
            self.load_pinned()
            return False
        fsutil.write_lines(self.config_file, [*lines, name])
        self.load_pinned()
        self.audit.log("ADD_CONFIG", name, "SUCCESS", f"Pinned '{name}'")
        return True

    def unpin(self, name: str) -> bool:
        """Unpin ``name``; False if it was not pinned."""
        lines = fsutil.read_config_lines(self.config_file)
        if name not in map(_pinned_name, lines):
            self.load_pinned()
            return False
        fsutil.write_lines(self.config_file, [line for line in lines if _pinned_name(line) != name])
        self.load_pinned()
        self.audit.log("REMOVE_CONFIG", name, "SUCCESS", f"Unpinned '{name}'")
        return True

    # -- filtering --------------------------------------------------------
    def _matches(self, name: str, query: str) -> bool:
        if not query:
            return True
        desc = self.info[name].description if name in self.info else ""
        return query in name.lower() or query in desc.lower()

    def filtered(self, query: str) -> tuple[list[str], list[str]]:
        """Return (visible pinned, visible unpinned system services)."""
        q = query.lower()
        pinned = [s for s in self.pinned if self._matches(s, q)]
        pinned_set = set(self.pinned)
        system = [s for s in self.system if s not in pinned_set and self._matches(s, q)]
        return pinned, system

    # -- actions ----------------------------------------------------------
    def execute(self, name: str, action: str) -> ActionResult:
        result = run_systemctl_action(action, name)
        if result.ok:
            self.audit.log(action, name, "SUCCESS", f"Executed {action} on {name}")
        elif result.cancelled:
            self.audit.log(action, name, "CANCELLED", result.message)
        else:
            self.audit.log(action, name, "FAILURE", result.message)
        return result

    def delete_config(self) -> None:
        self.config_file.unlink(missing_ok=True)
