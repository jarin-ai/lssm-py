"""Unit tests for the GTK-independent core (run: python3 -m unittest discover -s tests)."""

from __future__ import annotations

import html
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from lssm import __main__ as entry
from lssm import fsutil, prefs, scripts, services, toolkits
from lssm.audit import AuditLog
from lssm.config import build_parser, parse_args, resolve_paths
from lssm.dialoglogic import ScriptEditLogic, TextViewerLogic
from lssm.refresh import ServiceRefresher
from lssm.runlogic import ScriptRunLogic
from lssm.scripts import (ElevationError, Script, ScriptStore, build_run_argv, invalid_entry_reason,
                          invalid_name_reason, invalid_path_reason, normalize_path, parse_scripts,
                          terminate_process_group)
from lssm.services import ActionResult, ServiceInfo, ServiceStore, parse_show_output, past_tense
from lssm.termtext import TerminalText
from lssm.uicommon import (MAY_RUN_NOTE, SHORTCUTS, TERMINATED_NOTE, accel_label, accelerators, audit_note,
                           classify_log_line, metric_texts, plain_key_action, script_edit_hints,
                           script_result_banner, script_result_status, scripts_count_text, scripts_empty_text,
                           service_action_cancelled, service_action_question, service_action_result,
                           service_action_running, services_count_text, services_empty_text,
                           toolkit_change_message)
from lssm.windowlogic import MainWindowLogic, service_buttons


def completed(stdout: str = "", stderr: str = "", rc: int = 0) -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess([], rc, stdout, stderr)


class TmpDirTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.log_file = self.tmp / "log" / "audit.log"
        self.audit = AuditLog(self.log_file)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def log_lines(self) -> list[str]:
        return self.log_file.read_text().splitlines() if self.log_file.exists() else []


class ConfigTests(TmpDirTest):
    def test_scripts_default_next_to_config_override(self) -> None:
        p = resolve_paths(config=str(self.tmp / "svc.conf"))
        self.assertEqual(p.scripts_config_file, self.tmp / "scripts.conf")

    def test_home_of_the_user_who_runs_the_app(self) -> None:
        homes = {"me": "/home/me", "other": "/home/other", 1000: "/home/me", 0: "/root"}
        find = lambda user: mock.Mock(pw_dir=homes[user])  # noqa: E731

        def home(uid: int, **env: str) -> str:
            with mock.patch("os.getuid", return_value=uid), mock.patch.dict(os.environ, env, clear=True), \
                    mock.patch("pwd.getpwnam", find), mock.patch("pwd.getpwuid", find):
                return str(resolve_paths().real_home)

        self.assertEqual(home(1000, USER="me"), "/home/me")
        self.assertEqual(home(0, SUDO_USER="me", USER="root"), "/home/me")
        self.assertEqual(home(0, USER="me"), "/root")  # "su" keeps USER
        self.assertEqual(home(1000, SUDO_USER="other"), "/home/me")  # sudo -u me
        self.assertEqual(home(0, SUDO_USER="gone", HOME="/fallback"), "/fallback")

    def test_relative_paths_become_absolute(self) -> None:
        here = Path.cwd()
        p = resolve_paths(config="a.conf", log="a.log", scripts="s.conf")
        self.assertEqual((p.config_file, p.log_file, p.scripts_config_file),
                         (here / "a.conf", here / "a.log", here / "s.conf"))
        self.assertEqual(p.prefs_file.parent, here)

    def test_home_in_a_path_argument(self) -> None:
        with mock.patch("lssm.config._real_home", return_value=Path("/home/me")):
            p = resolve_paths(config="~/a.conf", log="~/a.log", scripts="~/s.conf")
            self.assertEqual((p.config_file, p.log_file, p.scripts_config_file),
                             (Path("/home/me/a.conf"), Path("/home/me/a.log"), Path("/home/me/s.conf")))
            self.assertEqual(resolve_paths(config="~a").config_file, Path.cwd() / "~a")  # a file name

    def test_help_lists_every_shortcut(self) -> None:
        text = build_parser().format_help()
        self.assertRegex(text, r"Shift\+Enter +Run the selected script as administrator")
        for _title, items in SHORTCUTS:
            for _keys, description, _action in items:
                self.assertIn(description, text)

    def test_scripts_dir_argument(self) -> None:
        p = resolve_paths(scripts=str(self.tmp))
        self.assertEqual(p.scripts_config_file, self.tmp / "scripts.conf")

    def test_cli_flags(self) -> None:
        opts = parse_args(["--nn-log", "--log", str(self.tmp / "a.log")])
        self.assertTrue(opts.no_log)
        self.assertEqual(opts.paths.log_file, self.tmp / "a.log")

    def test_empty_path_is_error(self) -> None:
        with self.assertRaises(SystemExit), mock.patch("sys.stderr"):
            parse_args(["--config", ""])


class AuditTests(TmpDirTest):
    def test_line_format(self) -> None:
        self.audit.log("start", "cron", "SUCCESS", "Executed start on cron")
        line = self.log_lines()[0]
        self.assertRegex(line, r'^\[\d{4}-\d\d-\d\d \d\d:\d\d:\d\d\] ACTION="start" TARGET="cron" '
                               r'RESULT="SUCCESS" DETAILS="Executed start on cron"$')

    def test_disabled(self) -> None:
        AuditLog(self.log_file, enabled=False).log("x", "y", "z")
        self.assertFalse(self.log_file.exists())

    def test_a_failed_write_is_remembered(self) -> None:
        self.assertEqual(audit_note(self.audit), ("", ""))
        self.log_file.mkdir(parents=True)  # cannot be opened for writing, not even by root
        self.audit.log("start", "cron", "SUCCESS")
        self.log_file.rmdir()
        self.audit.log("stop", "cron", "SUCCESS")  # works again, but the first entry is missing
        text, tooltip = audit_note(self.audit)
        self.assertEqual(text, "audit log incomplete")
        self.assertIn(str(self.log_file), tooltip)
        self.assertEqual(audit_note(AuditLog(self.log_file, enabled=False))[0], "audit log off")

    def test_text_that_is_not_utf8_is_logged(self) -> None:
        self.audit.log("CLEAR", "CONFIG_AND_LOGS", "FAILURE", "/z\udce1loha")
        self.assertIn(b"/z\xe1loha", self.log_file.read_bytes())

    def test_fields_are_escaped(self) -> None:
        self.audit.log("start", "cron", "FAILURE", 'Unit "cron" failed\nsee C:\\log')
        lines = self.log_lines()
        self.assertEqual(len(lines), 1)
        self.assertTrue(lines[0].endswith(r'DETAILS="Unit \"cron\" failed\nsee C:\\log"'), lines[0])


class ServiceParsingTests(unittest.TestCase):
    def test_parse_show_blocks(self) -> None:
        text = "Id=a.service\nActiveState=active\n\nId=b.service\nDescription=x=y\n"
        blocks = parse_show_output(text)
        self.assertEqual(len(blocks), 2)
        self.assertEqual(blocks[1]["Description"], "x=y")

    def test_list_unit_files_skips_templates(self) -> None:
        out = ("cron.service enabled enabled\n"
               "getty@.service enabled enabled\n"
               "ssh.service disabled enabled\n")
        with mock.patch.object(services, "_run", return_value=completed(out)):
            self.assertEqual(services.list_unit_files(), ["cron", "ssh"])

    def test_a_name_that_would_become_another_unit_keeps_its_suffix(self) -> None:
        # "systemctl stop foo.socket" would stop the socket, not foo.socket.service.
        out = "cron.service enabled\nfoo.socket.service enabled\na.service.service enabled\n"
        with mock.patch.object(services, "_run", return_value=completed(out)):
            self.assertEqual(services.list_unit_files(), ["cron", "foo.socket.service", "a.service.service"])
        info = self.query("Id=foo.socket.service\nActiveState=active\n", ["foo.socket.service"])
        self.assertEqual(info["foo.socket.service"].active, "active")
        self.assertEqual([services.unit_suffix(n) for n in ("cron", "org.x.Y", "foo.socket.service", "a.timer")],
                         [".service", ".service", "", ""])

    def query(self, show: str, names: list[str], previous=None) -> dict[str, ServiceInfo]:
        with mock.patch.object(services, "_run", return_value=completed(show)), \
                mock.patch.object(services.time, "sleep") as self.sleep:
            return services.query_services(names, previous)

    def test_query_services_with_metrics(self) -> None:
        show = ("Id=cron.service\nActiveState=active\nUnitFileState=enabled\n"
                "Description=Cron\nMainPID=42\nMemoryCurrent=2097152\nCPUUsageNSec=3000000000\n\n"
                "Id=done.service\nActiveState=active\nMainPID=0\n"
                "MemoryCurrent=18446744073709551615\nCPUUsageNSec=5000\n\n"
                "Id=ssh.service\nActiveState=inactive\nUnitFileState=disabled\n"
                "Description=SSH\nMainPID=0\nMemoryCurrent=[not set]\nCPUUsageNSec=[not set]\n")
        info = self.query(show, ["cron", "done", "ssh", "ghost"])
        self.sleep.assert_called_once()  # nothing to compare with yet: two samples
        self.assertEqual(info["cron"].active, "active")
        self.assertEqual(info["cron"].pid, 42)
        self.assertEqual(info["cron"].cpu, 0.0)
        self.assertEqual(info["cron"].mem_mb, 2.0)
        self.assertFalse(info["ssh"].is_enabled)
        self.assertEqual(info["ghost"].active, "unknown")
        for name in ("done", "ssh", "ghost"):
            self.assertFalse(info[name].is_running, name)
            self.assertEqual((info[name].cpu, info[name].mem_mb), (None, None), name)

    def test_cpu_is_measured_since_the_previous_query(self) -> None:
        show = ("Id=cron.service\nMainPID=42\nCPUUsageNSec=3000000000\n\n"
                "Id=ssh.service\nMainPID=43\nCPUUsageNSec=1000000000\n\n"
                "Id=new.service\nMainPID=44\nCPUUsageNSec=1000000000\n")
        previous = {"cron": ServiceInfo("cron", cpu_ns=2_000_000_000, sampled_at=100.0),
                    "ssh": ServiceInfo("ssh", cpu_ns=9_000_000_000, sampled_at=100.0)}
        with mock.patch.object(services.time, "monotonic", return_value=104.0):
            info = self.query(show, ["cron", "ssh", "new"], previous)
        self.sleep.assert_not_called()
        self.assertAlmostEqual(info["cron"].cpu, 25.0)  # 1 s of CPU time in 4 s
        self.assertAlmostEqual(info["ssh"].cpu, 25.0)   # restarted: the counter began again
        self.assertIsNone(info["new"].cpu)

    def test_query_services_alias(self) -> None:
        # ``systemctl show syslog`` reports the unit it is an alias of.
        show = ("Id=rsyslog.service\nNames=rsyslog.service syslog.service\nActiveState=active\n"
                "UnitFileState=enabled\nDescription=System Logging Service\nMainPID=7\n"
                "MemoryCurrent=1048576\n")
        info = self.query(show, ["syslog"])
        self.assertEqual(info["syslog"].active, "active")
        self.assertEqual(info["syslog"].description, "System Logging Service")
        self.assertEqual(info["syslog"].mem_mb, 1.0)

    def test_an_uninstalled_service_is_not_found(self) -> None:
        show = ("Id=gone.service\nLoadState=not-found\nActiveState=inactive\nUnitFileState=\n\n"
                "Id=run-1.service\nLoadState=loaded\nActiveState=active\nUnitFileState=\n")
        info = self.query(show, ["gone", "run-1"])
        self.assertEqual((info["gone"].active, info["gone"].unit), ("inactive", "not-found"))
        self.assertEqual(info["run-1"].unit, "disabled")

    def test_the_load_state_is_queried(self) -> None:
        with mock.patch.object(services, "_run", return_value=completed()) as run:
            services.query_services(["cron"], {"cron": ServiceInfo("cron")})
        self.assertRegex(" ".join(run.call_args.args[0]), r"--property=\S*\bLoadState\b")

    def test_a_failing_systemctl_is_an_error(self) -> None:
        for query in (services.list_unit_files, lambda: services.query_services(["cron"])):
            failed = completed(stderr="Failed to connect to bus: No such file\nmore", rc=1)
            with mock.patch.object(services, "_run", return_value=failed), \
                    self.assertRaisesRegex(OSError, "^Failed to connect to bus: No such file$"):
                query()
            with mock.patch.object(services, "_run", side_effect=FileNotFoundError("systemctl")), \
                    self.assertRaises(FileNotFoundError):
                query()

    def test_an_incomplete_answer_is_used(self) -> None:
        with mock.patch.object(services, "_run",
                               return_value=completed("Id=cron.service\nActiveState=active\n", rc=1)):
            info = services.query_services(["cron"], {"cron": ServiceInfo("cron")})
        self.assertEqual(info["cron"].active, "active")

    def test_invalid_names_do_not_hide_the_other_services(self) -> None:
        calls = []

        def fake_run(cmd, timeout=60):
            calls.append(cmd)
            return completed("Id=cron.service\nActiveState=active\n")

        # systemctl gives up at the first name that cannot be a unit.
        bad = ["foo@", "foo@.timer", "@x", "x" * 300]
        with mock.patch.object(services, "_run", side_effect=fake_run):
            info = services.query_services([*bad, "-Hhost", "cron", "getty@tty1"], {"x": ServiceInfo("x")})
        command = calls[0]
        self.assertEqual(command[command.index("--") + 1:], ["-Hhost", "cron", "getty@tty1"])
        self.assertEqual(info["cron"].active, "active")
        self.assertEqual({info[name].active for name in bad}, {"unknown"})

    def test_names_are_never_read_as_options(self) -> None:
        with mock.patch.object(services, "_run", return_value=completed()) as run:
            services.run_systemctl_action("stop", "-Hhost")
            services.status("-Hhost")
        for call in run.call_args_list:
            self.assertEqual(call.args[0][-2:], ["--", "-Hhost"])

    def test_starting_services_can_be_stopped(self) -> None:
        # A service that keeps crashing is "activating" most of the time.
        for state in ("active", "activating", "reloading"):
            self.assertTrue(ServiceInfo("x", active=state).is_active, state)
        for state in ("inactive", "failed", "deactivating", "unknown"):
            self.assertFalse(ServiceInfo("x", active=state).is_active, state)

    def test_past_tense(self) -> None:
        self.assertEqual(past_tense("stop"), "stopped")
        self.assertEqual(past_tense("restart"), "restarted")
        self.assertEqual(past_tense("start"), "started")
        self.assertEqual(past_tense("enable"), "enabled")
        self.assertEqual(past_tense("disable"), "disabled")


