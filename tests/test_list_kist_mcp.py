"""Regression pins for the read-only LIST → Kist MCP server.

The founding regression: recent_observations for a project root with ZERO catalog
rows walked the entire activity_events table (ORDER BY over ~1M rows, no usable
index for the OR predicate), tripped _connect's three-second progress-handler
deadline, and surfaced as `sqlite3.OperationalError: interrupted` — so Kist
sessions in fresh workspaces saw "LIST · recent observations unavailable"
forever. The fix is an index-friendly `>= since` prefilter on BOTH catalog
queries; Python's exact `observed < since` filter remains the authority.
"""
import io
import json
import re
import sqlite3
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import list_kist_mcp as server


def _local_naive(instant):
    # The LIST ledger stores local civil times with millisecond precision.
    return instant.strftime("%Y-%m-%dT%H:%M:%S.") + "%03d" % (instant.microsecond // 1000)


class ListKistMCPBase(unittest.TestCase):
    def setUp(self):
        self.base = Path(tempfile.mkdtemp())
        self.project = Path(tempfile.mkdtemp()).resolve()
        self.other_project = Path(tempfile.mkdtemp()).resolve()
        conn = sqlite3.connect(self.base / "catalog.sqlite")
        conn.execute(
            "CREATE TABLE activity_events (id INTEGER PRIMARY KEY AUTOINCREMENT,"
            " event_uuid TEXT NOT NULL UNIQUE, source TEXT NOT NULL, event_type TEXT NOT NULL,"
            " occurred_at TEXT NOT NULL, app TEXT, doc_path TEXT, project_path TEXT,"
            " inferred INTEGER NOT NULL DEFAULT 0)")
        conn.execute(
            "CREATE TABLE entries (id TEXT PRIMARY KEY, file_path TEXT NOT NULL,"
            " summary TEXT NOT NULL, saved_at TEXT NOT NULL)")
        conn.commit()
        conn.close()

    def _add_activity(self, uuid, project, occurred_at, event_type="file_changed"):
        conn = sqlite3.connect(self.base / "catalog.sqlite")
        conn.execute(
            "INSERT INTO activity_events (event_uuid, source, event_type, occurred_at,"
            " app, doc_path, project_path, inferred) VALUES (?,?,?,?,?,?,?,0)",
            (uuid, "list-native", event_type, occurred_at, "TestApp",
             str(project / "notes.txt"), str(project)))
        conn.commit()
        conn.close()
        (project / "notes.txt").write_text("x")

    def _call(self, root, **arguments):
        arguments.setdefault("project_root", str(root))
        return server.recent_observations(self.base, arguments)


class ZeroMatchProjectRegression(ListKistMCPBase):
    """The captain-workspace failure: an unknown root must be an honest empty page."""

    def test_zero_match_root_returns_available_empty(self):
        # Table has rows, but none for this root — previously the deadline-tripping shape.
        self._add_activity("evt-other", self.other_project, _local_naive(datetime.now()))
        result = self._call(self.project)
        self.assertTrue(result["status"]["available"])
        self.assertEqual(result["status"]["returned"], 0)
        self.assertEqual(result["observations"], [])

    def test_matching_recent_rows_are_returned(self):
        self._add_activity("evt-mine", self.project,
                           _local_naive(datetime.now() - timedelta(hours=1)))
        result = self._call(self.project)
        self.assertEqual(result["status"]["returned"], 1)
        observation = result["observations"][0]
        self.assertEqual(observation["id"], "list:activity:evt-mine")
        self.assertEqual(observation["authority"], "advisory")
        self.assertFalse(observation["executable"])

    def test_python_since_filter_remains_the_authority(self):
        # Two days old passes the SQL prefilter (one-day slack) but must still be
        # excluded by the exact Python `observed < since` check.
        self._add_activity("evt-old", self.project,
                           _local_naive(datetime.now() - timedelta(days=2)))
        result = self._call(
            self.project,
            since=(datetime.now().astimezone() - timedelta(days=1)).isoformat())
        self.assertEqual(result["status"]["returned"], 0)


class BoundedQueryShapePins(unittest.TestCase):
    """Per-site pins: BOTH catalog queries carry the index-friendly time bound.

    A fix applied to one query and missed on the sibling is exactly the multi-site
    failure mode these name individually.
    """

    SITES = [
        ("activity_events query", r"FROM activity_events[^;]*?AND occurred_at >= \? "),
        ("entries query", r"FROM entries[^;]*?AND saved_at >= \? "),
    ]

    def test_every_catalog_query_is_time_bounded(self):
        source = Path(server.__file__).read_text()
        # The SQL is assembled from adjacent string literals; compare on the
        # concatenated form so the pin survives reformatting.
        collapsed = re.sub(r'"\s*\n?\s*"', "", source)
        for label, pattern in self.SITES:
            with self.subTest(site=label):
                self.assertRegex(collapsed, pattern,
                                 "%s lost its `>= since` prefilter — a zero-match root "
                                 "will walk the full table and trip the deadline" % label)


class ServeLoopSurvivesToolErrors(ListKistMCPBase):
    """A failing tool call must produce a JSON-RPC error AND leave the server serving."""

    def test_error_then_success_on_one_connection(self):
        bad = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                          "params": {"name": "recent_observations",
                                     "arguments": {"project_root": str(self.project),
                                                   "limit": 999}}})
        ping = json.dumps({"jsonrpc": "2.0", "id": 2, "method": "ping"})
        stdin = type("Stdin", (), {"buffer": io.BytesIO((bad + "\n" + ping + "\n").encode())})()
        stdout = io.StringIO()
        original_stdin, original_stdout = sys.stdin, sys.stdout
        sys.stdin, sys.stdout = stdin, stdout
        try:
            server.serve(self.base)
        finally:
            sys.stdin, sys.stdout = original_stdin, original_stdout
        responses = [json.loads(line) for line in stdout.getvalue().splitlines()]
        self.assertEqual(len(responses), 2)
        self.assertIn("error", responses[0])
        self.assertEqual(responses[1], {"jsonrpc": "2.0", "id": 2, "result": {}})


if __name__ == "__main__":
    unittest.main()
