#!/usr/bin/env python3
"""Activity tracker: sessions, doc linking, hours, capsule TIME."""

from __future__ import annotations

import json
import plistlib
import sqlite3
import sys
import unittest
from datetime import date as _date, datetime as _dt, timedelta as _td
from unittest import mock
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_DIR))

from _helpers import BaseDirTestCase  # noqa: E402
import file_memory_activity as activity  # noqa: E402
import file_memory_activity_remote as activity_remote  # noqa: E402
import file_memory_journal  # noqa: E402
import file_memory_tracker as tracker  # noqa: E402
from file_memory_storage import ensure_db, remember_file  # noqa: E402


class TestActivityTracker(BaseDirTestCase):
    def test_existing_activity_schema_migrates_without_losing_evidence(self) -> None:
        database = self.tmp / "base" / "catalog.sqlite"
        database.parent.mkdir(parents=True)
        legacy = sqlite3.connect(database)
        legacy.executescript(
            """
            CREATE TABLE activity_events(
                id INTEGER PRIMARY KEY AUTOINCREMENT,event_uuid TEXT UNIQUE,source TEXT,
                instance_id TEXT,event_type TEXT,occurred_at TEXT,monotonic_seconds REAL,
                app TEXT,bundle_id TEXT,process_id INTEGER,window_title TEXT,doc_path TEXT,
                project_path TEXT,volume_path TEXT,idle_seconds REAL,confidence REAL,
                inferred INTEGER,payload TEXT,created_at TEXT
            );
            CREATE TABLE activity_heartbeats(
                source TEXT PRIMARY KEY,instance_id TEXT,collector_version TEXT,
                started_at TEXT,observed_at TEXT,monotonic_seconds REAL,status TEXT,
                permissions TEXT,details TEXT,dropped_events INTEGER
            );
            INSERT INTO activity_events(
                event_uuid,source,event_type,occurred_at,confidence,inferred,payload,created_at
            ) VALUES('legacy-event','list-native','snapshot','2026-08-10T10:00:00',1,0,'{}','2026-08-10T10:00:00');
            INSERT INTO activity_heartbeats VALUES(
                'list-native','old','1','2026-08-10T09:00:00','2026-08-10T10:00:00',1,
                'running','{}','{}',0
            );
            """
        )
        legacy.commit()
        legacy.close()
        conn = ensure_db()
        event = conn.execute(
            "SELECT event_uuid,machine_id,platform FROM activity_events"
        ).fetchone()
        self.assertEqual(tuple(event), ("legacy-event", "legacy-local", "unknown"))
        heartbeat = conn.execute(
            "SELECT source,machine_id,platform FROM activity_heartbeats"
        ).fetchone()
        self.assertEqual(tuple(heartbeat), ("list-native", "legacy-local", "unknown"))
        primary = {
            row["name"] for row in conn.execute("PRAGMA table_info(activity_heartbeats)")
            if row["pk"]
        }
        self.assertEqual(primary, {"machine_id", "source"})

    def test_coalescer_builds_sessions_and_respects_idle(self) -> None:
        c = tracker.Coalescer(interval=15, idle_limit=150)
        t0 = _dt(2026, 8, 4, 10, 0, 0)
        # 3 samples in Word, then idle, then 2 samples in Xcode
        for i in range(3):
            c.feed(tracker.Sample(t0 + _td(seconds=15 * i), "Word", "case.docx — Word", 0))
        c.feed(tracker.Sample(t0 + _td(seconds=45), "Word", "case.docx — Word", 999))  # idle
        for i in range(2):
            c.feed(tracker.Sample(t0 + _td(seconds=60 + 15 * i), "Xcode", "main.swift", 0))
        c.flush()
        sessions = c.drain()
        self.assertEqual(len(sessions), 2)
        self.assertEqual(sessions[0]["app"], "Word")
        self.assertEqual(sessions[0]["seconds"], 45)
        self.assertEqual(sessions[1]["app"], "Xcode")
        self.assertEqual(sessions[1]["seconds"], 30)

    def test_title_change_splits_sessions(self) -> None:
        c = tracker.Coalescer(interval=15)
        t0 = _dt(2026, 8, 4, 10, 0, 0)
        c.feed(tracker.Sample(t0, "Word", "brief-A.docx", 0))
        c.feed(tracker.Sample(t0 + _td(seconds=15), "Word", "brief-B.docx", 0))
        c.flush()
        self.assertEqual(len(c.drain()), 2)

    def test_doc_matching_links_title_to_remembered_file(self) -> None:
        conn = ensure_db()
        path = self.make_file("smith-v-jones-brief.pdf").resolve()
        remember_file(conn, path, "case brief", "w", "smith-case", "", 4, "", "")
        matched = tracker.match_doc_path(conn, "smith-v-jones-brief.pdf — Preview")
        self.assertEqual(matched, str(path))
        self.assertIsNone(tracker.match_doc_path(conn, "Untitled — TextEdit"))

    def test_store_and_rollup_hours_per_project(self) -> None:
        conn = ensure_db()
        path = self.make_file("smith-v-jones-brief.pdf").resolve()
        remember_file(conn, path, "case brief", "w", "smith-case", "", 4, "", "")
        t0 = _dt.now().replace(hour=9, minute=0, second=0, microsecond=0)
        tracker.store_sessions(conn, [
            {"app": "Preview", "title": "smith-v-jones-brief.pdf — Preview",
             "started": t0, "ended": t0 + _td(hours=2), "seconds": 7200},
            {"app": "Safari", "title": None,
             "started": t0 + _td(hours=2), "ended": t0 + _td(hours=2, minutes=30),
             "seconds": 1800},
        ])
        rollup = tracker.collect_time(conn, _date.today())
        self.assertEqual(rollup["total_seconds"], 9000)
        self.assertEqual(rollup["projects"][0], (str("smith-case"), 7200))
        self.assertEqual(rollup["files"][0][1], 7200)
        self.assertEqual(dict(rollup["apps"])["Safari"], 1800)

    def test_blip_sessions_are_preserved(self) -> None:
        conn = ensure_db()
        t0 = _dt.now()
        stored = tracker.store_sessions(conn, [
            {"app": "Finder", "title": None, "started": t0, "ended": t0, "seconds": 5},
        ])
        self.assertEqual(stored, 1)
        self.assertEqual(
            conn.execute("SELECT seconds FROM activity_sessions").fetchone()[0], 5
        )

    def test_capsule_gains_time_section(self) -> None:
        conn = ensure_db()
        path = self.make_file("smith-v-jones-brief.pdf").resolve()
        remember_file(conn, path, "case brief", "w", "smith-case", "", 4, "", "")
        t0 = _dt.now().replace(hour=9, minute=0, second=0, microsecond=0)
        tracker.store_sessions(conn, [
            {"app": "Preview", "title": "smith-v-jones-brief.pdf — Preview",
             "started": t0, "ended": t0 + _td(hours=1), "seconds": 3600},
        ])
        with mock.patch("file_memory_providers.complete_text", return_value=(None, None)):
            journal_path, _ = file_memory_journal.write_journal(conn, _date.today())
        text = journal_path.read_text()
        self.assertIn("TIME (tracked)", text)
        self.assertIn("1h 00m", text)
        self.assertIn("smith-case", text)

    def test_evidence_rollup_reports_unknown_gap_without_calling_it_idle(self) -> None:
        conn = ensure_db()
        t0 = _dt(2026, 8, 10, 9, 0, 0)
        for seconds in (0, 5, 10, 70, 75):
            activity.record_event(
                conn, "snapshot", source=activity.NATIVE_SOURCE,
                instance_id="native-1", occurred_at=t0 + _td(seconds=seconds),
                app="Xcode", bundle_id="com.apple.dt.Xcode", idle_seconds=0,
            )
        activity.record_heartbeat(
            conn, source=activity.NATIVE_SOURCE, instance_id="native-1",
            started_at=t0, observed_at=t0 + _td(seconds=75), status="running",
            permissions={"accessibility": True},
        )
        rollup = activity.activity_rollup(
            conn, t0.date(), now=t0 + _td(seconds=75), ingest=False
        )
        self.assertEqual(rollup["observed_seconds"], 15)
        self.assertEqual(rollup["engaged_seconds"], 15)
        self.assertEqual(rollup["session_seconds"], 75)
        self.assertEqual(rollup["unknown_seconds"], 60)
        self.assertEqual(rollup["coverage_percent"], 20.0)
        self.assertEqual(rollup["collector_status"], "healthy")

    def test_evidence_interval_is_split_at_midnight(self) -> None:
        conn = ensure_db()
        t0 = _dt(2026, 8, 10, 23, 59, 55)
        for seconds in (0, 5):
            activity.record_event(
                conn, "snapshot", source=activity.NATIVE_SOURCE,
                instance_id="native-1", occurred_at=t0 + _td(seconds=seconds),
                app="Terminal", idle_seconds=0,
            )
        prior = activity.activity_rollup(conn, t0.date(), now=t0 + _td(seconds=5), ingest=False)
        self.assertEqual(prior["engaged_seconds"], 5)
        self.assertEqual(prior["session_seconds"], 5)

    def test_overlapping_collectors_do_not_double_count(self) -> None:
        conn = ensure_db()
        t0 = _dt(2026, 8, 10, 12, 0, 0)
        for source in (activity.PYTHON_SOURCE, activity.NATIVE_SOURCE):
            for seconds in (0, 5, 10):
                activity.record_event(
                    conn, "snapshot", source=source, instance_id=source,
                    occurred_at=t0 + _td(seconds=seconds), app="List", idle_seconds=0,
                )
        rollup = activity.activity_rollup(conn, t0.date(), now=t0 + _td(seconds=10), ingest=False)
        self.assertEqual(rollup["observed_seconds"], 10)
        self.assertEqual(rollup["engaged_seconds"], 10)

    def test_overlapping_machines_are_preserved_without_double_counting_the_day(self) -> None:
        conn = ensure_db()
        t0 = _dt(2026, 8, 10, 12, 0, 0)
        machines = (
            ("mac-one", "Luke's Mac", "macos", activity.NATIVE_SOURCE, "Xcode"),
            ("win11-one", "Windows 11", "windows", activity.WINDOWS_SOURCE, "PowerShell"),
        )
        for machine_id, machine_name, platform, source, app in machines:
            for seconds in (0, 5, 10):
                activity.record_event(
                    conn, "snapshot", source=source, instance_id=source,
                    machine_id=machine_id, machine_name=machine_name, platform=platform,
                    occurred_at=t0 + _td(seconds=seconds), app=app, idle_seconds=0,
                )
            activity.record_heartbeat(
                conn, source=source, instance_id=source, machine_id=machine_id,
                machine_name=machine_name, platform=platform, started_at=t0,
                observed_at=t0 + _td(seconds=10), status="running",
            )

        rollup = activity.activity_rollup(
            conn, t0.date(), now=t0 + _td(seconds=10), ingest=False
        )
        self.assertEqual(rollup["observed_seconds"], 10)
        self.assertEqual(rollup["engaged_seconds"], 10)
        self.assertEqual(dict(rollup["apps"]), {"Xcode": 10, "PowerShell": 10})
        self.assertEqual(rollup["machine_count"], 2)
        by_machine = {item["machine_id"]: item for item in rollup["machines"]}
        self.assertEqual(by_machine["mac-one"]["engaged_seconds"], 10)
        self.assertEqual(by_machine["win11-one"]["engaged_seconds"], 10)
        self.assertEqual(
            conn.execute("SELECT COUNT(*) FROM activity_heartbeats").fetchone()[0], 2
        )

    def test_monotonic_time_survives_wall_clock_change(self) -> None:
        conn = ensure_db()
        day = _date(2026, 8, 10)
        activity.record_event(
            conn, "snapshot", source=activity.NATIVE_SOURCE, instance_id="clock",
            occurred_at=_dt(2026, 8, 10, 10, 0, 0), monotonic_seconds=100,
            app="Terminal", idle_seconds=0,
        )
        activity.record_event(
            conn, "snapshot", source=activity.NATIVE_SOURCE, instance_id="clock",
            occurred_at=_dt(2026, 8, 10, 9, 59, 0), monotonic_seconds=105,
            app="Terminal", idle_seconds=0,
        )
        rollup = activity.activity_rollup(
            conn, day, now=_dt(2026, 8, 10, 10, 0, 5), ingest=False
        )
        self.assertEqual(rollup["observed_seconds"], 5)

    def test_cross_midnight_work_session_uses_evidence_but_not_engaged_time(self) -> None:
        conn = ensure_db()
        activity.record_event(
            conn, "inferred_activity", source="list-reconstruction",
            occurred_at=_dt(2026, 8, 9, 23, 0, 0), app="Git",
            inferred=True, confidence=0.9,
        )
        for seconds in (0, 5):
            activity.record_event(
                conn, "snapshot", source=activity.NATIVE_SOURCE, instance_id="native",
                occurred_at=_dt(2026, 8, 10, 1, 0, seconds),
                monotonic_seconds=100 + seconds, app="Xcode", idle_seconds=0,
            )
        rollup = activity.activity_rollup(
            conn, _date(2026, 8, 10), now=_dt(2026, 8, 10, 1, 0, 5), ingest=False
        )
        self.assertEqual(rollup["engaged_seconds"], 5)
        self.assertEqual(rollup["work_session_started_at"], "2026-08-09T23:00:00")
        self.assertEqual(rollup["work_session_seconds"], 7205)
        activity.record_session_boundary(
            conn, "end", at="2026-08-10T01:00:05"
        )
        ended = activity.current_work_session(
            conn, now=_dt(2026, 8, 10, 1, 0, 5)
        )
        self.assertEqual(ended["seconds"], 0)

    def test_spool_ingestion_is_idempotent_and_waits_for_complete_line(self) -> None:
        import json as _json

        conn = ensure_db()
        spool = self.tmp / "base" / activity.SPOOL_RELATIVE_PATH
        spool.parent.mkdir(parents=True, exist_ok=True)
        event = {
            "event_uuid": "fixed-event", "source": activity.NATIVE_SOURCE,
            "event_type": "snapshot", "occurred_at": "2026-08-10T10:00:00",
            "app": "List", "idle_seconds": 0,
        }
        encoded = _json.dumps(event)
        spool.write_text(encoded, encoding="utf-8")
        self.assertEqual(activity.ingest_spool(conn)["imported"], 0)
        with open(spool, "a", encoding="utf-8") as handle:
            handle.write("\n")
        self.assertEqual(activity.ingest_spool(conn)["imported"], 1)
        self.assertEqual(activity.ingest_spool(conn)["imported"], 0)

    def test_remote_spool_uses_host_attested_machine_identity(self) -> None:
        conn = ensure_db()
        machine_dir = (
            self.tmp / "base" / activity.REMOTE_SPOOL_RELATIVE_DIR / "legacy.win11"
        )
        machine_dir.mkdir(parents=True)
        (machine_dir / "identity.json").write_text(json.dumps({
            "machine_name": "Windows 11", "platform": "windows",
        }), encoding="utf-8")
        (machine_dir / "events.jsonl").write_text(json.dumps({
            "event_uuid": "remote-fixed", "event_type": "snapshot",
            "machine_id": "spoofed", "machine_name": "Spoofed",
            "platform": "plan9", "source": activity.WINDOWS_SOURCE,
            "occurred_at": "2026-08-10T10:00:00", "app": "Notepad",
            "idle_seconds": 0,
        }) + "\n", encoding="utf-8")
        result = activity.ingest_spool(conn)
        self.assertEqual(result["imported"], 1)
        row = conn.execute(
            "SELECT machine_id,machine_name,platform FROM activity_events "
            "WHERE event_uuid='remote-fixed'"
        ).fetchone()
        self.assertEqual(tuple(row), ("legacy.win11", "Windows 11", "windows"))

    def test_remote_receiver_validates_and_persists_a_bounded_batch(self) -> None:
        batch = {
            "schema": activity_remote.BATCH_SCHEMA,
            "events": [{
                "event_uuid": "win-event-1", "event_type": "snapshot",
                "occurred_at": "2026-08-10T10:00:00.1234567-04:00",
                "instance_id": "collector-one", "app": "Notepad",
                "window_title": "notes.txt - Notepad", "idle_seconds": 2,
            }],
            "heartbeat": {
                "instance_id": "collector-one", "started_at": "2026-08-10T09:00:00-04:00",
                "observed_at": "2026-08-10T10:00:00-04:00", "status": "running",
            },
        }
        receipt = activity_remote.receive_remote_batch(
            "legacy.win11", "Windows 11", "windows",
            json.dumps(batch).encode(), base_dir=self.tmp / "base",
        )
        self.assertEqual(receipt["accepted_events"], 1)
        conn = ensure_db()
        self.assertEqual(activity.ingest_spool(conn)["imported"], 1)
        row = conn.execute(
            "SELECT machine_id,machine_name,platform,source,app FROM activity_events "
            "WHERE event_uuid='win-event-1'"
        ).fetchone()
        self.assertEqual(
            tuple(row), ("legacy.win11", "Windows 11", "windows", "list-windows", "Notepad")
        )
        batch["events"][0]["event_type"] = "run_arbitrary_program"
        with self.assertRaises(activity_remote.RemoteActivityError):
            activity_remote.receive_remote_batch(
                "legacy.win11", "Windows 11", "windows",
                json.dumps(batch).encode(), base_dir=self.tmp / "base",
            )

    def test_shell_integration_is_installable_and_removable(self) -> None:
        rc = self.tmp / ".zshrc"
        rc.write_text("export TESTING=1\n", encoding="utf-8")
        generated = activity.install_shell_integration(rc_path=rc)
        self.assertTrue(generated.exists())
        self.assertIn(activity.SHELL_BLOCK_BEGIN, rc.read_text(encoding="utf-8"))
        self.assertTrue(activity.uninstall_shell_integration(rc_path=rc))
        self.assertNotIn(activity.SHELL_BLOCK_BEGIN, rc.read_text(encoding="utf-8"))

    def test_tracker_plist_shape(self) -> None:
        import plistlib as _plistlib

        plist = tracker._tracker_plist()
        parsed = _plistlib.loads(_plistlib.dumps(plist))
        self.assertEqual(parsed["Label"], tracker.TRACKER_AGENT_LABEL)
        self.assertTrue(parsed["KeepAlive"])
        self.assertIn("track", parsed["ProgramArguments"])

    def test_activity_cli_command_text_does_not_overwrite_subcommand(self) -> None:
        from file_memory_cli import build_parser

        args = build_parser().parse_args([
            "activity", "command-start", "--id", "one", "--cwd", "/tmp",
            "--command", "swift test",
        ])
        self.assertEqual(args.command, "activity")
        self.assertEqual(args.command_text, "swift test")

if __name__ == "__main__":
    unittest.main()