class RefresherTests(TmpDirTest):
    """ServiceRefresher with jobs that the test runs one at a time."""

    def setUp(self) -> None:
        super().setUp()
        self.conf = self.tmp / "services.conf"
        self.store = ServiceStore(self.conf, self.audit)
        self.store.system = ["cron"]
        self.jobs: list = []
        self.events: list = []
        self.closed = False
        self.refresher = ServiceRefresher(
            self.store, lambda work, done: self.jobs.append((work, done)),
            on_busy=lambda running: self.events.append(("busy", running)),
            on_done=lambda error: self.events.append(("done", error)),
            is_closed=lambda: self.closed)
        self.queried: list[list[str]] = []
        self.units = ["cron", "ssh"]

        def query(names, previous):
            self.queried.append(list(names))
            self.assertIs(previous, self.store.info)  # CPU use is measured from the last result
            return {n: ServiceInfo(n, active="active") for n in names}

        for patch in (mock.patch.object(services, "query_services", side_effect=query),
                      mock.patch.object(services, "list_unit_files", side_effect=lambda: list(self.units))):
            patch.start()
            self.addCleanup(patch.stop)

    def run_job(self) -> None:
        work, done = self.jobs.pop(0)
        try:
            result, error = work(), None
        except Exception as exc:  # noqa: BLE001
            result, error = None, exc
        done(result, error)

    def test_refresh_updates_store_and_calls_back(self) -> None:
        then = mock.Mock()
        self.refresher.request(then=then)
        self.assertTrue(self.refresher.running)
        self.assertFalse(self.refresher.loaded)
        self.run_job()
        self.assertEqual(self.queried, [["cron"]])  # snapshot, no unit reload
        self.assertEqual(self.store.info["cron"].active, "active")
        self.assertEqual(self.events, [("busy", True), ("busy", False), ("done", None)])
        then.assert_called_once_with()
        self.assertTrue(self.refresher.loaded)
        self.assertFalse(self.refresher.running)
        self.assertEqual(self.jobs, [])

    def test_requests_while_running_are_merged(self) -> None:
        first, second, third = mock.Mock(), mock.Mock(), mock.Mock()
        self.refresher.request(then=first)
        self.refresher.request(reload_units=True, then=second)
        self.refresher.request(then=third)
        self.assertEqual(len(self.jobs), 1)  # one at a time
        self.run_job()
        first.assert_called_once_with()
        second.assert_not_called()
        self.assertEqual(len(self.jobs), 1)  # the merged follow-up started
        self.run_job()
        second.assert_called_once_with()
        third.assert_called_once_with()
        self.assertEqual(self.store.system, ["cron", "ssh"])  # the merged reload happened
        self.assertEqual(self.jobs, [])

    def test_pin_saved_during_reload_is_queried_next(self) -> None:
        self.refresher.request(reload_units=True)
        work, done = self.jobs.pop(0)
        result = work()
        self.conf.write_text("extra\n")  # pinned while the query ran (e.g. another instance)
        done(result, None)
        self.assertEqual(self.store.pinned, ["extra"])
        self.assertNotIn("extra", self.store.info)
        self.assertEqual(len(self.jobs), 1)  # follow-up for the unqueried service
        self.run_job()
        self.assertIn("extra", self.store.info)
        self.assertEqual(self.jobs, [])

    def test_error_skips_then_and_reports(self) -> None:
        then = mock.Mock()
        services.query_services.side_effect = OSError("dbus down")
        self.refresher.request(then=then)
        self.run_job()
        then.assert_not_called()
        self.assertIsInstance(self.events[-1][1], OSError)
        self.assertTrue(self.refresher.loaded)
        self.assertEqual(self.jobs, [])

    def test_closed_window_drops_results_and_requests(self) -> None:
        then = mock.Mock()
        self.refresher.request(then=then)
        self.closed = True
        self.run_job()
        then.assert_not_called()
        self.assertEqual(self.events, [("busy", True)])
        self.assertFalse(self.refresher.running)
        self.refresher.request()
        self.assertEqual(self.jobs, [])


class ActionTests(unittest.TestCase):
    def test_success(self) -> None:
        with mock.patch.object(services, "_run", return_value=completed()):
            self.assertTrue(services.run_systemctl_action("start", "cron").ok)

    def test_failure_reports_first_line(self) -> None:
        with mock.patch.object(services, "_run", return_value=completed(stderr="boom\nmore", rc=1)), \
                mock.patch("os.geteuid", return_value=1000):
            res = services.run_systemctl_action("start", "cron")
        self.assertFalse(res.ok)
        self.assertEqual(res.message, "boom")

    def test_failure_skips_the_notices_before_the_error(self) -> None:
        notices = ("Warning: The unit file, source configuration file or drop-ins of a.service changed on disk. "
                   "Run 'systemctl daemon-reload' to reload units.\n",
                   "Synchronizing state of a.service with SysV service script with /usr/lib/systemd/x.\n"
                   "Executing: /usr/lib/systemd/x enable a\n")
        for notice in notices:
            for error, reason in (("Job for a.service failed.\nmore", "Job for a.service failed."),
                                  ("", notice.splitlines()[0])):  # nothing better to show
                with self.subTest(notice=notice, error=error), \
                        mock.patch.object(services, "_run", return_value=completed(stderr=notice + error, rc=1)):
                    self.assertEqual(services.run_systemctl_action("start", "a").message, reason)

    def test_pkexec_fallback(self) -> None:
        calls = []

        def fake_run(cmd, timeout=None):
            calls.append(cmd)
            if cmd[0] == "systemctl":
                return completed(stderr="Failed: Interactive authentication required.", rc=1)
            return completed(rc=126)

        with mock.patch.object(services, "_run", side_effect=fake_run), \
                mock.patch("os.geteuid", return_value=1000), \
                mock.patch("shutil.which", return_value="/usr/bin/pkexec"):
            res = services.run_systemctl_action("stop", "cron")
        self.assertEqual(calls[1][:2], ["pkexec", "systemctl"])
        self.assertTrue(res.cancelled)

    def test_a_dismissed_password_dialog_is_no_failure(self) -> None:
        # What systemctl reports when the desktop's password dialog is dismissed.
        denied = completed(stderr="Failed to stop cron.service: Access denied\nSee system logs", rc=4)
        with mock.patch.object(services, "_run", return_value=denied):
            with mock.patch("os.geteuid", return_value=1000):
                self.assertEqual(services.run_systemctl_action("stop", "cron"),
                                 ActionResult(False, "password prompt dismissed or access denied", True))
            with mock.patch("os.geteuid", return_value=0):  # root is never asked: a real failure
                self.assertFalse(services.run_systemctl_action("stop", "cron").cancelled)


class ServiceStoreTests(TmpDirTest):
    def make_store(self) -> ServiceStore:
        conf = self.tmp / "services.conf"
        conf.write_text("# comment\nssh.service\n  Cron \nssh\n\n")
        store = ServiceStore(conf, self.audit)
        store.load_pinned()
        store.system = ["acpid", "Cron", "ssh", "zram"]
        store.info = {n: services.ServiceInfo(n, description=f"{n} daemon") for n in store.all_names()}
        return store

    def test_load_dedup_and_sort(self) -> None:
        self.assertEqual(self.make_store().pinned, ["Cron", "ssh"])

    def test_read_pinned_does_not_modify_store(self) -> None:
        store = self.make_store()
        store.pinned = ["other"]
        self.assertEqual(store.read_pinned(), ["Cron", "ssh"])
        self.assertEqual(store.pinned, ["other"])

    def test_merge_names(self) -> None:
        self.assertEqual(services.merge_names(["b", "a"], ["a", "c", "b"]), ["b", "a", "c"])

    def test_filter_pinned_first_and_excluded_from_system(self) -> None:
        store = self.make_store()
        pinned, system = store.filtered("")
        self.assertEqual(pinned, ["Cron", "ssh"])
        self.assertEqual(system, ["acpid", "zram"])
        pinned, system = store.filtered("ZRAM DAE")
        self.assertEqual((pinned, system), ([], ["zram"]))

    def test_pin_unpin_persist_and_log(self) -> None:
        store = self.make_store()
        self.assertTrue(store.pin("acpid"))
        self.assertFalse(store.pin("acpid"))
        self.assertEqual(store.pinned, ["acpid", "Cron", "ssh"])
        self.assertTrue(store.unpin("ssh"))
        self.assertFalse(store.unpin("ssh"))
        actions = [line.split('ACTION="')[1].split('"')[0] for line in self.log_lines()]
        self.assertEqual(actions, ["ADD_CONFIG", "REMOVE_CONFIG"])

    def test_changes_keep_the_other_lines(self) -> None:
        store = self.make_store()
        store.config_file.write_bytes(b"# web\nnginx.service\n\n# r\xe9seau\nssh\nssh.service\n")
        store.pin("zram")
        store.unpin("ssh")  # both spellings of it
        self.assertEqual(store.config_file.read_bytes(), b"# web\nnginx.service\n\n# r\xe9seau\nzram\n")
        self.assertEqual(store.pinned, ["nginx", "zram"])

    def test_pins_saved_by_another_program_are_kept(self) -> None:
        store = self.make_store()
        store.config_file.write_text("nginx\nssh\n")  # lssm-tui changed it meanwhile
        store.pin("zram")
        self.assertEqual(store.read_pinned(), ["nginx", "ssh", "zram"])
        store.config_file.write_text("mysql\nssh\nzram\n")
        store.unpin("ssh")
        self.assertEqual(store.read_pinned(), ["mysql", "zram"])
        self.assertEqual(store.pinned, ["mysql", "zram"])

    @unittest.skipIf(os.geteuid() == 0, "root can read every file")
    def test_unreadable_config_is_not_overwritten(self) -> None:
        store = self.make_store()
        store.config_file.chmod(0)
        store.load_pinned()  # shown as empty ...
        self.assertEqual(store.pinned, [])
        for change in (store.pin, store.unpin):  # ... but never saved like that
            with self.assertRaises(PermissionError):
                change("ssh")
        store.config_file.chmod(0o600)
        self.assertEqual(store.read_pinned(), ["Cron", "ssh"])

    def test_names_that_are_not_utf8_can_be_unpinned(self) -> None:
        store = self.make_store()
        store.config_file.write_bytes(b"# \xe1\ncaf\xe9\ncron\n")  # Latin-1
        store.load_pinned()
        self.assertTrue(store.unpin("caf\ufffd"))
        self.assertEqual(store.config_file.read_bytes(), b"# \xe1\ncron\n")

    def test_failed_save_leaves_the_pins_unchanged(self) -> None:
        store = self.make_store()
        with mock.patch.object(fsutil, "write_text", side_effect=PermissionError("denied")):
            for change in (lambda: store.pin("zram"), lambda: store.unpin("ssh")):
                with self.assertRaises(PermissionError):
                    change()
        self.assertEqual(store.pinned, ["Cron", "ssh"])


