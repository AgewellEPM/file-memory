"""Process ownership and PID-reuse guards for LIST's explicit tester reset."""

import contextlib
import io
import json
from pathlib import Path
import signal
import subprocess
import unittest
from unittest import mock

import file_memory_isolated_reset as reset


HOME = Path("/fixture/luke")


def process(pid, parent, command, uid=501, started="Fri Nov 6 12:00:00 2026"):
    return reset.ProcessIdentity(pid, parent, uid, started, "S", command)


def gateway(pid, parent=1, **kwargs):
    return process(pid, parent, "/opt/homebrew/bin/node %s/tinky-vision-mcp/src/isolated-system.mjs" % HOME, **kwargs)


class IsolatedResetTests(unittest.TestCase):
    def setUp(self):
        self.patches = [mock.patch.object(reset.Path, "home", return_value=HOME),
                        mock.patch.object(reset.os, "getuid", return_value=501),
                        mock.patch.object(reset.time, "sleep")]
        for patch in self.patches:
            patch.start()
            self.addCleanup(patch.stop)

    def fixture(self):
        return {p.pid: p for p in [
            gateway(100),
            process(101, 100, str(HOME / ".local/bin/isolated-mcp")),
            process(102, 100, "/opt/homebrew/bin/node %s/tinky-vision-mcp/src/server.mjs" % HOME),
            gateway(200, parent=77),
            process(201, 200, str(HOME / ".local/bin/isolated-mcp")),
            process(300, 1, str(HOME / ".local/bin/isolated-mcp") + " --workspace-host"),
            process(301, 1, str(HOME / ".local/bin/isolated-mcp") + " --workspace-viewer"),
            process(400, 1, str(HOME / ".local/bin/isolated-mcp")),
            gateway(500, uid=502),
            process(600, 1, "/opt/homebrew/bin/node /other/isolated-system.mjs"),
            process(700, 100, "/usr/bin/some-other-app"),
        ]}

    def test_only_abandoned_gateway_and_known_children_are_cleared(self):
        live = self.fixture()
        def snapshot(pid=None):
            return {pid: live[pid]} if pid in live else (dict(live) if pid is None else {})
        def terminate(pid, number):
            self.assertEqual((pid, number), (100, signal.SIGTERM))
            for target in (100, 101, 102):
                live.pop(target)
        with mock.patch.object(reset, "_snapshot", side_effect=snapshot), \
                mock.patch.object(reset.os, "kill", side_effect=terminate) as kill:
            report = reset.reset_isolated_tester()
        self.assertTrue(report["ok"])
        self.assertEqual(report["stopped_processes"], 3)
        self.assertEqual(report["active_connections_preserved"], 1)
        self.assertEqual(set(live), {200, 201, 300, 301, 400, 500, 600, 700})
        kill.assert_called_once_with(100, signal.SIGTERM)

    def test_dry_run_never_signals(self):
        with mock.patch.object(reset, "_snapshot", return_value=self.fixture()), \
                mock.patch.object(reset.os, "kill") as kill:
            report = reset.reset_isolated_tester(dry_run=True)
        self.assertEqual((report["abandoned_connections"], report["candidate_processes"]), (1, 3))
        self.assertEqual(report["stopped_processes"], 0)
        kill.assert_not_called()

    def test_reused_pid_or_changed_owner_parent_command_is_not_killed(self):
        for replacement in [gateway(100, started="a new launch"), gateway(100, uid=502),
                            gateway(100, parent=77), process(100, 1, "/bin/user-app")]:
            with self.subTest(replacement=replacement):
                first = True
                def snapshot(pid=None):
                    nonlocal first
                    current = gateway(100) if first else replacement
                    first = False
                    return {100: current}
                with mock.patch.object(reset, "_snapshot", side_effect=snapshot), \
                        mock.patch.object(reset.os, "kill") as kill:
                    report = reset.reset_isolated_tester()
                kill.assert_not_called()
                self.assertEqual(report["skipped_pids"], [100])
                self.assertEqual(report["stopped_processes"], 0)
                self.assertFalse(report["ok"])

    def test_stubborn_owned_backend_is_rechecked_after_reparenting_then_killed(self):
        child = process(101, 100, str(HOME / ".local/bin/isolated-mcp"))
        live = {100: gateway(100), 101: child}
        def snapshot(pid=None):
            return {pid: live[pid]} if pid in live else (dict(live) if pid is None else {})
        def terminate(pid, number):
            if pid == 100:
                live.pop(100)
                live[101] = process(101, 1, child.command)
            elif number == signal.SIGKILL:
                live.pop(pid)
        with mock.patch.object(reset, "_snapshot", side_effect=snapshot), \
                mock.patch.object(reset.os, "kill", side_effect=terminate) as kill, \
                mock.patch.object(reset.time, "monotonic", side_effect=range(100)):
            report = reset.reset_isolated_tester()
        self.assertTrue(report["ok"])
        self.assertEqual(report["stopped_processes"], 2)
        self.assertIn(mock.call(101, signal.SIGKILL), kill.call_args_list)

    def test_permission_failures_report_remaining_processes(self):
        with mock.patch.object(reset, "_snapshot", return_value={100: gateway(100)}), \
                mock.patch.object(reset.os, "kill", side_effect=PermissionError("denied")), \
                mock.patch.object(reset.time, "monotonic", side_effect=range(100)):
            report = reset.reset_isolated_tester()
        self.assertFalse(report["ok"])
        self.assertEqual(report["remaining_pids"], [100])
        self.assertEqual(report["stopped_processes"], 0)
        self.assertTrue(report["errors"])

    def test_snapshot_parses_start_identity_and_ignores_zombies(self):
        output = "100 1 501 Fri Nov 6 12:00:00 2026 S /opt/homebrew/bin/node /example\n" \
            "101 1 501 Fri Nov 6 12:00:00 2026 Z /example\n"
        with mock.patch.object(reset.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, output, "")):
            snapshot = reset._snapshot()
        self.assertEqual(list(snapshot), [100])
        self.assertEqual(snapshot[100].started, "Fri Nov 6 12:00:00 2026")
        self.assertEqual(snapshot[100].command, "/opt/homebrew/bin/node /example")

    def test_unknown_flags_and_similar_script_names_are_not_gateways(self):
        for suffix in [" --workspace-host", ".backup", " --other-flag"]:
            original = gateway(100)
            changed = process(100, 1, original.command + suffix)
            self.assertIsNone(reset._role(changed, HOME))

    def test_cli_dispatches_without_touching_the_database(self):
        from file_memory_cli_parser import build_parser
        args = build_parser().parse_args(["reset-isolated-tester", "--dry-run", "--json"])
        output = io.StringIO()
        with mock.patch.object(reset, "reset_isolated_tester", return_value={"ok": True}) as run, \
                contextlib.redirect_stdout(output):
            args.func(args)
        self.assertEqual(json.loads(output.getvalue()), {"ok": True})
        run.assert_called_once_with(dry_run=True)
