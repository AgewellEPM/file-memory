"""Isolated producer-session grants; synthetic clocks, no live enrollment."""
from datetime import datetime, timedelta
import json
import unittest
from unittest.mock import patch
import uuid

import test_terminal_observations as fixtures
import test_terminal_activity as activity_fixtures
import file_memory_terminal_observations as enrollment
import file_memory_terminal_activity as activity


class ProducerSessionLifetimeTests(unittest.TestCase):
    setUp = fixtures.TerminalObservationsTests.setUp
    probe = fixtures.TerminalObservationsTests.probe
    index = fixtures.TerminalObservationsTests.index
    advance = fixtures.TerminalObservationsTests.advance
    change_record = fixtures.TerminalObservationsTests.change_record
    beat = fixtures.TerminalObservationsTests.beat
    register = activity_fixtures.ProducerActivityTests.register
    publish = activity_fixtures.ProducerActivityTests.publish
    status = activity_fixtures.ProducerActivityTests.status

    def session(self):
        return self.register(until_exit=True, ttl_seconds=None)

    def metadata(self):
        return enrollment.terminal_observation_status(self.project, home=self.home, now=self.now)

    def test_session_lifetime_is_explicit_versioned_and_has_no_fake_expiry(self):
        value = self.session()
        row = json.loads(self.index.read_text())["enrollments"][0]
        self.assertEqual(row["lifetime"], {"schema_version": 1, "mode": "producer_session"})
        self.assertNotIn("ttl_seconds", row)
        self.assertNotIn("expires_at", row)
        self.assertEqual(value["lifetime_mode"], "until_exit")
        self.assertIsNone(value["expires_at"])
        self.assertEqual(value["state"], "pending_heartbeat")
        self.assertEqual(value["heartbeat_sequence"], 0)
        self.assertFalse(value["live"])
        self.assertIn("until this producer exits", value["summary"])
        self.assertNotIn("lifetime", enrollment._RECORD_KEYS)  # Legacy closed record schema refuses it.
        self.assertFalse(self.status()["events"])

    def test_default_and_explicit_fixed_metadata_lifetimes_remain_unchanged(self):
        first = enrollment.register_terminal(self.project, provider="shell", session_id="fixed-default",
                                            privacy="metadata", home=self.home, now=self.now)
        row = json.loads(self.index.read_text())["enrollments"][0]
        self.assertEqual(set(row), enrollment._RECORD_KEYS)
        self.assertEqual(row["ttl_seconds"], 900)
        self.assertNotIn("lifetime", first)
        self.assertEqual(enrollment._date(first["expires_at"]), self.now + timedelta(seconds=900))
        self.register(privacy="metadata", session_id="fixed-maximum", ttl_seconds=3600)
        before = self.index.read_bytes()
        for args in ({"privacy": "metadata", "ttl_seconds": 3601},
                     {"privacy": "metadata", "until_exit": True, "ttl_seconds": None},
                     {"privacy": "redacted-output", "until_exit": True, "ttl_seconds": 900},
                     {"privacy": "redacted-output", "until_exit": 1, "ttl_seconds": None}):
            with self.subTest(args=args), self.assertRaises(ValueError):
                self.register(**args)
            self.assertEqual(before, self.index.read_bytes())

    def test_days_of_same_session_preserve_original_identity_cursor_and_secret_state(self):
        value = self.session()
        self.publish("-----BEGIN PRIVATE KEY-----")
        before = json.loads(self.index.read_text())["enrollments"][0]
        self.advance(72 * 3600)
        self.assertEqual(self.metadata()["sessions"][0]["state"], "stale")
        self.assertEqual(self.status()["events"], [])
        self.publish("DO-NOT-PERSIST-SESSION-KEY")
        after = json.loads(self.index.read_text())["enrollments"][0]
        for key in ("enrollment_id", "registered_at", "registered_monotonic_ns", "process", "boot_id", "lifetime"):
            self.assertEqual(before[key], after[key], key)
        self.assertEqual(after["activity"]["stream_id"], value["stream_id"])
        self.assertEqual(after["activity"]["last_sequence"], 2)
        self.assertEqual(len(json.loads(self.index.read_text())["enrollments"]), 1)
        self.assertNotIn("DO-NOT-PERSIST-SESSION-KEY", self.index.read_text())
        self.assertTrue(self.status()["events"][0]["producer_live"])
        self.publish("-----END PRIVATE KEY-----\npublic after session gap")
        self.assertIn("public after session gap", self.status()["events"][0]["text"])

    def test_stale_session_suppresses_mcp_context_until_same_producer_heartbeats(self):
        import list_kist_mcp as mcp
        self.session()
        event = self.publish("session fixture output")
        base = self.root / "catalog"
        base.mkdir()
        with activity_fixtures._CONNECT(base / "catalog.sqlite") as conn:
            conn.execute("CREATE TABLE entries(id INTEGER PRIMARY KEY,file_path TEXT,summary TEXT,saved_at TEXT)")

        def read():
            with patch.object(mcp, "datetime") as clock, patch("sqlite3.connect", side_effect=activity_fixtures._CONNECT):
                clock.now.return_value = self.now
                clock.fromisoformat.side_effect = datetime.fromisoformat
                return mcp.recent_observations(base, {"project_root": str(self.project)}, observation_home=self.home)

        self.assertEqual(len(read()["observations"]), 1)
        self.advance(31)
        original = self.index.read_bytes()
        self.assertEqual(read()["observations"], [])
        self.assertEqual(original, self.index.read_bytes())
        self.beat(self.enrollment_id)
        rows = read()["observations"]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["observed_at"], event["observed_at"])
        self.assertEqual(self.metadata()["sessions"][0]["next_sequence"], 2)

    def test_process_death_reuse_owner_boot_and_clock_loss_block_session(self):
        self.session()
        self.publish()
        before = self.index.read_bytes()
        replacements = [None, dict(self.process, process_start_unix_microseconds="1"),
                        dict(self.process, user_id=self.process["user_id"] + 1)]
        probes = [patch.object(enrollment, "_kernel_process", return_value=value) for value in replacements]
        probes += [patch.object(enrollment, "_boot_id", return_value=str(uuid.uuid4())),
                   patch.object(enrollment, "_host_monotonic_ns", return_value=None),
                   patch.object(enrollment, "_host_monotonic_ns", return_value=0)]
        for probe in probes:
            with probe:
                self.assertFalse(self.status()["events"])
                with self.assertRaises(ValueError):
                    self.publish("must not persist")
                with self.assertRaises(ValueError):
                    self.beat(self.enrollment_id)
                self.assertEqual(before, self.index.read_bytes())

    def test_revoke_is_final_and_session_key_cannot_resume(self):
        self.session()
        self.publish()
        enrollment.revoke_terminal(self.enrollment_id, home=self.home, now=self.now)
        self.advance(72 * 3600)
        before = self.index.read_bytes()
        self.assertEqual(self.metadata()["sessions"][0]["state"], "revoked")
        self.assertFalse(self.status()["events"])
        with self.assertRaises(ValueError):
            self.publish()
        with self.assertRaises(ValueError):
            self.beat(self.enrollment_id)
        self.assertEqual(before, self.index.read_bytes())

    def test_session_executable_and_project_identity_are_not_rebound(self):
        self.session()
        self.publish()
        before = self.index.read_bytes()
        self.executable.write_bytes(b"Changed executable fixture, never launched.\n")
        self.assertEqual(self.metadata()["sessions"][0]["state"], "executable_changed")
        self.assertFalse(self.status()["events"])
        with self.assertRaises(ValueError):
            self.publish()
        self.project.rename(self.root / "old-project")
        self.project.mkdir()
        self.assertEqual(self.metadata()["sessions"][0]["state"], "project_changed")
        with self.assertRaises(ValueError):
            self.beat(self.enrollment_id)
        self.assertEqual(before, self.index.read_bytes())

    def test_legacy_closed_reader_refuses_session_registry_without_rewriting_it(self):
        self.session()
        before = self.index.read_bytes()
        current_validator = enrollment._valid_record

        def legacy_validator(row):
            expected = enrollment._RECORD_KEYS | {"activity"} if row.get("privacy") == "redacted-output" else enrollment._RECORD_KEYS
            if set(row) != expected:  # Exact-key boundary used by the pre-session reader.
                raise ValueError("Malformed terminal enrollment")
            current_validator(row)

        with patch.object(enrollment, "_valid_record", side_effect=legacy_validator):
            self.assertEqual(self.metadata()["state"], "unavailable")
            self.assertEqual(self.status()["state"], "unavailable")
            with self.assertRaises(ValueError):
                self.beat(self.enrollment_id)
        self.assertEqual(before, self.index.read_bytes())

    def test_session_cannot_change_mode_or_malformed_version_to_gain_lifetime(self):
        self.session()
        original = self.index.read_bytes()
        changes = [lambda row: row["lifetime"].update(schema_version=True),
                   lambda row: row["lifetime"].update(schema_version=2),
                   lambda row: row["lifetime"].update(mode="unbounded"),
                   lambda row: row["lifetime"].update(expires_at=None),
                   lambda row: row.update(privacy="metadata"),
                   lambda row: row.update(ttl_seconds=900),
                   lambda row: row.update(expires_at=enrollment._iso(self.now)),
                   lambda row: row.pop("lifetime")]
        for change in changes:
            self.index.write_bytes(original)
            self.change_record(change)
            before = self.index.read_bytes()
            self.assertEqual(self.metadata()["state"], "unavailable")
            self.assertEqual(self.status()["state"], "unavailable")
            with self.assertRaises(ValueError):
                self.beat(self.enrollment_id)
            self.assertEqual(before, self.index.read_bytes())

    def test_same_live_producer_cannot_upgrade_existing_fixed_grant_or_replace_session(self):
        self.register()
        before = self.index.read_bytes()
        with self.assertRaises(ValueError):
            self.session()
        self.assertEqual(before, self.index.read_bytes())

    def test_autopilot_shows_session_lifetime_separately_from_work(self):
        from file_memory_autopilot import autopilot_status
        self.session()
        self.publish("untrusted session report")
        panel = autopilot_status(self.project, home=self.home, now=self.now, pid_probe=lambda _pid: None)
        source = next(item for item in panel["sources"][:8] if item["id"] == "terminal-producers")
        self.assertIn("until exit or revocation", source["detail"])
        self.assertEqual(panel["current_work"], [])
        self.assertFalse(panel["capabilities"]["execute"])
        self.assertIsNone(panel["operator_observations"]["terminal_producers"]["sessions"][0]["expires_at"])
        self.advance(31)
        panel = autopilot_status(self.project, home=self.home, now=self.now, pid_probe=lambda _pid: None)
        self.assertFalse(panel["operator_observations"]["terminal_activity"]["events"])
        self.assertEqual(panel["current_work"], [])


if __name__ == "__main__":
    unittest.main()