class ScriptTests(TmpDirTest):
    def test_parse(self) -> None:
        parsed = parse_scripts("# c\n a = /p \nb:/q\nbad\n=x\nc=\n")
        self.assertEqual([(s.name, s.path) for s in parsed], [("a", "/p"), ("b", "/q")])

    def test_parse_keeps_first_of_duplicate_names(self) -> None:
        parsed = parse_scripts("a=/one.sh\nb=/b.sh\na=/two.sh\n")
        self.assertEqual([(s.name, s.path) for s in parsed], [("a", "/one.sh"), ("b", "/b.sh")])

    def test_normalize_path(self) -> None:
        self.assertEqual(normalize_path("~/x/../y.sh", Path("/home/u")), "/home/u/y.sh")

    def test_relative_path_is_relative_to_home(self) -> None:
        with mock.patch("os.getcwd", return_value="/somewhere/else"):
            self.assertEqual(normalize_path("bin/y.sh", Path("/home/u")), "/home/u/bin/y.sh")

    def test_home_in_a_hand_written_path(self) -> None:
        store = ScriptStore(self.tmp / "scripts.conf", self.audit, self.tmp)
        store.config_file.write_text("a=~/a.sh\nb=/x/~/b.sh\n")
        (self.tmp / "a.sh").write_text("")
        store.load()
        self.assertEqual([s.path for s in store.scripts], [str(self.tmp / "a.sh"), "/x/~/b.sh"])
        self.assertTrue(store.scripts[0].exists)
        store.remove("b")
        self.assertEqual(store.config_file.read_text(), "a=~/a.sh\n")  # the line stays as written

    def test_a_hand_written_relative_path_is_relative_to_home(self) -> None:
        store = ScriptStore(self.tmp / "scripts.conf", self.audit, self.tmp)
        store.config_file.write_text("a=bin/a.sh\n")
        store.load()
        self.assertEqual(store.scripts[0].path, str(self.tmp / "bin/a.sh"))

    def test_an_equals_sign_comes_before_a_colon(self) -> None:
        # Like lssm-tui, which reads the same file.
        self.assertEqual(parse_scripts("b:/opt/run=fast.sh\n"), [Script("b:/opt/run", "fast.sh")])

    def test_add_update_rename_remove(self) -> None:
        store = ScriptStore(self.tmp / "scripts.conf", self.audit, self.tmp)
        store.load()
        self.assertIn("Added", store.add_or_update("a", "/a.sh"))
        self.assertIn("Added", store.add_or_update("b", "/b.sh"))
        self.assertIn("Updated", store.add_or_update("a", "/a2.sh"))
        self.assertIn("Updated", store.add_or_update("c", "/c.sh", old_name="a"))
        self.assertEqual(store.config_file.read_text(), "c=/c.sh\nb=/b.sh\n")
        # Renaming onto an existing name merges the entries.
        store.add_or_update("b", "/merged.sh", old_name="c")
        self.assertEqual(store.config_file.read_text(), "b=/merged.sh\n")
        self.assertIn("Removed", store.remove("b"))
        self.assertIn("not found", store.remove("b"))
        self.assertEqual(store.filtered(""), [])

    def test_changes_keep_the_other_lines(self) -> None:
        store = ScriptStore(self.tmp / "scripts.conf", self.audit, self.tmp)
        store.config_file.write_bytes(b"# mine\na:/a.sh\nnot an entry\nb = /r\xe9.sh\na=/hidden.sh\n")
        store.add_or_update("c", "/c.sh")
        store.add_or_update("x", "/x.sh", old_name="a")  # the repeated "a" goes too
        self.assertEqual(store.config_file.read_bytes(),
                         b"# mine\nx=/x.sh\nnot an entry\nb = /r\xe9.sh\nc=/c.sh\n")
        store.remove("x")
        self.assertEqual(store.config_file.read_bytes(), b"# mine\nnot an entry\nb = /r\xe9.sh\nc=/c.sh\n")
        self.assertEqual([s.name for s in store.scripts], ["b", "c"])

    def test_scripts_saved_by_another_program_are_kept(self) -> None:
        store = ScriptStore(self.tmp / "scripts.conf", self.audit, self.tmp)
        store.load()
        store.config_file.write_text("a=/a.sh\nb=/b.sh\n")  # lssm-tui changed it meanwhile
        store.add_or_update("c", "/c.sh")
        self.assertEqual(store.config_file.read_text(), "a=/a.sh\nb=/b.sh\nc=/c.sh\n")
        store.config_file.write_text("a=/a.sh\nb=/b.sh\nd=/d.sh\n")
        store.remove("a")
        self.assertEqual(store.config_file.read_text(), "b=/b.sh\nd=/d.sh\n")

    @unittest.skipIf(os.geteuid() == 0, "root can read every file")
    def test_unreadable_config_is_not_overwritten(self) -> None:
        store = ScriptStore(self.tmp / "scripts.conf", self.audit, self.tmp)
        store.config_file.write_text("a=/a.sh\n")
        store.config_file.chmod(0)
        store.load()  # shown as empty ...
        self.assertEqual(store.scripts, [])
        for change in (lambda: store.add_or_update("b", "/b.sh"), lambda: store.remove("a")):
            with self.assertRaises(PermissionError):  # ... but never saved like that
                change()
        store.config_file.chmod(0o600)
        self.assertEqual(store.config_file.read_text(), "a=/a.sh\n")

    def test_names_that_are_not_utf8_can_be_removed(self) -> None:
        store = ScriptStore(self.tmp / "scripts.conf", self.audit, self.tmp)
        store.config_file.write_bytes(b"z\xe1loha=/a.sh\nb=/b\xe1.sh\n")
        store.load()
        self.assertIn("Removed", store.remove(store.scripts[0].name))
        self.assertEqual(store.config_file.read_bytes(), b"b=/b\xe1.sh\n")

    def test_failed_save_leaves_the_scripts_unchanged(self) -> None:
        store = ScriptStore(self.tmp / "scripts.conf", self.audit, self.tmp)
        store.add_or_update("a", "/a.sh")
        with mock.patch.object(fsutil, "write_text", side_effect=PermissionError("denied")):
            for change in (lambda: store.add_or_update("b", "/b.sh"),
                           lambda: store.add_or_update("c", "/c.sh", old_name="a"),
                           lambda: store.remove("a")):
                with self.assertRaises(PermissionError):
                    change()
        self.assertEqual(store.scripts, [Script("a", "/a.sh")])

    def test_invalid_names(self) -> None:
        self.assertIsNone(invalid_name_reason("backup"))
        self.assertIsNone(invalid_name_reason("a#b"))
        self.assertIsNotNone(invalid_name_reason("a=b"))
        self.assertIsNotNone(invalid_name_reason("#nightly"))
        self.assertIsNotNone(invalid_name_reason("a\nb"))
        self.assertIsNotNone(invalid_name_reason("a\rb"))
        self.assertIsNotNone(invalid_name_reason("a\u2028b"))
        self.assertIsNotNone(invalid_name_reason("a\tb"))

    def test_invalid_paths(self) -> None:
        self.assertIsNone(invalid_path_reason("/opt/my script.sh"))
        self.assertIsNone(invalid_path_reason("/opt/a\tb.sh"))
        self.assertIsNotNone(invalid_path_reason("/opt/a\nb.sh"))
        self.assertIsNotNone(invalid_path_reason("/opt/a\u2029b.sh"))
        self.assertIsNotNone(invalid_path_reason("/opt/z\udce1loha.sh"))  # a Latin-2 file name
        self.assertIsNotNone(invalid_entry_reason("ok", "/a\n/b"))
        self.assertIsNone(invalid_entry_reason("ok", "/a/b"))

    def test_filter_by_name_or_path(self) -> None:
        store = ScriptStore(self.tmp / "scripts.conf", self.audit, self.tmp)
        store.scripts = parse_scripts("backup=/opt/Tools/b.sh\nclean=/home/x/c.sh\n")
        self.assertEqual([s.name for s in store.filtered("tools")], ["backup"])
        self.assertEqual([s.name for s in store.filtered("CLE")], ["clean"])

    def test_log_run(self) -> None:
        store = ScriptStore(self.tmp / "scripts.conf", self.audit, self.tmp)
        store.log_run("a", 0)
        store.log_run("a", 2)
        store.log_run("a", None, "file not found")
        lines = self.log_lines()
        self.assertIn('RESULT="SUCCESS" DETAILS="exit code 0"', lines[0])
        self.assertIn('RESULT="FAILURE" DETAILS="exit code 2"', lines[1])
        self.assertIn('DETAILS="file not found"', lines[2])

    def test_log_run_as_admin(self) -> None:
        store = ScriptStore(self.tmp / "scripts.conf", self.audit, self.tmp)
        store.log_run("a", 0, as_admin=True)
        store.log_run("a", None, "sudo is not installed", as_admin=True)
        lines = self.log_lines()
        self.assertIn('RESULT="SUCCESS" DETAILS="exit code 0 (as root via sudo)"', lines[0])
        self.assertIn('RESULT="FAILURE" DETAILS="sudo is not installed (as root via sudo)"', lines[1])


class TerminateTests(unittest.TestCase):
    def test_kills_the_whole_process_group(self) -> None:
        # The shell (session leader) starts a grandchild; both must get SIGTERM.
        proc = subprocess.Popen(["sh", "-c", "sleep 30 & echo $!; wait"], stdout=subprocess.PIPE,
                                start_new_session=True, text=True)
        grandchild = int(proc.stdout.readline())
        self.assertTrue(terminate_process_group(proc.pid))
        self.assertEqual(proc.wait(timeout=5), -signal.SIGTERM)
        proc.stdout.close()
        for _ in range(50):  # the grandchild is reparented; wait until it is gone
            try:
                os.kill(grandchild, 0)
            except ProcessLookupError:
                break
            subprocess.run(["sleep", "0.05"])
        else:
            os.kill(grandchild, signal.SIGKILL)
            self.fail("grandchild survived")

    def test_falls_back_to_the_process_alone(self) -> None:
        with mock.patch("os.killpg", side_effect=PermissionError), mock.patch("os.kill") as kill:
            self.assertTrue(terminate_process_group(42))
        kill.assert_called_once_with(42, signal.SIGTERM)

    def test_reports_failure(self) -> None:
        with mock.patch("os.killpg", side_effect=PermissionError), \
                mock.patch("os.kill", side_effect=PermissionError):
            self.assertFalse(terminate_process_group(42))


class FakeRun(ScriptRunLogic):
    """A run window without widgets, for the process ``pid``."""

    def __init__(self, pid: int | None) -> None:
        self.finished: list = []
        self._init_run(Script("a", "/a.sh"), lambda _s, code, note, _a: self.finished.append((code, note)),
                       None, False)
        self.pid, self.running, self.interrupts = pid, True, 0

    def _interrupt(self) -> None:
        self.interrupts += 1

    def _show_running(self) -> None:
        pass

    def _show_title(self, text: str) -> None:
        pass

    def _show_result(self, text: str, kind: str) -> None:
        pass


class StopTests(unittest.TestCase):
    def start(self, script: str) -> subprocess.Popen:
        proc = subprocess.Popen(["bash", "-c", script + "\necho ready\nfor i in {1..100}; do sleep 0.1; done"],
                                stdout=subprocess.PIPE, start_new_session=True, text=True)
        self.addCleanup(proc.stdout.close)
        self.addCleanup(proc.wait)
        self.addCleanup(proc.kill)
        self.assertEqual(proc.stdout.readline(), "ready\n")
        return proc

    def test_a_script_that_ignores_stop_is_killed(self) -> None:
        with mock.patch.object(scripts, "KILL_SECONDS", 0.2):
            for stop in (ScriptRunLogic.stop, ScriptRunLogic.terminate):
                proc = self.start("trap '' TERM HUP")
                stop(FakeRun(proc.pid))
                self.assertEqual(proc.wait(timeout=5), -signal.SIGKILL)

    def test_a_script_may_clean_up_after_stop(self) -> None:
        proc = self.start("trap 'sleep 0.3; exit 7' TERM")
        FakeRun(proc.pid).stop()
        self.assertEqual(proc.wait(timeout=5), 7)

    def test_a_root_script_is_not_reported_as_terminated_while_it_runs(self) -> None:
        with mock.patch("lssm.runlogic.terminate_process_group", return_value=False):  # EPERM
            run = FakeRun(self.start("").pid)
            run.terminate()
            self.assertEqual((run.interrupts, run.finished), (1, [(None, MAY_RUN_NOTE)]))
            proc = self.start("")
            run = FakeRun(proc.pid)
            run._interrupt = proc.kill  # Ctrl+C works, e.g. at the password prompt
            run.terminate()
            self.assertEqual(run.finished, [(None, TERMINATED_NOTE)])

    def test_a_script_that_succeeds_after_stop_is_no_failure(self) -> None:
        for code, result in ((0, (0, "")), (143, (143, TERMINATED_NOTE))):
            run = FakeRun(None)
            run.stop()
            run._finish(code)
            self.assertEqual(run.finished, [result])

    def test_a_restart_waits_until_scripts_are_killed(self) -> None:
        with mock.patch.object(scripts, "KILL_SECONDS", 0.2):
            proc = self.start("trap '' TERM HUP")
            FakeRun(proc.pid).terminate()
            with mock.patch("os.execv"):
                entry._restart([])
        self.assertEqual(proc.wait(timeout=1), -signal.SIGKILL)


