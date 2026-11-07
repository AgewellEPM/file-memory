"""The automatic limit applies to abandoned footprint, never active work."""

import ctypes
import errno
import io
import json
import unittest
from unittest import mock

from pathlib import Path
import file_memory_isolated_status as status
import file_memory_isolated_reset as reset


class IsolatedStatusTests(unittest.TestCase):
    def fixture(self, abandoned=True):
        home = Path("/fixture/luke")
        def process(pid, parent, command):
            return reset.ProcessIdentity(pid, parent, 501, "birth", "S", command)
        return home, {p.pid: p for p in [
            process(100, 1 if abandoned else 70, "/opt/homebrew/bin/node %s/tinky-vision-mcp/src/isolated-system.mjs" % home),
            process(101, 100, str(home / ".local/bin/isolated-mcp")),
            process(102, 100, "/opt/homebrew/bin/node %s/tinky-vision-mcp/src/server.mjs" % home),
            process(300, 1, str(home / ".local/bin/isolated-mcp") + " --workspace-host"),
        ]}

    def measure(self, sizes, abandoned=True):
        home, processes = self.fixture(abandoned)
        def footprint(pid):
            result = sizes[pid]
            if isinstance(result, Exception):
                raise result
            return result
        with mock.patch.object(status.Path, "home", return_value=home), \
                mock.patch.object(status.os, "getuid", return_value=501), \
                mock.patch.object(status, "_snapshot", return_value=processes), \
                mock.patch.object(status, "_physical_footprint", side_effect=footprint) as reader:
            result = status.isolated_tester_status()
        self.assertEqual(reader.call_count, 3, "workspace owner is excluded")
        return result

    def test_full_abandoned_footprint_triggers_at_exact_limit(self):
        result = self.measure({100: status.RESET_LIMIT_BYTES - 2, 101: 1, 102: 1})
        self.assertEqual(result["fill_fraction"], 1)
        self.assertTrue(result["reset_recommended"])

    def test_below_limit_never_triggers(self):
        result = self.measure({100: status.RESET_LIMIT_BYTES - 3, 101: 1, 102: 1})
        self.assertLess(result["fill_fraction"], 1)
        self.assertFalse(result["reset_recommended"])

    def test_large_active_clients_never_fill_the_reclaimable_meter(self):
        result = self.measure({100: 8 * status.RESET_LIMIT_BYTES, 101: 1, 102: 1}, abandoned=False)
        self.assertEqual(result["fill_fraction"], 0)
        self.assertEqual(result["active_connections"], 1)
        self.assertFalse(result["reset_recommended"])

    def test_partial_or_denied_memory_read_never_authorizes_automatic_reset(self):
        result = self.measure({100: 2 * status.RESET_LIMIT_BYTES,
                               101: PermissionError(errno.EPERM, "denied"), 102: 1})
        self.assertFalse(result["ok"])
        self.assertFalse(result["reset_recommended"])

    def test_naturally_exited_process_does_not_make_status_an_error(self):
        result = self.measure({100: 1, 101: OSError(errno.ESRCH, "gone"), 102: 1})
        self.assertTrue(result["ok"])
        self.assertEqual(result["abandoned_memory_bytes"], 2)

    def test_mac_resource_struct_matches_sdk_v0_layout(self):
        self.assertEqual(ctypes.sizeof(status.RusageInfoV0), 96)
        self.assertEqual(status.RusageInfoV0.ri_phys_footprint.offset, 72)

    def test_automatic_reset_rechecks_measurement_before_signaling(self):
        from file_memory_cli_parser import build_parser
        args = build_parser().parse_args(["reset-isolated-tester", "--automatic", "--json"])
        output = io.StringIO()
        with mock.patch.object(status, "isolated_tester_status", return_value={"reset_recommended": False}), \
                mock.patch.object(reset, "reset_isolated_tester") as run, \
                mock.patch("sys.stdout", output):
            args.func(args)
        run.assert_not_called()
        self.assertTrue(json.loads(output.getvalue())["automatic_skipped"])

    def test_full_meter_routes_through_the_existing_guarded_reset(self):
        from file_memory_cli_parser import build_parser
        args = build_parser().parse_args(["reset-isolated-tester", "--automatic", "--json"])
        with mock.patch.object(status, "isolated_tester_status", return_value={"reset_recommended": True}), \
                mock.patch.object(reset, "reset_isolated_tester", return_value={"ok": True}) as run, \
                mock.patch("sys.stdout", io.StringIO()):
            args.func(args)
        run.assert_called_once_with(dry_run=False)
