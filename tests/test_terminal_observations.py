"""Model-free fixtures for opt-in producer metadata; no live enrollment occurs."""
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import stat
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import file_memory_terminal_observations as terminal


class TerminalObservationsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name).resolve()
        self.home = self.root / "home"
        self.home.mkdir()
        self.project = self.root / "project"
        self.project.mkdir()
        self.executable = self.root / "fixture-producer"
        self.executable.write_bytes(b"This is an executable identity fixture; it is never launched.\n")
        self.executable.chmod(0o700)
        self.now = datetime(2026, 9, 9, 12, 0, tzinfo=timezone.utc)
        self.mono = 1000000000000
        self.boot = "51eab6db-7094-4122-9484-b17f6a420c39"
        self.pid = os.getpid()
        self.process = {"process_id": self.pid, "parent_process_id": os.getppid(), "user_id": os.geteuid(),
                        "process_start_unix_microseconds": str(int((self.now - timedelta(minutes=1)).timestamp() * 1000000)),
                        "executable_path": str(self.executable)}
        self.processes = {self.pid: self.process}
        self.patches = [patch.object(terminal, "_kernel_process", side_effect=self.probe),
                        patch.object(terminal, "_boot_id", side_effect=lambda: self.boot),
                        patch.object(terminal, "_host_monotonic_ns", side_effect=lambda: self.mono),
                        patch("subprocess.Popen", side_effect=AssertionError("No processes may be launched")),
                        patch("sqlite3.connect", side_effect=AssertionError("No catalog or database use"))]
        for item in self.patches:
            item.start()
        self.addCleanup(self.temp.cleanup)
        for item in self.patches:
            self.addCleanup(item.stop)

    def probe(self, pid):
        row = self.processes.get(pid)
        return dict(row) if row is not None else None

    @property
    def index(self):
        return self.home / terminal._REGISTRY / terminal._INDEX

    def register(self, **changes):
        args = dict(provider="shell", session_id="fixture-session", privacy="metadata", ttl_seconds=900,
                    home=self.home, now=self.now)
        args.update(changes)
        return terminal.register_terminal(self.project, **args)

    def beat(self, identity, **changes):
        args = dict(home=self.home, now=self.now)
        args.update(changes)
        return terminal.heartbeat_terminal(identity, **args)

    def status(self):
        return terminal.terminal_observation_status(self.project, home=self.home, now=self.now)

    def advance(self, seconds=1):
        self.now += timedelta(seconds=seconds)
        self.mono += int(seconds * 1000000000)

    def activate(self):
        identity = self.register()["enrollment_id"]
        self.advance()
        self.beat(identity)
        return identity

    def change_record(self, callback):
        value = json.loads(self.index.read_text())
        callback(value["enrollments"][0])
        self.index.write_text(json.dumps(value))

    def test_absent_registry_is_read_only_and_never_discovers_saved_transcripts(self):
        logs = self.home / ".claude/projects/arbitrary-session.jsonl"
        logs.parent.mkdir(parents=True)
        logs.write_text('{"message":"PRIVATE TRANSCRIPT SECRET"}\n')
        before = sorted(str(path) for path in self.root.rglob("*"))
        with patch.object(terminal, "_kernel_process", side_effect=AssertionError("No enrollment, no PID probe")):
            result = self.status()
        self.assertEqual(result["sessions"], [])
        self.assertEqual(result["state"], "not_enrolled")
        self.assertFalse(result["coverage"]["unknown_coverage_is_inactivity"])
        self.assertFalse(result["transcript_read"])
        self.assertEqual(before, sorted(str(path) for path in self.root.rglob("*")))
        self.assertNotIn("PRIVATE", json.dumps(result))

    def test_registration_is_host_minted_private_pending_and_declarations_are_not_authority(self):
        result = self.register()
        self.assertEqual(str(uuid.UUID(result["enrollment_id"])), result["enrollment_id"])
        self.assertEqual(result["state"], "pending_heartbeat")
        self.assertEqual(result["heartbeat_sequence"], 0)
        self.assertIsNone(result["heartbeat_at"])
        self.assertEqual(result["declaration_authority"], "caller_declared")
        self.assertEqual(result["process"]["user_id"], os.geteuid())
        self.assertEqual(result["process"]["executable_identity"]["sha256"],
                         terminal.hashlib.sha256(self.executable.read_bytes()).hexdigest())
        for key in ("live", "executable", "worker_owned", "task_running", "verified_completion", "transcript_read"):
            self.assertFalse(result[key], key)
        self.assertEqual(stat.S_IMODE(self.index.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(self.index.parent.stat().st_mode), 0o700)
        self.assertEqual(self.status()["sessions"][0]["state"], "pending_heartbeat")

    def test_separate_heartbeat_confirms_only_producer_liveness_and_status_does_not_refresh_it(self):
        self.activate()
        before = self.index.read_bytes()
        self.advance(8)
        row = self.status()["sessions"][0]
        self.assertEqual(row["state"], "live_metadata")
        self.assertTrue(row["live"])
        self.assertEqual(row["heartbeat_age_seconds"], 8)
        self.assertFalse(row["task_running"])
        self.assertFalse(row["verified_completion"])
        self.assertEqual(before, self.index.read_bytes())

    def test_stale_heartbeat_is_not_activity_or_inactivity_and_can_be_refreshed_by_same_producer(self):
        identity = self.activate()
        self.advance(31)
        self.assertEqual(self.status()["sessions"][0]["state"], "stale")
        self.assertFalse(self.status()["sessions"][0]["live"])
        self.beat(identity)
        self.assertEqual(self.status()["sessions"][0]["state"], "live_metadata")

    def test_pid_reuse_and_wrong_owner_never_refresh_or_report_live(self):
        identity = self.activate()
        before = self.index.read_bytes()
        for change in ({"process_start_unix_microseconds": "1"}, {"user_id": os.geteuid() + 1}):
            with self.subTest(change=change):
                original = dict(self.process)
                self.process.update(change)
                self.advance()
                self.assertFalse(self.status()["sessions"][0]["live"])
                with self.assertRaises(ValueError):
                    self.beat(identity)
                self.assertEqual(before, self.index.read_bytes())
                self.process.clear()
                self.process.update(original)

    def test_process_exit_or_unavailable_kernel_metadata_is_not_live(self):
        self.activate()
        self.processes.clear()
        self.assertEqual(self.status()["sessions"][0]["state"], "identity_unavailable")
        self.assertFalse(self.status()["sessions"][0]["live"])

    def test_executable_replacement_and_in_place_changes_require_new_enrollment(self):
        identity = self.activate()
        self.executable.write_bytes(b"Changed producer image\n")
        self.assertEqual(self.status()["sessions"][0]["state"], "executable_changed")
        with self.assertRaises(ValueError):
            self.beat(identity)
        self.executable.unlink()
        self.executable.write_bytes(b"Replacement producer image\n")
        self.executable.chmod(0o700)
        self.assertFalse(self.status()["sessions"][0]["live"])

    def test_project_replacement_does_not_rebind_enrollment(self):
        identity = self.activate()
        self.project.rename(self.root / "old-project")
        self.project.mkdir()
        self.assertEqual(self.status()["sessions"][0]["state"], "project_changed")
        with self.assertRaises(ValueError):
            self.beat(identity)

    def test_project_replacement_before_heartbeat_publication_is_refused(self):
        identity = self.activate()
        before = self.index.read_bytes()
        self.advance()
        original = terminal._revalidate_caller
        def changed(*args):
            original(*args)
            self.project.rename(self.root / "old-project")
            self.project.mkdir()
        with patch.object(terminal, "_revalidate_caller", side_effect=changed), self.assertRaises(ValueError):
            self.beat(identity)
        self.assertEqual(before, self.index.read_bytes())

    def test_expiry_uses_both_wall_and_monotonic_time_and_cannot_be_extended_by_heartbeat(self):
        identity = self.register(ttl_seconds=4)["enrollment_id"]
        self.advance()
        self.beat(identity)
        self.mono += 4 * 1000000000
        self.assertEqual(self.status()["sessions"][0]["state"], "expired")
        with self.assertRaises(ValueError):
            self.beat(identity)
        self.mono -= 4 * 1000000000
        self.now += timedelta(seconds=4)
        self.assertEqual(self.status()["sessions"][0]["state"], "expired")

    def test_future_or_rolled_back_clocks_and_new_boot_are_not_live(self):
        identity = self.activate()
        mono, now, boot = self.mono, self.now, self.boot
        for change in ("wall", "monotonic", "boot"):
            with self.subTest(change=change):
                self.mono, self.now, self.boot = mono, now, boot
                if change == "wall":
                    self.now -= timedelta(seconds=10)
                elif change == "monotonic":
                    self.mono -= 10 * 1000000000
                else:
                    self.boot = str(uuid.uuid4())
                self.assertFalse(self.status()["sessions"][0]["live"])
                with self.assertRaises(ValueError):
                    self.beat(identity)

    def test_revoke_is_idempotent_and_never_stops_a_process_or_reenables_an_id(self):
        identity = self.activate()
        with patch("os.kill", side_effect=AssertionError("No process control")):
            result = terminal.revoke_terminal(identity, home=self.home, now=self.now)
            again = terminal.revoke_terminal(identity, home=self.home, now=self.now)
        self.assertEqual(result, again)
        self.assertEqual(self.status()["sessions"][0]["state"], "revoked")
        self.advance()
        with self.assertRaises(ValueError):
            self.beat(identity)

    def test_direct_parent_relationship_is_verified_for_cli_and_other_caller_cannot_heartbeat(self):
        parent_pid = 123456
        parent = dict(self.process, process_id=parent_pid, parent_process_id=1,
                      process_start_unix_microseconds="1000000")
        self.process["parent_process_id"] = parent_pid
        self.processes[parent_pid] = parent
        with patch.object(terminal.os, "getppid", return_value=parent_pid):
            row = self.register(producer="parent")
            self.assertEqual(row["process"]["process_id"], parent_pid)
            self.advance()
            self.beat(row["enrollment_id"], producer="parent")
        self.advance()
        with self.assertRaises(ValueError):
            self.beat(row["enrollment_id"], producer="self")
        with patch.object(terminal.os, "getppid", return_value=parent_pid + 1), self.assertRaises(ValueError):
            self.beat(row["enrollment_id"], producer="parent")

    def test_parent_pid_reuse_between_observation_and_publication_is_refused(self):
        original = terminal._revalidate_caller
        def changed(*args):
            self.process["process_start_unix_microseconds"] = "999"
            return original(*args)
        with patch.object(terminal, "_revalidate_caller", side_effect=changed), self.assertRaises(ValueError):
            self.register()
        self.assertFalse(self.index.exists())

    def test_duplicate_enrollment_and_heartbeat_replay_do_not_write(self):
        identity = self.activate()
        before = self.index.read_bytes()
        with self.assertRaises(ValueError):
            self.register()
        with self.assertRaises(ValueError):
            self.beat(identity)
        self.assertEqual(before, self.index.read_bytes())

    def test_reading_other_project_never_relabels_enrolled_process(self):
        self.activate()
        other = self.root / "other"
        other.mkdir()
        result = terminal.terminal_observation_status(other, home=self.home, now=self.now)
        self.assertEqual(result["state"], "not_enrolled")
        self.assertEqual(result["sessions"], [])

    def test_invalid_registration_cannot_read_supplied_transcript_or_mint_a_claim(self):
        for field, value in (("provider", "other"), ("provider", []), ("session_id", "../../transcript"),
                             ("session_id", "id\nsecret"), ("privacy", "transcripts"), ("ttl_seconds", True),
                             ("ttl_seconds", 0), ("ttl_seconds", 3601), ("producer", "1234")):
            with self.subTest(field=field), self.assertRaises(ValueError):
                self.register(**{field: value})
        for key in ("pid", "transcript_path", "executable_path", "enrollment_id"):
            with self.subTest(key=key), self.assertRaises(TypeError):
                self.register(**{key: str(self.root / "PRIVATE")})
        self.assertFalse(self.index.exists())

    def test_malformed_or_extra_claims_fail_closed_without_following_paths(self):
        self.activate()
        original = self.index.read_bytes()
        private = self.root / "private-transcript"
        private.write_text("private source that must never be read")
        changes = [lambda row: row.update(transcript_path=str(private)),
                   lambda row: row.update(provider=[]),
                   lambda row: row.update(heartbeat_sequence=True),
                   lambda row: row.update(heartbeat_at="2026-09-09T12:00:10.000000+00:00"),
                   lambda row: row["process"].update(user_id=os.geteuid() + 1),
                   lambda row: row["process"].update(process_id=True),
                   lambda row: row["process"].update(process_start_unix_microseconds="0001"),
                   lambda row: row["process"]["executable_identity"].update(sha256="x" * 64),
                   lambda row: row.update(privacy="all-transcripts"),
                   lambda row: row.update(enrollment_id="bad-id"),
                   lambda row: row.update(expires_at="9999-12-31T00:00:00.000000+00:00")]
        original_open = os.open
        def guarded(path, *args, **kwargs):
            if os.fspath(path) in {str(private), private.name}:
                self.fail("An arbitrary claimed transcript path was opened")
            return original_open(path, *args, **kwargs)
        for callback in changes:
            with self.subTest(change=callback):
                self.index.write_bytes(original)
                self.change_record(callback)
                with patch.object(terminal.os, "open", side_effect=guarded):
                    result = self.status()
                self.assertFalse(any(row["live"] for row in result["sessions"]))
                self.assertNotIn("private source", json.dumps(result))

    def test_duplicate_json_and_large_registry_are_unavailable_and_not_overwritten(self):
        self.activate()
        for raw in (b'{"schema_version":1,"schema_version":1,"enrollments":[]}',
                    b"x" * (terminal.MAX_REGISTRY_BYTES + 1), b'{"schema_version":NaN}', b"\xff"):
            self.index.write_bytes(raw)
            self.assertEqual(self.status()["state"], "unavailable")
            with self.assertRaises(ValueError):
                self.register(session_id="another")
            self.assertEqual(raw, self.index.read_bytes())

    def test_registry_symlinks_hardlinks_and_wrong_modes_fail_closed(self):
        self.activate()
        self.index.chmod(0o644)
        self.assertEqual(self.status()["state"], "unavailable")
        self.index.chmod(0o600)
        os.link(self.index, self.root / "registry-hardlink")
        self.assertEqual(self.status()["state"], "unavailable")
        (self.root / "registry-hardlink").unlink()
        saved = self.root / "saved-registry"
        self.index.rename(saved)
        self.index.symlink_to(saved)
        self.assertEqual(self.status()["state"], "unavailable")
        with self.assertRaises(ValueError):
            self.register(session_id="another")

    def test_registry_parent_or_project_symlink_is_not_followed(self):
        self.activate()
        old = self.root / "registry"
        self.index.parent.rename(old)
        self.index.parent.symlink_to(old)
        self.assertEqual(self.status()["state"], "unavailable")
        link = self.root / "project-link"
        link.symlink_to(self.project, target_is_directory=True)
        with self.assertRaises(ValueError):
            terminal.register_terminal(link, provider="shell", session_id="fixture", privacy="metadata",
                                       home=self.home, now=self.now)

    def test_missing_or_unsupported_host_cannot_register_or_heartbeat(self):
        with patch.object(terminal, "_boot_id", return_value=None), self.assertRaises(ValueError):
            self.register()
        with patch.object(terminal, "_host_monotonic_ns", return_value=None), self.assertRaises(ValueError):
            self.register()
        self.assertFalse(self.index.exists())
        for method in (terminal.heartbeat_terminal, terminal.revoke_terminal):
            with self.assertRaises(ValueError):
                method(str(uuid.uuid4()), home=self.home, now=self.now)
        self.assertFalse(self.index.parent.exists())

    def test_capacity_is_bounded_and_expired_records_do_not_prevent_new_opt_in(self):
        with patch.object(terminal, "MAX_ENROLLMENTS", 2):
            self.register(session_id="one", ttl_seconds=2)
            self.register(session_id="two", ttl_seconds=2)
            before = self.index.read_bytes()
            with self.assertRaises(ValueError):
                self.register(session_id="three")
            self.assertEqual(before, self.index.read_bytes())
            self.advance(3)
            self.register(session_id="three")
            self.assertEqual(len(self.status()["sessions"]), 1)

    def test_identity_hash_is_bounded_and_does_not_read_text_sources(self):
        with patch.object(terminal, "MAX_EXECUTABLE_BYTES", 4), self.assertRaises(ValueError):
            self.register()
        self.assertFalse(self.index.exists())
        self.executable.chmod(0o722)
        with self.assertRaises(ValueError):
            self.register()

    def test_future_process_birth_is_refused_before_enrollment(self):
        self.process["process_start_unix_microseconds"] = str(int((self.now + timedelta(seconds=1)).timestamp() * 1000000))
        with self.assertRaises(ValueError):
            self.register()
        self.assertFalse(self.index.exists())

    def test_operator_and_autopilot_expose_producer_metadata_without_claiming_current_work(self):
        from file_memory_operator_observations import operator_observations
        from file_memory_autopilot import autopilot_status
        empty = operator_observations(self.project, home=self.home, now=self.now)
        self.assertEqual(empty["terminal_producers"]["sessions"], [])
        self.assertEqual(empty["sessions"], [])
        self.activate()
        result = autopilot_status(self.project, home=self.home, now=self.now, pid_probe=lambda _pid: None)
        self.assertEqual(result["current_work"], [])
        self.assertTrue(result["operator_observations"]["terminal_producers"]["sessions"][0]["live"])
        self.assertEqual(result["operator_observations"]["sessions"], [])
        summary = next(source for source in result["sources"][:8] if source["id"] == "terminal-producers")
        self.assertEqual(summary["state"], "live_metadata")
        self.assertIn("Task activity is unobserved", summary["detail"])

    def test_legacy_or_other_clock_domains_are_never_reinterpreted_as_live(self):
        identity = self.activate()
        original = self.index.read_bytes()
        for change in (lambda row: row.pop("monotonic_clock"),
                       lambda row: row.update(monotonic_clock="python_monotonic_ns")):
            with self.subTest(change=change):
                self.index.write_bytes(original)
                self.change_record(change)
                before = self.index.read_bytes()
                self.assertEqual(self.status()["state"], "unavailable")
                with self.assertRaises(ValueError):
                    self.beat(identity)
                self.assertEqual(before, self.index.read_bytes())


class HostMonotonicClockTests(unittest.TestCase):
    def library(self, ticks, *, numer=125, denom=3, status=0):
        def timebase(pointer):
            pointer._obj.numer = numer
            pointer._obj.denom = denom
            return status
        value = Mock()
        value.mach_timebase_info.side_effect = timebase
        value.mach_continuous_time.return_value = ticks
        return value

    def test_mach_conversion_uses_exact_integer_arithmetic(self):
        ticks = (1 << 53) + 101
        lib = self.library(ticks)
        with patch.object(terminal.sys, "platform", "darwin"), patch.object(terminal.ctypes, "CDLL", return_value=lib):
            result = terminal._host_monotonic_ns()
        self.assertEqual(result, ticks * 125 // 3)
        self.assertIs(type(result), int)
        self.assertIs(lib.mach_continuous_time.restype, terminal.ctypes.c_uint64)
        self.assertEqual(lib.mach_continuous_time.argtypes, [])

    def test_independent_native_clock_loads_preserve_the_same_origin(self):
        # Separate CLI interpreters load their own library handle. Neither can
        # subtract a private Python process start from the shared tick count.
        first, second = self.library(1000000), self.library(1000030)
        with patch.object(terminal.sys, "platform", "darwin"), \
                patch.object(terminal.ctypes, "CDLL", side_effect=[first, second]), \
                patch.object(terminal.time, "monotonic_ns", side_effect=AssertionError("No process-local clock")):
            before = terminal._host_monotonic_ns()
            after = terminal._host_monotonic_ns()
        self.assertEqual(after - before, 1250)

    def test_clock_failure_zero_timebase_and_overflow_have_no_fallback(self):
        libraries = [self.library(1, status=5), self.library(1, numer=0), self.library(1, denom=0),
                     self.library(1 << 64), self.library((1 << 64) - 1, numer=2, denom=1),
                     self.library(-1)]
        for lib in libraries:
            with self.subTest(lib=lib), patch.object(terminal.sys, "platform", "darwin"), \
                    patch.object(terminal.ctypes, "CDLL", return_value=lib), \
                    patch.object(terminal.time, "monotonic_ns", side_effect=AssertionError("No clock fallback")):
                self.assertIsNone(terminal._host_monotonic_ns())
        for error in (OSError("fixture missing library"), AttributeError("fixture missing symbol")):
            with patch.object(terminal.sys, "platform", "darwin"), \
                    patch.object(terminal.ctypes, "CDLL", side_effect=error):
                self.assertIsNone(terminal._host_monotonic_ns())
        with patch.object(terminal.sys, "platform", "linux"), \
                patch.object(terminal.ctypes, "CDLL", side_effect=AssertionError("No unsupported host load")):
            self.assertIsNone(terminal._host_monotonic_ns())


if __name__ == "__main__":
    unittest.main()