class FakeViewer(TextViewerLogic):
    """A log viewer without widgets; ``threads`` holds the loads that have not finished."""

    def __init__(self, scroll_to_end: bool = True) -> None:
        self.threads: list = []
        self.shown: list = []
        self.lines, self.state = 30, (5, False)  # (scroll position, at the end)
        self._init_viewer(lambda n: f"{n} lines", scroll_to_end, None)

    def _run_in_thread(self, work, done) -> None:
        self.threads.append((work, done))

    def finish(self, text: str | None = None, error: Exception | None = None) -> None:
        work, done = self.threads.pop(0)
        done(work() if text is None else text, error)

    def _lines(self) -> int:
        return self.lines

    def _show_loading(self, loading: bool) -> None:
        self.loading_shown = loading

    def _scroll_state(self):
        return self.state

    def _show_text(self, text: str) -> None:
        self.shown.append(text)

    def _scroll_to(self, position) -> None:
        self.shown.append(position)


class ViewerLogicTests(unittest.TestCase):
    def test_a_reload_while_loading_runs_once_afterwards(self) -> None:
        viewer = FakeViewer()
        viewer.reload()
        viewer.lines = 50
        viewer.reload()
        viewer.reload()
        self.assertEqual((len(viewer.threads), viewer.loading_shown), (1, True))
        viewer.finish("a")
        self.assertEqual(len(viewer.threads), 1)
        viewer.finish()
        self.assertEqual((viewer.shown[-2], viewer.threads, viewer.loading_shown), ("50 lines", [], False))

    def test_scroll_position(self) -> None:
        viewer = FakeViewer()
        for text, at_end, position in (("a", False, None),  # the first text: to the end
                                       ("b", False, 5), ("c", True, None)):
            viewer.state = (5, at_end)
            viewer.reload()
            viewer.finish(text)
            self.assertEqual(viewer.shown, [text, position])
            viewer.shown.clear()
        viewer.reload()
        viewer.finish("c")
        self.assertEqual(viewer.shown, [])  # the same text is not set again
        viewer = FakeViewer(scroll_to_end=False)
        viewer.reload()
        viewer.finish("a")
        self.assertEqual(viewer.shown, ["a", 5])

    def test_errors_empty_output_and_closing(self) -> None:
        viewer = FakeViewer()
        viewer.reload()
        viewer.finish("")
        viewer.reload()
        viewer.finish("", OSError("boom"))
        self.assertEqual(viewer.shown[::2], ["(no output)", "boom"])
        viewer.reload()
        viewer.reload()
        viewer._closed = True
        viewer.finish("late")
        self.assertNotIn("late", viewer.shown)
        self.assertEqual(viewer.threads, [])


class FakeEditor(ScriptEditLogic):
    markup_escape = staticmethod(html.escape)

    def __init__(self, store: ScriptStore, script: Script | None) -> None:
        self.texts = ("", "")
        self._init_edit(store, store.home, script)

    def _entered(self) -> tuple[str, str]:
        return self.texts

    def _show_hints(self, ok: bool, notes: list[str]) -> None:
        self.ok, self.notes = ok, notes


class EditorLogicTests(TmpDirTest):
    def test_result_and_hints(self) -> None:
        editor = FakeEditor(ScriptStore(self.tmp / "s.conf", self.audit, Path("/home/me")), None)
        for texts, result, note in ((("", ""), None, ""), (("a", ""), None, ""),
                                    (("a=b", "/x.sh"), None, "must not contain"),
                                    ((" a ", " ~/x.sh "), ("a", "/home/me/x.sh"), "/home/me/x.sh")):
            with self.subTest(texts=texts):
                editor.texts = texts
                editor._validate()
                self.assertEqual((editor._result(), editor.ok), (result, result is not None))
                self.assertIn(note, "".join(editor.notes))

    def test_folder_to_browse(self) -> None:
        editor = FakeEditor(ScriptStore(self.tmp / "s.conf", self.audit, self.tmp), None)
        self.assertIsNone(editor._browse_folder())
        editor.texts = ("", str(self.tmp / "x.sh"))
        self.assertEqual(editor._browse_folder(), str(self.tmp.resolve()))
        editor.texts = ("", "/no/such/x.sh")
        self.assertIsNone(editor._browse_folder())


class RunArgvTests(unittest.TestCase):
    @staticmethod
    def which(name: str) -> str | None:
        return {"bash": "/usr/bin/bash", "sudo": "/usr/bin/sudo"}.get(name)

    def test_normal_run(self) -> None:
        self.assertEqual(build_run_argv("/s.sh", which=self.which), ["/usr/bin/bash", "/s.sh"])

    def test_admin_run_uses_sudo(self) -> None:
        self.assertEqual(build_run_argv("/s.sh", True, euid=1000, which=self.which),
                         ["/usr/bin/sudo", "--", "/usr/bin/bash", "/s.sh"])

    def test_admin_run_as_root_skips_sudo(self) -> None:
        self.assertEqual(build_run_argv("/s.sh", True, euid=0, which=self.which),
                         ["/usr/bin/bash", "/s.sh"])

    def test_admin_run_without_sudo(self) -> None:
        with self.assertRaises(ElevationError):
            build_run_argv("/s.sh", True, euid=1000, which=lambda n: None)


class FsutilTests(TmpDirTest):
    def sudo_env(self, home: Path):
        pw = mock.Mock(pw_dir=str(home))
        return [mock.patch("os.geteuid", return_value=0),
                mock.patch.dict("os.environ", {"SUDO_UID": "1234", "SUDO_GID": "5678"}),
                mock.patch("pwd.getpwuid", return_value=pw),
                mock.patch("os.chown")]

    def test_under_sudo_new_dirs_and_file_are_chowned(self) -> None:
        home = self.tmp / "home"
        home.mkdir()
        target = home / ".config" / "service_manager" / "services.conf"
        patches = self.sudo_env(home)
        for patch in patches:
            patch.start()
        try:
            fsutil.write_text(target, "x\n")
            chowned = [c.args for c in fsutil.os.chown.call_args_list]
        finally:
            for patch in reversed(patches):
                patch.stop()
        self.assertEqual(target.read_text(), "x\n")
        self.assertEqual(chowned, [(home / ".config", 1234, 5678),
                                   (home / ".config" / "service_manager", 1234, 5678),
                                   (target, 1234, 5678)])

    def test_outside_home_or_not_root_is_left_alone(self) -> None:
        home = self.tmp / "home"
        home.mkdir()
        patches = self.sudo_env(home)
        for patch in patches:
            patch.start()
        try:
            fsutil.write_text(self.tmp / "etc" / "services.conf", "x\n")
            outside_calls = fsutil.os.chown.call_count
        finally:
            for patch in reversed(patches):
                patch.stop()
        self.assertEqual(outside_calls, 0)
        with mock.patch("os.geteuid", return_value=1000), mock.patch("os.chown") as chown:
            fsutil.write_text(home / "a" / "b.conf", "x\n")
        chown.assert_not_called()


class PrefsTests(TmpDirTest):
    def test_prefs_file_next_to_services_config(self) -> None:
        p = resolve_paths(config=str(self.tmp / "cfg" / "svc.conf"))
        self.assertEqual(p.prefs_file, self.tmp / "cfg" / "lssm-gui.conf")
        p = resolve_paths()
        self.assertEqual(p.prefs_file, p.real_home / ".config" / "service_manager" / "lssm-gui.conf")
        self.assertEqual(p.prefs_file.parent, p.config_file.parent)
        self.assertEqual(p.prefs_file.parent, p.scripts_config_file.parent)

    def test_parse(self) -> None:
        self.assertEqual(prefs.parse_prefs(""), prefs.Preferences())
        parsed = prefs.parse_prefs(
            "# comment\n toolkit = Qt \n theme = Dark \nshow_resources=no\nauto_refresh=TRUE\n"
            "journal_lines=200  # lines\nwindow_width=1200\nwindow_height=800\nwindow_maximized=1\n")
        self.assertEqual(parsed, prefs.Preferences(
            toolkit="qt", theme="dark", show_resources=False, auto_refresh=True, journal_lines=200,
            window_width=1200, window_height=800, window_maximized=True))

    def test_parse_invalid_values_fall_back(self) -> None:
        parsed = prefs.parse_prefs("toolkit=tk\ntheme=purple\nshow_resources=maybe\njournal_lines=abc\n"
                                   "bogus line\nunknown=1\nwindow_width=5\njournal_lines=999999\n")
        self.assertEqual(parsed.toolkit, toolkits.TOOLKIT_GTK)
        self.assertEqual(parsed.theme, prefs.THEME_SYSTEM)
        self.assertTrue(parsed.show_resources)
        self.assertEqual(parsed.journal_lines, prefs.JOURNAL_LINES_RANGE[1])
        self.assertEqual(parsed.window_width, prefs.WINDOW_SIZE_RANGE[0])

    def test_load_missing_and_round_trip(self) -> None:
        path = self.tmp / "cfg" / "lssm-gui.conf"
        self.assertEqual(prefs.load_prefs(path), prefs.Preferences())
        saved = prefs.Preferences(toolkit="qt", theme="light", show_resources=False, auto_refresh=True,
                                  journal_lines=500, window_width=900, window_height=700,
                                  window_maximized=True)
        prefs.save_prefs(path, saved)
        self.assertEqual(prefs.load_prefs(path), saved)

    def test_store_writes_only_on_change(self) -> None:
        path = self.tmp / "cfg" / "lssm-gui.conf"
        store = prefs.PrefsStore(path)
        self.assertIsNone(store.update(theme="light"))   # default -> changed: written
        self.assertEqual(prefs.load_prefs(path).theme, "light")
        path.unlink()
        self.assertIsNone(store.update(theme="light"))   # unchanged: not rewritten
        self.assertFalse(path.exists())
        self.assertIsNone(store.update(journal_lines=50))
        self.assertEqual(prefs.PrefsStore(path).prefs, store.prefs)

    def test_store_keeps_what_another_window_saved(self) -> None:
        path = self.tmp / "lssm-gui.conf"
        first, second = prefs.PrefsStore(path), prefs.PrefsStore(path)
        first.update(theme="dark")
        second.update(window_width=900)
        saved = prefs.load_prefs(path)
        self.assertEqual((saved.theme, saved.window_width), ("dark", 900))
        self.assertEqual(second.prefs.theme, "system")  # what the second window still shows

    def test_store_reports_write_error(self) -> None:
        blocker = self.tmp / "file"
        blocker.write_text("")
        store = prefs.PrefsStore(blocker / "lssm-gui.conf")  # parent is a file
        error = store.update(auto_refresh=True)
        self.assertIn("cannot save settings", error)
        self.assertTrue(store.prefs.auto_refresh)  # still applied for this session

    def test_store_retries_a_failed_save(self) -> None:
        path = self.tmp / "lssm-gui.conf"
        store = prefs.PrefsStore(path)
        with mock.patch.object(fsutil, "write_text", side_effect=OSError("disk full")):
            self.assertIn("disk full", store.update(theme="dark"))
            self.assertIn("disk full", store.update(theme="dark"))
        self.assertIsNone(store.update(window_width=900))
        saved = prefs.load_prefs(path)
        self.assertEqual((saved.theme, saved.window_width), ("dark", 900))
        path.unlink()
        store.update(window_width=900)  # nothing left to save
        self.assertFalse(path.exists())

    def test_is_dark_name(self) -> None:
        for name in ("Adwaita-dark", "Mint-Y-Dark-Orange", "Mint-L-Darker-Teal", "Arc-Dark"):
            self.assertTrue(prefs.is_dark_name(name), name)
        for name in ("Adwaita", "Mint-Y-Orange", "Darkly", "HighContrast"):
            self.assertFalse(prefs.is_dark_name(name), name)

    def test_variants(self) -> None:
        names = {"Adwaita", "Adwaita-dark", "Mint-Y-Orange", "Mint-Y-Dark-Orange",
                 "Mint-L-Teal", "Mint-L-Darker-Teal", "Yaru-blue", "Yaru-blue-dark"}
        exists = names.__contains__
        self.assertEqual(prefs.light_variant("Adwaita-dark", exists), "Adwaita")
        self.assertEqual(prefs.light_variant("Mint-Y-Dark-Orange", exists), "Mint-Y-Orange")
        self.assertEqual(prefs.light_variant("Mint-L-Darker-Teal", exists), "Mint-L-Teal")
        self.assertIsNone(prefs.light_variant("Mint-Y-Orange", exists))
        self.assertIsNone(prefs.light_variant("Foo-dark", exists))
        self.assertEqual(prefs.dark_variant("Mint-Y-Orange", exists), "Mint-Y-Dark-Orange")
        self.assertEqual(prefs.dark_variant("Yaru-blue", exists), "Yaru-blue-dark")
        self.assertEqual(prefs.dark_variant("Adwaita", exists), "Adwaita-dark")
        self.assertIsNone(prefs.dark_variant("Adwaita-dark", exists))
        self.assertIsNone(prefs.dark_variant("Unknown", exists))

    def test_theme_files(self) -> None:
        dirs = prefs.theme_dirs(str(self.tmp / "data"), str(self.tmp / "home"), [str(self.tmp / "sys")])
        css = self.tmp / "sys" / "themes" / "Foo" / "gtk-4.0"
        css.mkdir(parents=True)
        (css / "gtk.css").write_text("")
        self.assertTrue(prefs.theme_exists("Foo", dirs))
        self.assertTrue(prefs.theme_exists("Adwaita", dirs))
        self.assertFalse(prefs.theme_exists("Bar", dirs))
        self.assertFalse(prefs.has_dark_variant("Foo", dirs))
        (css / "gtk-dark.css").write_text("")
        self.assertTrue(prefs.has_dark_variant("Foo", dirs))
        self.assertTrue(prefs.has_dark_variant("Adwaita", dirs))


