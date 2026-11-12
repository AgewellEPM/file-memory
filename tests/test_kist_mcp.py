"""Read-only LIST/Kist boundary, exercised through real newline MCP too."""
from __future__ import annotations

import hashlib
import json
import os
import runpy
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
from datetime import datetime, timedelta, timezone
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_DIR))
from list_kist_mcp import recent_observations, status


class KistMCPTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name).resolve()
        self.base = self.root / "memory"
        self.base.mkdir()
        self.home = self.root / "home"
        self.home.mkdir()
        self.project = self.root / "project"
        self.project.mkdir()
        self.db = self.base / "catalog.sqlite"
        self.conn = sqlite3.connect(str(self.db))
        self.conn.executescript("""
        CREATE TABLE activity_events (id INTEGER PRIMARY KEY, event_uuid TEXT, event_type TEXT,
          occurred_at TEXT, app TEXT, doc_path TEXT, project_path TEXT, inferred INTEGER);
        CREATE TABLE entries (id INTEGER PRIMARY KEY, file_path TEXT, summary TEXT, saved_at TEXT);
        """)
        self.at = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat()

    def tearDown(self):
        self.conn.close()
        self.temp.cleanup()

    def add_entry(self, ident, path, summary="observed fixture", at=None):
        self.conn.execute("INSERT INTO entries VALUES(?,?,?,?)", (ident, str(path), summary, at or self.at))
        self.conn.commit()

    def read(self, **kwargs):
        return recent_observations(self.base, dict(project_root=str(self.project), **kwargs), observation_home=self.home)

    def test_scope_filters_secrets_feedback_and_symlink_escape(self):
        other = self.root / "project-other"
        other.mkdir()
        (self.project / "escape").symlink_to(other, target_is_directory=True)
        (self.project / "protected").symlink_to(self.project / ".kist", target_is_directory=True)
        for ident, path in enumerate([self.project / "good.swift", other / "outside.swift",
                                     self.project / ".env", self.project / ".kist/learning.json",
                                     self.project / "escape/leak.txt",
                                     self.project / "protected/learning.json"], 1):
            self.add_entry(ident, path)
        self.assertEqual([row["id"] for row in self.read()["observations"]], ["list:entry:1"])

    def test_event_time_redaction_hash_and_no_rejuvenation(self):
        self.add_entry(1, self.project / "good.swift", "password: verysecret API key=sk_12345678901234567890")
        before = self.db.read_bytes()
        row = self.read()["observations"][0]
        self.assertNotIn("verysecret", row["summary"])
        self.assertNotIn("12345678901234567890", row["summary"])
        self.assertEqual(datetime.fromisoformat(row["observed_at"]), datetime.fromisoformat(self.at).replace(microsecond=(datetime.fromisoformat(self.at).microsecond // 1000) * 1000))
        self.assertEqual(row["content_sha256"], hashlib.sha256(row["summary"].encode()).hexdigest())
        self.assertEqual(row, self.read()["observations"][0])
        self.assertEqual(before, self.db.read_bytes())
        self.assertEqual(row["actor_attribution"], "unknown")
        self.assertFalse(row["executable"])

    def test_unknown_and_future_clocks_are_omitted(self):
        self.add_entry(1, self.project / "a.swift", at="unknown")
        self.add_entry(2, self.project / "b.swift", at=(datetime.now(timezone.utc) + timedelta(days=1)).isoformat())
        self.assertFalse(self.read()["observations"])
        self.assertEqual(self.read()["status"]["skipped_invalid_timestamps"], 2)

    def test_activity_has_no_window_text_or_false_user_attribution(self):
        self.conn.execute("INSERT INTO activity_events VALUES(1,'event-1','file_modified',?,'Editor',?,?,0)",
                          (self.at, str(self.project / "a.swift"), str(self.project)))
        self.conn.execute("INSERT INTO activity_events VALUES(2,'event-2','file_modified',?,'Editor',?,?,1)",
                          (self.at, str(self.project / "inferred.swift"), str(self.project)))
        self.conn.commit()
        rows = self.read()["observations"]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["summary"], "LIST observed file modified in Editor: a.swift")
        self.assertEqual(rows[0]["actor_attribution"], "unknown")

    def test_spool_merges_live_events_deduplicates_catalog_and_omits_partial(self):
        activity = self.base / "activity"
        activity.mkdir()
        row = {"source": "list-native", "event_uuid": "event-1", "event_type": "file_changed",
               "occurred_at": self.at, "app": "Editor", "project_path": str(self.project),
               "doc_path": str(self.project / "a.swift")}
        spool = activity / "activity-events.jsonl"
        spool.write_text(json.dumps(row) + "\n" + '{"partial":')
        result = self.read()
        self.assertEqual(result["observations"][0]["id"], "list:activity:event-1")
        self.assertTrue(result["status"]["spool"]["partial_line_omitted"])
        self.conn.execute("INSERT INTO activity_events VALUES(1,'event-1','file_changed',?,'Editor',?,?,0)",
                          (self.at, row["doc_path"], str(self.project)))
        self.conn.commit()
        self.assertEqual(len(self.read()["observations"]), 1)
        row["app"] = "Different"
        spool.write_text(json.dumps(row) + "\n")
        self.assertFalse(self.read()["observations"])
        self.assertEqual(self.read()["status"]["conflicting_identities_omitted"], 1)

    def test_spool_rejects_unrelated_and_excluded_paths_before_resolving(self):
        activity = self.base / "activity"
        activity.mkdir()
        alias = self.root / "outside-alias"
        alias.symlink_to(self.project, target_is_directory=True)
        rejected = [Path("/Volumes/LIST-unrelated-fixture/project/file.swift"),
                    self.root / "project-other/file.swift", alias / "file.swift",
                    self.project / "../project/file.swift",
                    self.project / ".kist/learning.json", self.project / ".env.local",
                    self.project / "Secrets/key.txt", self.project / "credentials/key.txt"]
        rows = [{"source": "list-native", "event_uuid": "scope-{}".format(index),
                 "event_type": "file_changed", "occurred_at": self.at, "app": "Editor",
                 "project_path": str(self.project), "doc_path": str(path)}
                for index, path in enumerate(rejected)]
        # The project-only fallback must also avoid touching foreign paths.
        rows.append(dict(rows[0], event_uuid="foreign-project", doc_path=None,
                         project_path=str(rejected[0].parent)))
        rows.append(dict(rows[0], event_uuid="scope-good", doc_path=str(self.project / "good.swift")))
        (activity / "activity-events.jsonl").write_text("".join(json.dumps(row) + "\n" for row in rows))
        original_resolve = Path.resolve
        forbidden = set(rejected + [rejected[0].parent])
        resolved = []

        def guarded_resolve(path, *args, **kwargs):
            self.assertNotIn(path, forbidden, "Unrelated/excluded source paths must not be resolved")
            resolved.append(path)
            return original_resolve(path, *args, **kwargs)

        with mock.patch.object(Path, "resolve", guarded_resolve):
            result = self.read()
        self.assertTrue(result["status"]["spool"]["available"])
        self.assertEqual(result["status"]["spool"]["rows_scanned"], len(rows))
        self.assertEqual([row["id"] for row in result["observations"]], ["list:activity:scope-good"])
        self.assertIn(self.project / "good.swift", resolved)

    def test_spool_and_heartbeat_fail_closed_on_unsafe_paths(self):
        activity = self.base / "activity"
        activity.mkdir()
        target = self.root / "outside.jsonl"
        target.write_text('{}\n')
        (activity / "activity-events.jsonl").symlink_to(target)
        self.assertFalse(self.read()["status"]["spool"]["available"])
        (activity / "collector-heartbeat.json").write_text(json.dumps({
            "observed_at": datetime.now(timezone.utc).isoformat(), "status": "running"}))
        self.assertTrue(status(self.base, observation_home=self.home)["live_collector"]["fresh"])

    def test_bounded_limit_since_unknown_arguments_and_missing_database(self):
        self.add_entry(1, self.project / "a.swift")
        self.add_entry(2, self.project / "b.swift")
        self.assertEqual(len(self.read(limit=1)["observations"]), 1)
        self.assertFalse(self.read(since=datetime.now(timezone.utc).isoformat())["observations"])
        for params in ({"limit": 65}, {"limit": True}, {"ai": True}, {"base_dir": "/"}):
            with self.subTest(params=params), self.assertRaises(ValueError):
                self.read(**params)
        missing = self.root / "missing"
        self.assertFalse(status(missing, observation_home=self.home)["available"])
        self.assertFalse(missing.exists())

    def test_status_keeps_worker_observation_independent_of_catalog_availability(self):
        marker = {"state": "idle", "authority": "advisory", "executable": False, "accepted": False}
        missing = self.root / "missing"
        with mock.patch("file_memory_worker_observation.worker_observation_status", return_value=marker) as worker:
            value = status(missing, observation_home=self.home)
        worker.assert_called_once_with(home=self.home)
        self.assertFalse(value["available"])
        self.assertEqual(value["worker_observation"], marker)
        self.assertFalse(missing.exists())

    def test_status_adds_one_optional_inbox_read_without_changing_worker_or_recent_tool(self):
        marker = {"state": "idle", "authority": "advisory", "executable": False, "accepted": False}
        inbox = {"schema_version": 1, "state": "unavailable", "projects": [], "counts": None,
                 "authority": "advisory", "executable": False, "accepted": False}
        with mock.patch("file_memory_worker_observation.worker_observation_status", return_value=marker), \
                mock.patch("file_memory_suggestion_inbox.suggestion_inbox_status", return_value=inbox) as reader:
            self.read()
            reader.assert_not_called()
            value = status(self.base, observation_home=self.home)
        reader.assert_called_once_with(home=self.home)
        self.assertEqual(value["worker_observation"], marker)
        self.assertEqual(value["suggestion_inbox"], inbox)

    def test_real_stdio_readonly_tools_reject_mutation_and_survive(self):
        self.add_entry(1, self.project / "a.swift")
        requests = [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-03-26"}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "remember", "arguments": {}}},
            {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "recent_observations", "arguments": {"project_root": str(self.project)}}},
            {"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {"name": "status", "arguments": {}}},
        ]
        harness = ("import sys; from pathlib import Path; "
                   "sys.path.insert(0, sys.argv[1]); from list_kist_mcp import serve; "
                   "serve(Path(sys.argv[2]), observation_home=Path(sys.argv[3]))")
        process = subprocess.run([sys.executable, "-B", "-c", harness, str(PROJECT_DIR), str(self.base), str(self.home)],
                                 input="".join(json.dumps(item) + "\n" for item in requests), text=True,
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=10)
        self.assertEqual(process.returncode, 0, process.stderr)
        responses = [json.loads(line) for line in process.stdout.splitlines()]
        self.assertEqual([row["id"] for row in responses], [1, 2, 3, 4, 5])
        self.assertEqual({tool["name"] for tool in responses[1]["result"]["tools"]}, {"status", "recent_observations"})
        self.assertIn("error", responses[2])
        result = responses[3]["result"]
        self.assertEqual(json.loads(result["content"][0]["text"]), result["structuredContent"])
        self.assertEqual(len(result["structuredContent"]["observations"]), 1)
        worker = responses[4]["result"]["structuredContent"]["worker_observation"]
        self.assertEqual(worker["state"], "unknown")
        self.assertFalse(worker["worker"]["process_verified"])
        self.assertFalse(worker["executable"])
        inbox = responses[4]["result"]["structuredContent"]["suggestion_inbox"]
        self.assertEqual(inbox["state"], "unavailable")
        self.assertIsNone(inbox["counts"])
        self.assertFalse(inbox["executable"])

    def test_connection_setup_preserves_other_servers_and_refuses_conflicts(self):
        helper = runpy.run_path(str(PROJECT_DIR / "scripts/connect-kist-mcp.py"))
        config = self.root / "mcp.json"
        original = {"mcpServers": {"other": {"command": "/bin/true"}}, "custom": {"keep": True}}
        before = json.dumps(original).encode()
        config.write_bytes(before)
        result = helper["install"](config, self.base)
        after = json.loads(config.read_text())
        self.assertEqual(after["mcpServers"]["other"], original["mcpServers"]["other"])
        self.assertEqual(after["custom"], original["custom"])
        self.assertEqual(Path(result["backup"]).read_bytes(), before)
        self.assertEqual(Path(result["backup"]).stat().st_mode & 0o777, 0o600)
        self.assertFalse(helper["install"](config, self.base)["changed"])
        after["mcpServers"]["list"] = {"command": "/bin/false"}
        config.write_text(json.dumps(after))
        with self.assertRaises(ValueError):
            helper["install"](config, self.base)


if __name__ == "__main__":
    unittest.main()