class ToolkitTests(TmpDirTest):
    def test_cli_override(self) -> None:
        self.assertIsNone(parse_args([]).toolkit)
        self.assertEqual(parse_args(["--toolkit", "qt"]).toolkit, "qt")
        with self.assertRaises(SystemExit), mock.patch("sys.stderr"):
            parse_args(["--toolkit", "tk"])

    def test_binding_order(self) -> None:
        self.assertEqual(toolkits.qt_binding_candidates({}), ["PyQt6", "PySide6"])
        self.assertEqual(toolkits.qt_binding_candidates({"QT_API": "pyside6"}), ["PySide6", "PyQt6"])

    def test_gtk_is_available_only_with_gtk_4(self) -> None:
        gi = mock.Mock()
        with mock.patch.dict("sys.modules", gi=gi):
            self.assertTrue(toolkits.is_available("gtk"))
            gi.require_version.assert_called_once_with("Gtk", "4.0")
            gi.require_version.side_effect = ValueError("Namespace Gtk not available for version 4.0")
            self.assertFalse(toolkits.is_available("gtk"))  # a GTK 3 desktop
        with mock.patch.dict("sys.modules", gi=None):
            self.assertFalse(toolkits.is_available("gtk"))  # no PyGObject

    def test_is_available_does_not_import_qt(self) -> None:
        found = set()
        find = lambda name: object() if name in found else None  # noqa: E731
        self.assertFalse(toolkits.is_available("qt", find))
        found.add("PySide6")
        self.assertTrue(toolkits.is_available("qt", find))

    def test_install_hint_fits_the_distribution(self) -> None:
        def hint(what: str, *installed: str) -> str:
            with mock.patch("shutil.which", lambda name: f"/usr/bin/{name}" if name in installed else None):
                return toolkits.install_hint(what)

        self.assertEqual(hint("qt", "apt"), "sudo apt install python3-pyqt6")
        self.assertEqual(hint("gtk", "dnf"), "sudo dnf install python3-gobject gtk4 vte291-gtk4")
        self.assertEqual(hint(toolkits.VTE, "dnf"), "sudo dnf install vte291-gtk4")
        self.assertEqual(hint(toolkits.VTE, "apt", "dnf"), "sudo apt install gir1.2-vte-3.91")

    def test_change_message(self) -> None:
        self.assertIn("Restart", toolkit_change_message("qt", "gtk", True)[0])
        self.assertEqual(toolkit_change_message("qt", "gtk", False)[1], "warning")
        self.assertIn("nothing changes", toolkit_change_message("gtk", "gtk", True)[0])

    def _main(self, saved: str, available: set[str], *args: str) -> tuple[int, list[str]]:
        prefs.save_prefs(self.tmp / "lssm-gui.conf", prefs.Preferences(toolkit=saved))
        loaded: list[str] = []

        def loader(tk):
            def load():
                loaded.append(tk)
                return None if tk in available else f"{tk} missing"
            return load

        run = lambda options, notice: (loaded.append(f"run:{notice is not None}"), 0)[1]  # noqa: E731
        with mock.patch.object(entry, "_load_gtk", loader("gtk")), \
                mock.patch.object(entry, "_load_qt", loader("qt")), \
                mock.patch.object(entry, "_run_gtk", run), mock.patch.object(entry, "_run_qt", run), \
                mock.patch("sys.stderr"):
            code = entry.main(["--no-log", "--config", str(self.tmp / "svc.conf"), *args])
        return code, loaded

    def test_main_loads_only_the_selected_toolkit(self) -> None:
        self.assertEqual(self._main("qt", {"gtk", "qt"}), (0, ["qt", "run:False"]))
        self.assertEqual(self._main("gtk", {"gtk", "qt"}), (0, ["gtk", "run:False"]))
        self.assertEqual(self._main("gtk", {"gtk", "qt"}, "--toolkit", "qt"), (0, ["qt", "run:False"]))

    def test_restart_command_drops_toolkit_option(self) -> None:
        cmd = toolkits.restart_command
        args = ["--no-log", "--toolkit", "qt", "--config", "/c", "--toolkit=gtk", "--tool", "qt"]
        self.assertEqual(cmd("/opt/lssm-gui", args, "/usr/bin/python3"),
                         ["/usr/bin/python3", "/opt/lssm-gui", "--no-log", "--config", "/c"])
        self.assertEqual(cmd("/src/lssm/__main__.py", ["--toolkit=qt"], "/usr/bin/python3"),
                         ["/usr/bin/python3", "-m", "lssm"])
        self.assertEqual(cmd("lssm-gui", ["--log", "/l"], "/opt/lssm-gui", frozen=True),
                         ["/opt/lssm-gui", "--log", "/l"])

    def test_restart_keeps_ignoring_the_users_packages(self) -> None:
        for no_user_site, options in ((1, ["-s"]), (0, [])):
            with (mock.patch.object(sys, "flags", mock.Mock(no_user_site=no_user_site)),
                  mock.patch.object(sys, "argv", ["/usr/bin/lssm-gui"]),
                  mock.patch.object(os, "execv") as execv):
                entry._restart(["--no-log"])
            self.assertEqual(execv.call_args.args[1],
                             [sys.executable, *options, "/usr/bin/lssm-gui", "--no-log"])
        # A bundled executable does not take Python's options.
        self.assertEqual(toolkits.restart_command("lssm-gui", [], "/opt/lssm-gui", frozen=True, no_user_site=True),
                         ["/opt/lssm-gui"])

    def test_main_restarts_only_when_asked(self) -> None:
        with mock.patch.object(entry, "_restart") as restart:
            self._main("gtk", {"gtk"})
            restart.assert_not_called()
            with mock.patch.object(toolkits, "_restart_requested", True):
                self._main("gtk", {"gtk"})
                self.assertEqual(self._main("gtk", set()), (1, ["gtk", "qt"]))  # failed run: no restart
        restart.assert_called_once()

    def test_main_falls_back_unless_explicit(self) -> None:
        self.assertEqual(self._main("qt", {"gtk"}), (0, ["qt", "gtk", "run:True"]))
        self.assertEqual(self._main("gtk", {"gtk"}, "--toolkit", "qt"), (1, ["qt"]))
        self.assertEqual(self._main("gtk", set()), (1, ["gtk", "qt"]))


class AtomicWriteTests(TmpDirTest):
    def test_replaces_content_and_keeps_mode(self) -> None:
        target = self.tmp / "services.conf"
        target.write_text("old\n")
        target.chmod(0o600)
        fsutil.write_text(target, "new\n")
        self.assertEqual(target.read_text(), "new\n")
        self.assertEqual(target.stat().st_mode & 0o777, 0o600)
        self.assertEqual(sorted(p.name for p in self.tmp.iterdir()), ["services.conf"])

    def test_writes_through_a_symlink(self) -> None:
        real = self.tmp / "dotfiles" / "services.conf"
        real.parent.mkdir()
        real.write_text("old\n")
        link = self.tmp / "services.conf"
        link.symlink_to(real)
        fsutil.write_text(link, "new\n")
        self.assertTrue(link.is_symlink())
        self.assertEqual(real.read_text(), "new\n")

    def test_failed_write_keeps_old_file(self) -> None:
        target = self.tmp / "services.conf"
        target.write_text("old\n")
        with mock.patch("os.replace", side_effect=OSError("disk full")), \
                self.assertRaises(OSError):
            fsutil.write_text(target, "new\n")
        self.assertEqual(target.read_text(), "old\n")
        self.assertEqual(sorted(p.name for p in self.tmp.iterdir()), ["services.conf"])


def _gtk_dialogs():
    """lssm.gtk.dialogs, or None when GTK 4 is not installed."""
    try:
        from lssm.gtk import dialogs
    except (ImportError, ValueError):
        return None
    return dialogs


@unittest.skipIf(_gtk_dialogs() is None, "GTK 4 is not installed")
class GtkHighlightTests(unittest.TestCase):
    def tagged_lines(self, text: str) -> list[str]:
        """Highlight ``text`` like the log viewer; the tags of each buffer line's text."""
        dialogs = _gtk_dialogs()
        viewer = object.__new__(dialogs.TextViewerDialog)
        viewer.buffer = buffer = dialogs.Gtk.TextBuffer()
        for name in ("error", "warn", "ok"):
            buffer.create_tag(name)
        buffer.set_text(text)
        viewer._highlight(text)
        result = []
        for i in range(buffer.get_line_count()):
            start = dialogs._iter_at_line(buffer, i)
            end = start.copy()
            if not end.ends_line():
                end.forward_to_line_end()
            names = set()
            it = start.copy()
            while it.compare(end) < 0:  # every character of the line has the same tags
                names.add(",".join(sorted(t.props.name for t in it.get_tags())))
                it.forward_char()
            result.append("|".join(sorted(names)))
        return result

    def test_lines_and_runs(self) -> None:
        text = ("ok line\nfirst error\nsecond error\r\nwarning: a\rwarning: b\u2029"
                "plain \u2028 error inside one line\n     Active: active (running)\n")
        self.assertEqual(self.tagged_lines(text),
                         ["", "error", "error", "warn", "warn", "error", "ok", ""])


@unittest.skipIf(_gtk_dialogs() is None, "GTK 4 is not installed")
class GtkOutputTests(unittest.TestCase):
    """The reader thread of the run window without VTE."""

    def pump(self, command: str) -> tuple[str, list[int]]:
        dialogs = _gtk_dialogs()
        proc = subprocess.Popen(["bash", "-c", command], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                start_new_session=True)
        self.addCleanup(terminate_process_group, proc.pid)  # what is left in the background
        output: list[str] = []
        codes: list[int] = []
        runner = object.__new__(dialogs.ScriptRunDialog)
        runner._post_output = output.append
        runner._flush_output = lambda: None
        runner._finish = codes.append
        with mock.patch.object(dialogs.GLib, "idle_add", lambda callback: callback()):
            runner._pump_output(proc)
        return "".join(output), codes

    def test_all_output_and_the_exit_code(self) -> None:
        output, codes = self.pump("head -c 300000 /dev/zero | tr '\\0' x; echo end; exit 3")
        self.assertEqual((len(output), output[-4:], codes), (300004, "end\n", [3]))

    def test_output_with_a_nul_character_is_shown_completely(self) -> None:
        dialogs = _gtk_dialogs()
        runner = object.__new__(dialogs.ScriptRunDialog)
        runner._out_lock, runner._out_room = threading.Lock(), threading.Event()
        runner._out_pending, runner._closed = ["before\0", "after\n"], False
        runner.buffer, runner.text_view = dialogs.Gtk.TextBuffer(), mock.Mock()
        runner._flush_output()
        self.assertEqual(runner.buffer.props.text, "before\ufffdafter\n")

    def test_does_not_wait_for_background_programs(self) -> None:
        start = time.monotonic()
        self.assertEqual(self.pump("sleep 5 & echo done"), ("done\n", [0]))
        self.assertLess(time.monotonic() - start, 3)

    def test_does_not_read_on_from_a_background_program(self) -> None:
        output, codes = self.pump("yes & echo done")
        self.assertEqual(codes, [0])


class UiCommonTests(unittest.TestCase):
    def test_classify_log_line(self) -> None:
        self.assertEqual(classify_log_line("     Active: active (running) since"), "ok")
        self.assertEqual(classify_log_line("     Active: failed (Result: exit-code)"), "error")
        self.assertEqual(classify_log_line("     Active: inactive (dead)"), "warn")
        self.assertEqual(classify_log_line("Dec 10 x[1]: Permission denied"), "error")
        self.assertEqual(classify_log_line("Dec 10 x[1]: warning: low disk"), "warn")
        self.assertIsNone(classify_log_line("Dec 10 x[1]: started"))

    def test_accelerators_work_while_typing(self) -> None:
        accels = accelerators()
        self.assertEqual(accels["search"], ["<Ctrl>f"])
        self.assertEqual(accels["shortcuts"], ["F1", "<Ctrl>question"])
        self.assertEqual(accels["svc-toggle-active"], ["<Ctrl>Return"])
        self.assertNotIn("script-run-admin", accels)  # Shift+Enter belongs to the scripts list
        self.assertNotIn("script-run", accels)

    def test_plain_keys_depend_on_the_view(self) -> None:
        self.assertEqual(plain_key_action("slash", "scripts"), "search")
        self.assertEqual([plain_key_action("a", view) for view in ("services", "scripts")], ["pin", "script-add"])
        self.assertEqual([plain_key_action("j", view) for view in ("services", "scripts")], ["svc-logs", None])
        for key in ("F5", "Return", "Menu", "z"):  # an accelerator, keys of the lists, an unused key
            self.assertIsNone(plain_key_action(key, "services"), key)

    def test_accel_label(self) -> None:
        self.assertEqual(accel_label("f slash <Ctrl>f"), "F, /, Ctrl+F")
        self.assertEqual(accel_label("<Ctrl>Return"), "Ctrl+Enter")
        self.assertEqual(accel_label("Menu <Shift>F10"), "Menu, Shift+F10")


class MessageTests(TmpDirTest):
    def test_script_result_banner(self) -> None:
        self.assertEqual(script_result_banner(None, TERMINATED_NOTE), ("Script was terminated.", "warning"))
        self.assertEqual(script_result_banner(None, "sudo is not installed"),
                         ("Error: sudo is not installed", "error"))
        self.assertEqual(script_result_banner(0), ("Script finished (exit 0).", "info"))
        self.assertEqual(script_result_banner(3), ("Script exited with code 3.", "warning"))

    def test_script_result_status(self) -> None:
        self.assertEqual(script_result_status("b", None, TERMINATED_NOTE),
                         ("Script 'b' was terminated.", "warning"))
        self.assertEqual(script_result_status("b", None, "file not found"),
                         ("Error: script 'b': file not found", "error"))
        self.assertEqual(script_result_status("b", 0), ("Success: script 'b' finished (exit 0).", "success"))
        self.assertEqual(script_result_status("b", 130), ("Script 'b' exited with code 130.", "warning"))

    def test_service_action_messages(self) -> None:
        self.assertEqual(service_action_question("stop", "a<b", html.escape),
                         ("Stop “a<b”?", "Are you sure you want to stop the service <b>a&lt;b</b>?", "_Stop"))
        self.assertEqual(service_action_question("disable", "cron", html.escape)[1],
                         "Are you sure you want to disable start at boot for <b>cron</b>?")
        self.assertEqual(service_action_cancelled("stop", "cron"), "Action cancelled: 'stop' on 'cron'.")
        self.assertEqual(service_action_running("restart", "cron"), "Running systemctl restart cron…")
        result = service_action_result
        self.assertEqual(result("stop", "cron", ActionResult(True, ""), None),
                         ("Success: 'cron' stopped.", "success"))
        self.assertEqual(result("start", "cron", ActionResult(False, "authentication dismissed", True), None),
                         ("Action cancelled: 'start' on 'cron' (authentication dismissed).", "warning"))
        self.assertEqual(result("start", "cron", ActionResult(False, "why", True), None)[0],
                         "Action cancelled: 'start' on 'cron' (why).")
        self.assertEqual(result("start", "cron", ActionResult(False, "Unit not found."), None),
                         ("Error: Failed to start 'cron': Unit not found.", "error"))
        self.assertEqual(result("start", "cron", None, OSError("boom")),
                         ("Error: Failed to start 'cron': boom", "error"))

    def test_count_texts(self) -> None:
        self.assertEqual(services_count_text(120, 3), "120 services · 3 pinned")
        self.assertEqual(services_count_text(2, 1, "ssh"), "2 services · 1 pinned · filter “ssh”")
        self.assertEqual(scripts_count_text(1, 4, "back"), "1 of 4 scripts · filter “back”")
        self.assertEqual(scripts_count_text(4, 4), "4 of 4 scripts")

    def test_metric_texts(self) -> None:
        self.assertEqual(metric_texts(ServiceInfo("a", pid=7, cpu=1.25, mem_mb=2.0)), ("1.2 %", "2.0 MB", "7"))
        self.assertEqual(metric_texts(ServiceInfo("a", mem_mb=2.0)), ("–", "2.0 MB", "–"))  # no main process
        self.assertEqual(metric_texts(ServiceInfo("a", active="active")), ("", "", ""))

    def test_services_empty_text(self) -> None:
        self.assertEqual(services_empty_text("web")[0], "No Matching Services")
        self.assertEqual(services_empty_text("")[0], "No Services")  # not blamed on the search

    def test_scripts_empty_text(self) -> None:
        self.assertEqual(scripts_empty_text(3, Path("/s.conf"))[0], "No Matching Scripts")
        title, subtitle = scripts_empty_text(0, Path("/s.conf"))
        self.assertEqual(title, "No Scripts Yet")
        self.assertIn("/s.conf", subtitle)

    def test_script_edit_hints(self) -> None:
        store = ScriptStore(self.tmp / "scripts.conf", self.audit, self.tmp)
        existing = self.tmp / "b.sh"
        existing.write_text("")
        store.scripts = [Script("backup", str(existing))]
        esc = html.escape

        def hints(name, path, typed=None, original=None):
            return script_edit_hints(store, original, name, path, path if typed is None else typed, esc)

        self.assertEqual(hints("new", str(existing)), (True, []))
        self.assertEqual(hints("", str(existing)), (False, []))
        self.assertEqual(hints("a=b", str(existing)), (False, ["⚠ The name must not contain “=”."]))
        self.assertEqual(hints("backup", str(existing)),
                         (True, ["A script named “backup” exists — its path will be replaced."]))
        self.assertEqual(hints("backup", str(existing), original=store.scripts[0]), (True, []))
        self.assertEqual(hints("x", str(existing), typed="~/b.sh"),
                         (True, [f"Resolved to <tt>{esc(str(existing))}</tt>"]))
        missing = str(self.tmp / "<missing>.sh")
        self.assertEqual(hints("x", missing),
                         (True, [f"⚠ File does not exist: <tt>{esc(missing)}</tt>"]))
        self.assertEqual(hints("x", "/z\udce1loha.sh"),  # GTK cannot show such a path
                         (False, ["⚠ The path must be valid UTF-8."]))


class TerminalTextTests(unittest.TestCase):
    def feed(self, *chunks: str) -> tuple[list[str], str]:
        term = TerminalText()
        done: list[str] = []
        for chunk in chunks:
            done += term.feed(chunk)
        return done, term.line

    def test_lines_and_partial_line(self) -> None:
        self.assertEqual(self.feed("a\r\nb\n", "Password: "), (["a", "b"], "Password: "))

    def test_carriage_return_overwrites(self) -> None:
        self.assertEqual(self.feed("10%\r50%\r100%\n"), (["100%"], ""))
        self.assertEqual(self.feed("abcdef\rXY"), ([], "XYcdef"))

    def test_backspace_and_tab(self) -> None:
        self.assertEqual(self.feed("abc\b\b \b"), ([], "a c"))
        self.assertEqual(self.feed("a\tb"), ([], "a       b"))

    def test_escape_sequences_dropped_even_when_split(self) -> None:
        self.assertEqual(self.feed("\x1b[1;3", "1mred\x1b[0m ok\n"), (["red ok"], ""))
        self.assertEqual(self.feed("\x1b]0;title\x07x", "\x1b]2;t\x1b\\y"), ([], "xy"))
        self.assertEqual(self.feed("\x1b(Bz"), ([], "z"))

    def test_escape_always_starts_a_new_sequence(self) -> None:
        self.assertEqual(self.feed("\x1b\x1b[31mred"), ([], "red"))
        self.assertEqual(self.feed("\x1b[3\x1b[31mred"), ([], "red"))
        self.assertEqual(self.feed("\x1b]0;unfinished\x1b[31mred"), ([], "red"))

    def test_device_control_strings_dropped(self) -> None:
        self.assertEqual(self.feed("a\x1bP1$r0m\x1b\\b"), ([], "ab"))
        self.assertEqual(self.feed("a\x1bPtmux;\x1b\x1b]0;title\x07\x1b\\b"), ([], "ab"))  # one inside another

    def test_erase_line(self) -> None:
        self.assertEqual(self.feed("progress 10%\r\x1b[Kdone"), ([], "done"))
        self.assertEqual(self.feed("abcdef\x1b[3D\x1b[K"), ([], "abc"))

    def test_long_lines_are_broken(self) -> None:
        done, line = self.feed("x" * 10000)
        self.assertEqual("".join(done) + line, "x" * 10000)  # nothing is lost
        self.assertEqual([len(part) for part in done], [4096, 4096])
        self.assertEqual(self.feed("x" * 4096 + "\n"), (["x" * 4096], ""))  # no extra empty line
        for move in ("\x1b[999999999C", "\x1b[999999999G"):
            done, line = self.feed(move + "x")
            self.assertEqual((len(done), line), (1, "x"))
        self.assertEqual(len(self.feed("\t" * 10000)[1]), 4096)


if __name__ == "__main__":
    unittest.main()


class FakeRunner:
    """A run window: records what the shared logic asks of it."""

    def __init__(self, parent, script, on_finished, is_running, as_admin=False) -> None:
        self.script, self.as_admin, self.on_finished = script, as_admin, on_finished
        self.running = True  # starts on creation, like the real windows
        self.calls: list = ["start"]
        self.closed_callbacks: list = []

    def set_script(self, script, as_admin) -> None:
        self.script, self.as_admin = script, as_admin
        self.calls.append(("set_script", script.path, as_admin))

    def present(self) -> None:
        self.calls.append("present")

    def start(self) -> None:
        self.running = True
        self.calls.append("start")

    def connect_closed(self, callback) -> None:
        self.closed_callbacks.append(callback)

    def close(self) -> None:
        for callback in self.closed_callbacks:
            callback()


class FakeWindow(MainWindowLogic):
    """The toolkit side of a main window, reduced to what the shared logic uses."""

    markup_escape = staticmethod(html.escape)
    ScriptRunner = FakeRunner

    def __init__(self, tmp: Path, audit: AuditLog) -> None:
        options = parse_args(["--config", str(tmp / "services.conf"), "--log", str(audit.log_file)])
        self._init_logic(options, prefs.PrefsStore(tmp / "prefs.conf"))
        self.services.system = ["cron", "ssh"]
        self.services.info = {"cron": services.ServiceInfo("cron", active="active", unit="enabled")}
        self._initialized = True
        self.closed = False
        self.answer: bool | None = True  # how _confirm answers; None: leave the question open
        self.questions: list[tuple[str, str, str]] = []
        self.pending_answer = None
        self._refresher = mock.Mock()
        self.current_view = "services"
        self.svc_view = self.scr_view = object()
        self.selected = "cron"
        self.selected_script_name_value: str | None = None
        self.statuses: list[tuple[str, str]] = []
        self.calls: list = []
        self.enabled: dict[str, bool] = {}
        self.buttons: dict = {}
        self.TextViewer = mock.Mock()

    def selected_service(self):
        return self.selected

    def selected_script_name(self):
        return self.selected_script_name_value

    def set_status(self, text, kind="info", busy=False):
        self.statuses.append((text, kind))

    def _populate_services(self):
        self.calls.append("populate_services")

    def _populate_scripts(self, select=None):
        self.calls.append(("populate_scripts", select))

    def _select_service(self, name):
        self.calls.append(("select", name))

    def _show_counts(self, text):
        self.calls.append(text)

    def _show_refreshing(self, running):
        self.calls.append(("refreshing", running))

    def _run_auto_refresh(self, enabled):
        self.calls.append(("auto refresh", enabled))

    def _open_folder(self, folder):
        self.calls.append(("open", folder))

    def _focus_current_list(self):
        self.calls.append("focus")

    def _confirm(self, title, body, accept_label, on_accept, on_cancel=None):
        self.questions.append((title, body, accept_label))
        if self.answer is None:
            self.pending_answer = (on_accept, on_cancel)
            return
        callback = on_accept if self.answer else on_cancel
        if callback is not None:
            callback()

    def _is_closed(self):
        return self.closed

    def _refresh_service_rows(self):
        self.calls.append("rows")

    @staticmethod
    def _run_in_thread(work, done):
        try:
            result, error = work(), None
        except Exception as exc:  # noqa: BLE001
            result, error = None, exc
        done(result, error)

    def _edit_script(self, script):
        self.calls.append(("edit", script))

    def _defer(self, callback):
        self.calls.append(("defer", callback))

    def _set_action_enabled(self, key, enabled):
        self.enabled[key] = enabled

    def _show_service_buttons(self, buttons):
        self.buttons = buttons


class FakeLists(FakeWindow):
    """A FakeWindow with the real list logic; ``shown`` is what the toolkit would draw."""

    _populate_services = MainWindowLogic._populate_services
    _populate_scripts = MainWindowLogic._populate_scripts
    _select_service = MainWindowLogic._select_service

    def __init__(self, tmp: Path, audit: AuditLog) -> None:
        self.shown: dict = {}
        super().__init__(tmp, audit)
        self.services.system = ["cron", "ssh"]

    def _dim(self, text, alpha):
        return f"({text})"

    def _colored(self, text, color):
        return text

    def _set_service_rows(self, rows):
        self.shown["services"] = rows

    def _select_service_row(self, position):
        self.selected = self.shown["services"][position]

    def _set_script_rows(self, scripts):
        self.shown["scripts"] = [s.name for s in scripts]

    def _select_script_row(self, position):
        self.selected_script_name_value = self.shown["scripts"][position]

    def _show_page(self, view, page, title, subtitle, button):
        self.shown[f"{view} page"] = (page, title, button)

    def _show_service_details(self, name, description, badges, metrics):
        self.shown["details"] = (name, description, badges, metrics)

    def _show_script_details(self, text):
        self.shown["script"] = text


class ListLogicTests(TmpDirTest):
    def setUp(self) -> None:
        super().setUp()
        self.win = FakeLists(self.tmp, self.audit)

    def test_service_rows_and_selection(self) -> None:
        win = self.win
        win.selected = "ssh"
        win._populate_services()
        self.assertEqual((win.shown["services"], win.selected), (["cron", "ssh"], "ssh"))
        win.services.pinned = ["cron"]  # the names stay the same, but a divider is needed
        win._populate_services()
        self.assertEqual((win.shown["services"], win.selected), (["cron", None, "ssh"], "ssh"))
        del win.shown["services"]
        win._populate_services()
        self.assertNotIn("services", win.shown)  # nothing changed: the rows are only drawn again
        self.assertEqual(win.calls[-2:], ["rows", "2 services · 1 pinned"])
        win.query = "cron"
        win._populate_services()
        self.assertEqual((win.shown["services"], win.selected), (["cron"], "cron"))
        win.query = ""
        win.selected = None
        win._populate_services()
        self.assertEqual(win.selected, "cron")  # the first service, not the divider

    def test_services_page(self) -> None:
        win = self.win
        win._refresher.loaded = False
        win._populate_services()
        self.assertEqual(win.shown["services page"][0], "loading")
        win._refresher.loaded = True
        win._populate_services()
        self.assertEqual(win.shown["services page"][0], "list")
        win._apply_query("nothing")
        self.assertEqual(win.shown["services page"], ("empty", "No Matching Services", True))

    def test_service_details(self) -> None:
        win = self.win
        win.services.pinned = ["a&b"]
        win.services.info = {"a&b": ServiceInfo("a&b", "failed", "static", "A & B", pid=7, cpu=1.5, mem_mb=2.0)}
        win._select_service_row = lambda position: setattr(win, "selected", "a&b")
        win._populate_services()
        name, description, badges, metrics = win.shown["details"]
        self.assertEqual((name, description), ("<b>a&amp;b</b>(.service\u00a0\u00a0·\u00a0\u00a0pinned)", "A & B"))
        self.assertIn("● failed", badges)
        self.assertIn("static", badges)
        self.assertIn("(CPU) 1.5 %", metrics)
        win.services.info = {}
        win._on_service_selected()
        self.assertEqual(win.shown["details"][3], "(Not running)")
        win.selected = None
        win._on_service_selected()
        self.assertEqual(win.shown["details"], ("No service selected", "", "", ""))

    def test_scripts(self) -> None:
        win = self.win
        win._populate_scripts()
        self.assertEqual(win.shown["scripts page"], ("empty", "No Scripts Yet", True))
        self.assertEqual(win.shown["script"], "(No script selected)")
        for name in ("a", "b"):
            win.scripts.add_or_update(name, f"/{name}.sh")
        win._populate_scripts(select="b")
        self.assertEqual((win.shown["scripts page"][0], win.selected_script_name_value), ("list", "b"))
        self.assertIn("file not found", win.shown["script"])
        win._populate_scripts()  # keeps the selection
        self.assertEqual(win.selected_script_name_value, "b")
        win.query = "a.sh"
        win._populate_scripts()
        self.assertEqual((win.shown["scripts"], win.selected_script_name_value), (["a"], "a"))
        win.query = "nothing"
        win._populate_scripts()
        self.assertEqual(win.shown["scripts page"], ("empty", "No Matching Scripts", False))


class WindowLogicTests(TmpDirTest):
    def setUp(self) -> None:
        super().setUp()
        self.win = FakeWindow(self.tmp, self.audit)

    def test_service_buttons(self) -> None:
        on = services.ServiceInfo("a", active="active", unit="enabled")
        self.assertEqual(service_buttons(on, True),
                         {"svc-toggle-active": ("_Stop", "media-playback-stop"),
                          "svc-toggle-enabled": ("_Disable", "process-stop"), "svc-pin": ("Un_pin", None)})
        off = services.ServiceInfo("a")
        self.assertEqual(service_buttons(off, False),
                         {"svc-toggle-active": ("_Start", "media-playback-start"),
                          "svc-toggle-enabled": ("_Enable", "object-select"), "svc-pin": ("_Pin", None)})

    def test_update_actions(self) -> None:
        win = self.win
        win.busy["cron"] = "restart"
        win._update_actions()
        self.assertFalse(win.enabled["svc-restart"])  # an action is running on it
        self.assertTrue(win.enabled["svc-logs"])
        self.assertFalse(win.enabled["script-run"])
        self.assertEqual(win.buttons["svc-toggle-active"][0], "_Stop")
        win.busy.clear()
        win.selected = None
        win.scripts.scripts = [Script("b", "/b.sh")]
        win.selected_script_name_value = "b"
        win.buttons = {}
        win._update_actions()
        self.assertFalse(win.enabled["svc-restart"])
        self.assertFalse(win.enabled["svc-pin"])
        self.assertTrue(win.enabled["script-remove"])
        self.assertEqual(win.buttons, {})  # no service: labels stay as they are

    def test_static_services_cannot_be_enabled(self) -> None:
        self.win.services.info["cron"].unit = "static"
        self.win._update_actions()
        self.assertFalse(self.win.enabled["svc-toggle-enabled"])
        self.assertTrue(self.win.enabled["svc-restart"])

    def test_uninstalled_services_can_only_be_stopped(self) -> None:
        info = self.win.services.info["cron"]
        info.unit, info.active = "not-found", "inactive"
        self.win._update_actions()
        for key in ("svc-toggle-active", "svc-restart", "svc-toggle-enabled"):
            self.assertFalse(self.win.enabled[key], key)
        self.assertTrue(self.win.enabled["svc-pin"])
        info.active = "active"  # uninstalled, but its processes still run
        self.win._update_actions()
        self.assertTrue(self.win.enabled["svc-toggle-active"])
        self.assertFalse(self.win.enabled["svc-restart"])

    def test_service_actions_are_off_in_the_scripts_view(self) -> None:
        win = self.win
        win.current_view = "scripts"  # a service stays selected in the hidden list
        win._on_view_switched()
        self.assertFalse(win.enabled["svc-restart"])
        self.assertFalse(win.enabled["svc-status"])
        win.current_view = "services"
        win._on_view_switched()
        self.assertTrue(win.enabled["svc-restart"])

    def test_update_actions_while_building(self) -> None:
        win = self.win
        win.svc_view = win.scr_view = None
        win._update_actions()  # must not ask the views
        self.assertFalse(any(win.enabled.values()))

    def test_toggles_pick_the_action(self) -> None:
        with mock.patch.object(self.win, "on_svc_action") as action:
            self.win.on_svc_toggle_active()
            self.win.on_svc_toggle_enabled()
            self.win.selected = "ssh"  # no metadata: inactive, disabled
            self.win.on_svc_toggle_active()
            self.win.on_svc_toggle_enabled()
        self.assertEqual([c.args[0] for c in action.call_args_list], ["stop", "disable", "start", "enable"])

    def test_service_action_without_question(self) -> None:
        win = self.win
        with mock.patch.object(win.services, "execute", return_value=ActionResult(True, "")) as execute:
            win.on_svc_action("restart")
        execute.assert_called_once_with("cron", "restart")
        self.assertEqual(win.questions, [])
        self.assertEqual(win.statuses, [("Running systemctl restart cron…", "info"),
                                        ("Success: 'cron' restarted.", "success")])
        self.assertIn("rows", win.calls)
        self.assertEqual(win.busy, {})
        win._refresher.request.assert_called_once()

    def test_service_action_asks_first(self) -> None:
        win = self.win
        win.answer = False
        with mock.patch.object(win.services, "execute") as execute:
            win.on_svc_action("stop")
            execute.assert_not_called()
            self.assertEqual(win.questions[0][0], "Stop “cron”?")
            self.assertEqual(win.statuses, [("Action cancelled: 'stop' on 'cron'.", "info")])
            win.answer = True
            execute.return_value = ActionResult(False, "boom")
            win.on_svc_action("disable")
            execute.assert_called_once_with("cron", "disable")
        self.assertEqual(win.statuses[-1], ("Error: Failed to disable 'cron': boom", "error"))

    def test_service_action_ignored_while_busy_and_after_close(self) -> None:
        win = self.win
        win.busy["cron"] = "restart"
        with mock.patch.object(win.services, "execute") as execute:
            win.on_svc_action("restart")
            execute.assert_not_called()
            win.busy.clear()
            execute.side_effect = lambda *_a: (setattr(win, "closed", True), ActionResult(True, ""))[1]
            win.on_svc_action("restart")
        self.assertEqual(win.statuses, [("Running systemctl restart cron…", "info")])  # no result shown
        win._refresher.request.assert_not_called()
        self.assertEqual(win.busy, {})

    def test_action_unfinished_at_close_is_logged(self) -> None:
        self.win._run_in_thread = lambda work, done: None  # systemctl does not return
        self.win.on_svc_action("restart")
        self.win._log_unfinished_actions()
        self.assertEqual(len(self.log_lines()), 1)
        self.assertIn('ACTION="restart" TARGET="cron" RESULT="UNKNOWN"', self.log_lines()[0])

    def test_clear_config(self) -> None:
        win = self.win
        win.paths.config_file.write_text("cron\n")
        win.services.load_pinned()
        win.audit.log("x", "y", "z")
        win.answer = False
        win.on_clear_config()
        self.assertEqual(win.statuses[-1], ("Clear cancelled by user.", "info"))
        self.assertTrue(win.paths.config_file.exists())
        title, body, accept = win.questions[0]
        self.assertEqual((title, accept), ("Delete config and log files?", "_Delete"))
        self.assertIn(f"<tt>{html.escape(str(win.paths.log_file))}</tt>", body)
        win.answer = True
        win.on_clear_config()
        self.assertFalse(win.paths.config_file.exists())
        self.assertEqual(win.services.pinned, [])
        self.assertIn("populate_services", win.calls)
        self.assertEqual(win.statuses[-1], ("Config and log files deleted. Defaults re-initialized.", "success"))
        self.assertEqual(len(self.log_lines()), 1)  # the old entries are gone
        self.assertIn('ACTION="CLEAR"', self.log_lines()[-1])

    def test_clear_config_reports_what_could_not_be_deleted(self) -> None:
        win = self.win
        win.paths.config_file.mkdir()  # cannot be unlinked, not even by root
        win.scripts.config_file.write_text("a=/a.sh\n")
        win.on_clear_config()
        self.assertFalse(win.scripts.config_file.exists())  # the others are still deleted
        text, kind = win.statuses[-1]
        self.assertEqual(kind, "error")
        self.assertIn(str(win.paths.config_file), text)
        self.assertIn('RESULT="FAILURE"', self.log_lines()[-1])

    def test_clear_config_without_log_lists_no_log(self) -> None:
        self.win.options = parse_args(["--config", str(self.tmp / "services.conf"), "--no-log"])
        self.win.answer = False
        self.win.on_clear_config()
        self.assertNotIn(str(self.win.paths.log_file), self.win.questions[0][1])

    def test_remove_script(self) -> None:
        win = self.win
        win._save_edited_script(None, ("b", "/b&c.sh"))
        win.selected_script_name_value = "b"
        win.answer = False
        win.on_script_remove()
        self.assertEqual(len(win.scripts.scripts), 1)
        self.assertIn("<tt>/b&amp;c.sh</tt>", win.questions[0][1])
        win.answer = True
        win.on_script_remove()
        self.assertEqual(win.scripts.scripts, [])
        self.assertEqual(win.statuses[-1], ("Removed script 'b' from config.", "info"))

    def test_confirm_close(self) -> None:
        win = self.win
        confirmed = mock.Mock()
        win.confirm_close(confirmed)  # nothing running: no question
        confirmed.assert_called_once_with()
        self.assertEqual(win.questions, [])
        runner = mock.Mock(running=True, script=Script("a<b", "/a.sh"))
        win._run_dialogs = {"a<b": runner}
        win.answer = None
        confirmed.reset_mock()
        win.confirm_close(confirmed)
        win.confirm_close(confirmed)  # already asking: no second question
        self.assertEqual(len(win.questions), 1)
        self.assertEqual(win.questions[0][1], "Quitting terminates <b>a&lt;b</b>.")
        on_accept, on_cancel = win.pending_answer
        on_cancel()  # keep running
        runner.terminate.assert_not_called()
        confirmed.assert_not_called()
        win.confirm_close(confirmed)  # asks again
        self.assertEqual(len(win.questions), 2)
        win.pending_answer[0]()  # stop and quit
        runner.terminate.assert_called_once_with()
        confirmed.assert_called_once_with()
        win.answer = None
        win.confirm_close(confirmed, restarting=True)
        self.assertEqual(win.questions[-1][1:], ("Restarting terminates <b>a&lt;b</b>.", "_Stop and Restart"))

    def test_pin_toggle(self) -> None:
        win = self.win
        win.on_svc_pin_toggle()
        self.assertEqual(win.services.pinned, ["cron"])
        self.assertEqual(win.statuses[-1], ("'cron' pinned to top.", "success"))
        self.assertEqual(win.calls, ["populate_services", ("select", "cron")])
        win.on_svc_pin_toggle()
        self.assertEqual(win.services.pinned, [])
        self.assertEqual(win.statuses[-1], ("'cron' unpinned.", "info"))

    def test_pin_and_unpin_keys(self) -> None:
        win = self.win
        win._unpin_selected()
        self.assertEqual(win.statuses[-1], ("'cron' is not pinned.", "info"))
        win._pin_selected()
        win._pin_selected()
        self.assertEqual(win.statuses[-1], ("'cron' is already pinned.", "info"))
        win.selected = None
        win._unpin_selected()
        self.assertEqual(win.services.pinned, ["cron"])

    def test_auto_refresh_tick(self) -> None:
        win = self.win
        win._refresher.running = True
        self.assertTrue(win._auto_refresh_tick())  # keeps the GTK timer going
        win._refresher.running = False
        win.current_view = "scripts"
        win._auto_refresh_tick()
        win._refresher.request.assert_not_called()
        win.current_view = "services"
        win._auto_refresh_tick()
        win._refresher.request.assert_called_once()

    def test_auto_refresh_setting(self) -> None:
        win = self.win
        win._set_auto_refresh(True)
        self.assertEqual(win.calls, [("auto refresh", True)])
        self.assertEqual(win.statuses[-1], ("Auto-refresh every 5 s enabled.", "info"))
        self.assertTrue(prefs.load_prefs(win.settings.path).auto_refresh)
        win._set_auto_refresh(False, save=False)  # as at the start
        self.assertEqual(len(win.statuses), 1)
        self.assertTrue(win.settings.prefs.auto_refresh)

    def test_open_config_folder(self) -> None:
        win = self.win
        win.on_open_config_dir()
        self.assertEqual(win.calls, [("open", self.tmp)])
        with mock.patch.object(fsutil, "ensure_dir", side_effect=PermissionError("denied")):
            win.on_open_config_dir()
        self.assertEqual(win.statuses, [(f"Error: cannot open {self.tmp}: denied", "error")])
        self.assertEqual(len(win.calls), 1)

    def test_counts(self) -> None:
        win = self.win
        win._visible_services = (["ssh"], ["cron"])
        win.scripts.scripts = [Script("a", "/a.sh"), Script("b", "/b.sh")]
        win._update_counts()
        win.query, win.current_view = "b.sh", "scripts"
        win._update_counts()
        self.assertEqual(win.calls, ["2 services · 1 pinned", "1 of 2 scripts · filter “b.sh”"])

    def test_loading_at_the_start(self) -> None:
        win = self.win
        win._initialized = False
        win._start("Qt is missing")
        self.assertTrue(win._initialized)
        self.assertEqual(win.statuses, [("Loading services…", "info")])
        reload_units, then = win._refresher.request.call_args.args
        self.assertTrue(reload_units)
        then()
        self.assertEqual(win.statuses[-1], ("Qt is missing", "warning"))

    def test_pin_save_error(self) -> None:
        with mock.patch.object(fsutil, "write_text", side_effect=PermissionError("denied")):
            self.win.on_svc_pin_toggle()
        text, kind = self.win.statuses[-1]
        self.assertEqual(kind, "error")
        self.assertIn("cannot save", text)
        self.assertEqual(self.win.calls, [])

    def test_save_edited_script(self) -> None:
        win = self.win
        win._save_edited_script(None, None)
        self.assertEqual(win.statuses[-1], ("Add script cancelled.", "info"))
        win._save_edited_script(None, ("b", "/b.sh"))
        self.assertEqual(win.statuses[-1], ("Added script 'b' to config.", "success"))
        win._save_edited_script(Script("b", "/b.sh"), ("c", "/c.sh"))
        self.assertEqual(win.statuses[-1], ("Updated script 'c' in config.", "success"))
        self.assertEqual([(s.name, s.path) for s in win.scripts.scripts], [("c", "/c.sh")])
        self.assertEqual(win.calls, [("populate_scripts", "b"), ("populate_scripts", "c")])
        win._save_edited_script(Script("c", "/c.sh"), None)
        self.assertEqual(win.statuses[-1], ("Edit script cancelled.", "info"))

    def test_view_switch_and_refresh(self) -> None:
        win = self.win
        win._on_view_switched()
        win._refresher.request.assert_called_once()
        self.assertEqual(win.statuses[-1], ("Refreshing systemd cache…", "info"))
        self.assertEqual(win.calls[0], "0 services · 0 pinned")
        self.assertEqual(win.calls[1], ("defer", win._focus_current_list))
        win.on_refresh()
        self.assertTrue(win._refresher.request.call_args.args[0])  # finds new services too
        win.current_view = "scripts"
        win.on_refresh()
        self.assertEqual(win.statuses[-1], ("Scripts configuration refreshed.", "info"))
        win._initialized = False
        win.calls.clear()
        win._on_view_switched()  # ignored while the window is built
        self.assertEqual(win.calls, [])

    def test_late_refresh_does_not_describe_the_view_that_was_left(self) -> None:
        win = self.win
        win._on_view_switched()  # to Services; the refresh is still running
        refresh_done = win._refresher.request.call_args.args[1]
        win.current_view = "scripts"
        win._on_view_switched()
        refresh_done()
        self.assertEqual(win.statuses[-1][0], "Scripts view active.")
        win.current_view = "services"
        refresh_done()
        self.assertEqual(win.statuses[-1][0], "Services view active. Systemd cache refreshed.")

    def test_apply_query_repopulates_once(self) -> None:
        self.win._apply_query("ssh")
        self.win._apply_query("ssh")
        self.assertEqual(self.win.calls, ["populate_services", ("populate_scripts", None)])

    def test_viewers_open_with_the_toolkit_dialog(self) -> None:
        self.win.on_svc_logs()
        args, kwargs = self.win.TextViewer.call_args
        self.assertEqual(args[1:3], ("Journal: cron", "journalctl -u cron"))
        self.assertTrue(kwargs["scroll_to_end"])
        self.win.on_svc_status()
        self.assertEqual(self.win.TextViewer.call_args.args[1], "Status: cron")

    def test_running_scripts(self) -> None:
        running = mock.Mock(running=True, script=Script("a", "/a.sh"))
        done = mock.Mock(running=False, script=Script("b", "/b.sh"))
        self.win._run_dialogs = {"a": running, "b": done}
        self.assertEqual(self.win.running_scripts(), [running])
        self.assertTrue(self.win.is_script_running("/a.sh"))
        self.assertFalse(self.win.is_script_running("/b.sh"))

    def test_run_script_opens_and_reuses_its_window(self) -> None:
        win = self.win
        win.scripts.scripts = [Script("b", "/b.sh")]
        win.selected_script_name_value = "b"
        win.on_script_run()
        runner = win._run_dialogs["b"]
        self.assertIsInstance(runner, FakeRunner)
        self.assertEqual(win.statuses[-1], ("Running script 'b'…", "info"))
        self.assertIsNot(runner.script, win.scripts.scripts[0])  # a copy of the entry
        win.on_script_run()  # still running: only brought to the front
        self.assertEqual(runner.calls, ["start", "present"])
        self.assertEqual(win.statuses[-1], ("Script 'b' is already running.", "warning"))
        runner.running = False
        win.scripts.scripts[0].path = "/moved.sh"
        win.on_script_run(as_admin=True)  # finished: the same window runs it again
        self.assertIs(win._run_dialogs["b"], runner)
        self.assertEqual(runner.calls[2:], [("set_script", "/moved.sh", True), "present", "start"])
        self.assertEqual(win.statuses[-1], ("Running script 'b' as root (sudo)…", "info"))

    def test_same_file_under_another_name_is_not_started_twice(self) -> None:
        win = self.win
        win.scripts.scripts = [Script("b", "/same.sh"), Script("c", "/same.sh")]
        win.selected_script_name_value = "b"
        win.on_script_run()
        win.selected_script_name_value = "c"
        win.on_script_run()
        self.assertEqual(list(win._run_dialogs), ["b"])
        self.assertEqual(win._run_dialogs["b"].calls, ["start", "present"])

    def test_entry_edited_while_running_keeps_its_window(self) -> None:
        win = self.win
        win._save_edited_script(None, ("b", "/old.sh"))
        win.selected_script_name_value = "b"
        win.on_script_run()
        runner = win._run_dialogs["b"]
        win._save_edited_script(Script("b", "/old.sh"), ("b", "/new.sh"))
        win.on_script_run()
        self.assertEqual(runner.script.path, "/old.sh")  # what it is really running
        self.assertTrue(win.is_script_running("/old.sh"))
        self.assertEqual(win.statuses[-1], ("Script 'b' is already running.", "warning"))
        runner.running = False
        win.on_script_run()
        self.assertEqual(runner.script.path, "/new.sh")

    def test_closed_run_window_is_forgotten(self) -> None:
        win = self.win
        win.scripts.scripts = [Script("b", "/b.sh")]
        win.selected_script_name_value = "b"
        win.on_script_run()
        old = win._run_dialogs["b"]
        win._run_dialogs["b"] = newer = FakeRunner(win, Script("b", "/b.sh"), None, None)
        old.close()  # an older window of the same entry must not drop the newer one
        self.assertIs(win._run_dialogs["b"], newer)
        win._run_dialogs["b"] = old
        old.close()
        self.assertNotIn("b", win._run_dialogs)

    def test_script_finished(self) -> None:
        win = self.win
        win._on_script_finished(Script("b", "/b.sh"), 0, "", as_admin=True)
        self.assertEqual(win.statuses[-1], ("Success: script 'b' finished (exit 0).", "success"))
        self.assertIn('DETAILS="exit code 0 (as root via sudo)"', self.log_lines()[-1])
        win.closed = True
        win._on_script_finished(Script("b", "/b.sh"), None, TERMINATED_NOTE)
        self.assertEqual(len(win.statuses), 1)  # not reported any more, but still logged
        self.assertIn('DETAILS="terminated by user"', self.log_lines()[-1])
