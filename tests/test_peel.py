#!/usr/bin/env python3
"""Peel journal bridge: read-only reads of the catalog + spool tail, compact
derivation per closed 15-minute bucket, noise filters, dedupe cursor, batched
push with a bearer token, connect/disconnect, launchd plist."""

from __future__ import annotations

import datetime as dt
import io
import json
import os
import sqlite3
import sys
import unittest
from pathlib import Path
from unittest import mock

PROJECT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_DIR))

from _helpers import BaseDirTestCase  # noqa: E402
import file_memory_peel as peel  # noqa: E402
from file_memory_config import _resolve_base_dir  # noqa: E402
from file_memory_storage_schema import ensure_db  # noqa: E402

UTC = dt.timezone.utc
T0 = dt.datetime(2026, 9, 27, 10, 0, tzinfo=UTC)          # a fixed "now" for derivation tests


def ev(at, type_, source="list-native", inferred=False, **kw):
    e = {"uuid": kw.pop("uuid", f"u-{at.isoformat()}-{type_}-{kw.get('app', '')}-{kw.get('doc_path', '')}"),
         "source": source, "type": type_, "at": at, "app": None, "doc_path": None, "project_path": None,
         "window_title": None, "inferred": inferred, "payload": {}}
    e.update(kw)
    return e


class DeriveTests(unittest.TestCase):
    def test_files_apps_shell_become_closed_bucket_rows(self):
        home = str(Path.home())
        repo = os.path.join(home, "kist-site")
        events = []
        b = dt.datetime(2026, 9, 27, 9, 0, tzinfo=UTC)
        for i in range(4):                                          # 4 edits of 3 files in a repo bucket
            events.append(ev(b + dt.timedelta(minutes=i), "file_changed", doc_path=f"{repo}/api/f{i % 3}.py", project_path=repo))
        events.append(ev(b + dt.timedelta(minutes=5), "file_changed", doc_path=f"{repo}/api/notes.py.tmp.123", project_path=repo))
        events.append(ev(b + dt.timedelta(minutes=6), "file_changed", doc_path=f"{home}/Library/Caches/x.db"))   # noise
        events.append(ev(b + dt.timedelta(minutes=7), "file_changed", doc_path="/private/tmp/y"))                 # noise
        events.append(ev(b + dt.timedelta(minutes=8), "file_changed", doc_path=f"{home}/Downloads/paper.pdf"))     # unattached → Downloads
        for i in range(30):                                         # 30 snapshots × 5 s = 150 s of Xcode
            events.append(ev(b + dt.timedelta(seconds=5 * i), "snapshot", app="Xcode", uuid=f"s{i}"))
        for i in range(5):                                          # 25 s of Finder: below the minute floor
            events.append(ev(b + dt.timedelta(seconds=5 * i), "snapshot", app="Finder", uuid=f"f{i}"))
        events.append(ev(b + dt.timedelta(minutes=2), "command_start", source="list-shell", doc_path=repo,
                         payload={"command": "git · sha256:abc", "command_id": "c1"}))
        events.append(ev(b + dt.timedelta(minutes=3), "command_start", source="list-shell", doc_path=repo,
                         payload={"command": "npm run check", "command_id": "c2"}))
        # an OPEN bucket (ends after `until`) must not be emitted yet
        events.append(ev(dt.datetime(2026, 9, 27, 9, 50, tzinfo=UTC), "file_changed", doc_path=f"{repo}/late.py", project_path=repo))
        out = peel.derive(events, [], until=dt.datetime(2026, 9, 27, 9, 58, tzinfo=UTC))
        by_kind = {}
        for o in out:
            by_kind.setdefault(o["kind"], []).append(o)
        files = sorted(by_kind["files"], key=lambda o: o["text"])
        self.assertEqual([f["text"] for f in files], ["Edited 1 file in Downloads", "Edited 4 files in kist-site"])
        ks = files[1]
        self.assertEqual((ks["at"], ks["project"], ks["meta"]["count"], ks["meta"]["files"], ks["meta"]["repo"]),
                         ("2026-09-27T09:00:00Z", "kist-site", 5, 4, True))
        self.assertEqual(ks["refs"], ["api/f0.py", "api/f1.py", "api/f2.py"], "temp names are counted but never listed")
        self.assertEqual((files[0]["project"], files[0]["meta"]["repo"]), ("Downloads", False))
        self.assertEqual([(a["text"], a["meta"]["seconds"]) for a in by_kind["app"]], [("Xcode · 2 min", 150)])
        self.assertEqual([s["text"] for s in by_kind["shell"]], ["2 commands in kist-site (git, npm)"])
        self.assertNotIn("Library", json.dumps(out)); self.assertNotIn("/private/tmp", json.dumps(out))
        self.assertFalse(any("late.py" in json.dumps(o) for o in out), "open bucket held back")
        self.assertEqual([o["at"] for o in out], sorted(o["at"] for o in out), "oldest first")

    def test_bulk_terminal_commit_capture_rows(self):
        b = dt.datetime(2026, 9, 27, 8, 0, tzinfo=UTC)
        repo = "/Users/someone/ioq3"
        events = [ev(b + dt.timedelta(seconds=i), "file_changed", doc_path=f"{repo}/src/f{i}.c", project_path=repo, uuid=f"b{i}") for i in range(250)]
        events.append(ev(b, "session", source="list-terminal", inferred=True, project_path="/Users/someone/kist-site",
                         payload={"project": "kist-site", "branch": "main", "summary": "built the journal", "last_ts": "2026-09-27T08:20:00Z",
                                  "human_messages": 12, "tool_uses": 40}))
        events.append(ev(b, "session2", source="list-terminal", inferred=True, project_path="/Users/someone/x",
                         payload={"project": "x", "summary": "still going", "last_ts": "2026-09-27T09:59:00Z"}))
        events.append(ev(b + dt.timedelta(minutes=1), "inferred_activity", source="list-reconstruction", inferred=True, project_path=repo,
                         payload={"basis": "git", "commit": "abcdef1234567890", "subject": "fix: renderer"}))
        entries = [{"id": 7, "file_path": "/Users/someone/Documents/plan.md", "summary": "the plan", "at": b + dt.timedelta(minutes=2)}]
        out = peel.derive(events, entries, until=T0)
        texts = [o["text"] for o in out]
        self.assertIn("250 files changed in ioq3 (bulk, likely automated)", texts)
        self.assertIn("Claude Code in kist-site (main): built the journal", texts)
        self.assertNotIn("still going", json.dumps(out), "a session whose last_ts is after `until` waits")
        self.assertIn("Committed to ioq3: fix: renderer", texts)
        self.assertIn("Captured plan.md: the plan", texts)
        term = next(o for o in out if o["kind"] == "terminal")
        self.assertEqual((term["at"], term["project"], term["meta"]), ("2026-09-27T08:20:00Z", "kist-site", {"messages": 12, "tool_uses": 40}))
        commit = next(o for o in out if o["kind"] == "commit")
        self.assertEqual(commit["refs"], ["abcdef123456"])

    def test_time_helpers(self):
        self.assertEqual(peel.bucket_start(dt.datetime(2026, 9, 27, 9, 44, 59, tzinfo=UTC)), dt.datetime(2026, 9, 27, 9, 30, tzinfo=UTC))
        self.assertEqual(peel.spool_utc("2026-09-27T09:44:59.123Z"), dt.datetime(2026, 9, 27, 9, 44, 59, 123000, tzinfo=UTC))
        self.assertIsNone(peel.spool_utc("nope"))
        local = peel.local_naive_to_utc("2026-09-27T05:44:59.123")
        self.assertEqual(local, dt.datetime(2026, 9, 27, 5, 44, 59, 123000).astimezone().astimezone(UTC))
        self.assertTrue(peel.is_noise_path("/Users/x/Library/Caches/a")); self.assertTrue(peel.is_noise_path("/Users/x/p/node_modules/a.js"))
        self.assertTrue(peel.is_noise_path("/Users/x/p/.git/HEAD")); self.assertFalse(peel.is_noise_path("/Users/x/p/src/a.js"))
        self.assertTrue(peel.is_temp_name("/a/b.swift.tmp.12")); self.assertTrue(peel.is_temp_name("/a/.DS_Store")); self.assertFalse(peel.is_temp_name("/a/b.swift"))
        self.assertEqual(peel.project_label(str(Path.home() / "Documents/x.md"), None), "Documents")
        self.assertEqual(peel.project_label("/Volumes/D/x.md", None), None)
        self.assertEqual(peel.project_label("/Users/x/repo/a.py", "/Users/x/repo"), "repo")


class StoreReadTests(BaseDirTestCase):
    """Real LIST stores in a throwaway base dir: catalog rows (local-naive time) + spool tail (UTC)."""

    def _seed(self):
        conn = ensure_db()
        local = lambda t: t.astimezone().replace(tzinfo=None).isoformat(timespec="milliseconds")  # noqa: E731
        now = dt.datetime(2026, 9, 27, 9, 30, tzinfo=UTC)
        rows = [("u1", "list-native", "file_changed", local(now - dt.timedelta(minutes=40)), None, "/Users/x/repo/a.py", "/Users/x/repo", 0, "{}"),
                ("u2", "list-shell", "command_start", local(now - dt.timedelta(minutes=39)), None, "/Users/x/repo", None, 0, json.dumps({"command": "git · sha256:1"})),
                ("u3", "list-native", "file_changed", local(now - dt.timedelta(days=3)), None, "/Users/x/repo/old.py", "/Users/x/repo", 0, "{}")]
        conn.executemany("INSERT INTO activity_events (event_uuid, source, event_type, occurred_at, app, doc_path, project_path, inferred, payload, created_at) "
                         "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, '2026-09-27T05:30:00')", rows)
        conn.execute("INSERT INTO files (file_path, indexed_at, last_seen_at) VALUES (?, 'x', 'x')", ("/Users/x/Documents/plan.md",))
        conn.execute("INSERT INTO entries (file_path, summary, saved_at) VALUES (?, ?, ?)",
                     ("/Users/x/Documents/plan.md", "the plan", local(now - dt.timedelta(minutes=30))))
        spool = _resolve_base_dir() / "activity" / "activity-events.jsonl"
        spool.parent.mkdir(parents=True, exist_ok=True)
        loaded = json.dumps({"event_uuid": "u1", "source": "list-native", "event_type": "file_changed",
                             "occurred_at": (now - dt.timedelta(minutes=40)).strftime("%Y-%m-%dT%H:%M:%S.000Z"), "doc_path": "/Users/x/repo/a.py"}) + "\n"
        pending = [json.dumps({"event_uuid": f"s{i}", "source": "list-native", "event_type": "snapshot", "app": "Xcode",
                               "occurred_at": (now - dt.timedelta(minutes=20) + dt.timedelta(seconds=5 * i)).strftime("%Y-%m-%dT%H:%M:%S.000Z")})
                   for i in range(20)]
        pending.append(json.dumps({"event_uuid": "w1", "source": "list-windows", "event_type": "file_changed", "occurred_at": "2026-09-27T09:12:00.000Z"}))
        pending.append("not json\n".strip())
        spool.write_text(loaded + "\n".join(pending) + "\n", encoding="utf-8")
        conn.execute("INSERT INTO activity_ingest_state (stream_path, byte_offset, updated_at) VALUES (?, ?, ?)",
                     (str(spool), len(loaded.encode()), "2026-09-27T09:00:00"))
        conn.commit()
        conn.close()
        return now

    def test_collect_reads_catalog_and_spool_tail_read_only(self):
        now = self._seed()
        start, until = now - dt.timedelta(hours=2), peel.closed_before(now)
        events, entries, info = peel.collect(start, until)
        self.assertEqual(info["catalog"], True); self.assertEqual(info["catalog_rows"], 2, "the 3-day-old row is outside the window")
        self.assertEqual(info["spool_rows"], 20, "u1 is already in the catalog; list-windows and garbage are skipped")
        self.assertEqual(sorted(e["uuid"] for e in events)[:3], ["s0", "s1", "s10"])
        self.assertEqual(len(entries), 1)
        out = peel.derive(events, entries, until=until)
        self.assertEqual({o["kind"] for o in out}, {"files", "shell", "app", "capture"})
        app = next(o for o in out if o["kind"] == "app")
        self.assertEqual(app["text"], "Xcode · 2 min")
        # the catalog was not touched
        catalog = _resolve_base_dir() / "catalog.sqlite"
        ro = peel.open_catalog_ro()
        with self.assertRaises(sqlite3.OperationalError):
            ro.execute("INSERT INTO activity_ingest_state (stream_path, byte_offset, updated_at) VALUES ('x', 1, 'y')")
        ro.close()
        self.assertTrue(catalog.exists())

    def test_spool_without_offset_reads_a_bounded_tail(self):
        spool = _resolve_base_dir() / "activity" / "activity-events.jsonl"
        spool.parent.mkdir(parents=True, exist_ok=True)
        row = json.dumps({"event_uuid": "z", "source": "list-native", "event_type": "snapshot", "app": "A", "occurred_at": "2026-09-27T09:00:00.000Z"}) + "\n"
        spool.write_text(row * 50, encoding="utf-8")
        got = peel.spool_events(spool, None, dt.datetime(2026, 9, 27, 8, tzinfo=UTC), dt.datetime(2026, 9, 27, 10, tzinfo=UTC), set())
        self.assertEqual(len(got), 50)
        got = peel.spool_events(spool, len(row) * 48, dt.datetime(2026, 9, 27, 8, tzinfo=UTC), dt.datetime(2026, 9, 27, 10, tzinfo=UTC), set())
        self.assertEqual(len(got), 2, "the loader's offset is line-aligned: every row after it is new")
        got = peel.spool_events(spool, len(row) * 48 + 5, dt.datetime(2026, 9, 27, 8, tzinfo=UTC), dt.datetime(2026, 9, 27, 10, tzinfo=UTC), set())
        self.assertEqual(len(got), 1, "a mid-line offset (tail cut) skips the partial line, then reads the rest")


class SyncTests(BaseDirTestCase):
    def setUp(self):
        super().setUp()
        self.secrets = self.tmp / "secrets"
        self.env = mock.patch.dict(os.environ, {"LIST_SECRETS_DIR": str(self.secrets), "PEEL_BASE_URL": "https://peel.test", "PEEL_DEVICE_TOKEN": ""})
        self.env.start()
        self.addCleanup(self.env.stop)

    def fake_opener(self, responses):
        calls = []

        class R:
            def __init__(self, status, body): self.status, self._b = status, json.dumps(body).encode()
            def read(self): return self._b
            def __enter__(self): return self
            def __exit__(self, *a): return False

        def opener(req, timeout=0):
            calls.append((req.full_url, req.get_method(), req.headers.get("Authorization"), json.loads(req.data) if req.data else None))
            status, body = responses.pop(0)
            if status >= 400:
                raise __import__("urllib.error").error.HTTPError(req.full_url, status, "x", {}, io.BytesIO(json.dumps(body).encode()))
            return R(status, body)
        return opener, calls

    def test_connect_stores_token_0600_after_health_check(self):
        opener, calls = self.fake_opener([(200, {"ok": True, "email": "ada@example.com", "device": "LIST Desktop"})])
        with mock.patch.object(peel.urllib.request, "urlopen", opener):
            args = type("A", (), {"action": "connect", "token": "peel_dt_" + "x" * 40, "base_url": None})()
            with mock.patch("sys.stdout", new_callable=io.StringIO) as out:
                peel.cmd_peel(args)
        self.assertIn("Connected to https://peel.test as ada@example.com", out.getvalue())
        self.assertEqual(calls[0][:3], ("https://peel.test/api/me?op=health", "GET", "Bearer peel_dt_" + "x" * 40))
        p = peel.token_path()
        self.assertEqual(oct(p.stat().st_mode & 0o777), "0o600")
        self.assertEqual(peel.load_token(), "peel_dt_" + "x" * 40)
        with self.assertRaises(ValueError):
            peel.cmd_peel(type("A", (), {"action": "connect", "token": "nope", "base_url": None})())
        peel.cmd_peel(type("A", (), {"action": "disconnect"})())
        self.assertIsNone(peel.load_token())

    def test_sync_pushes_in_batches_and_advances_the_cursor(self):
        peel.save_token("peel_dt_" + "t" * 40)
        now = dt.datetime(2026, 9, 27, 10, 0, tzinfo=UTC)
        b = dt.datetime(2026, 9, 27, 8, 0, tzinfo=UTC)
        events = [ev(b + dt.timedelta(seconds=i), "file_changed", doc_path=f"/Users/x/repo{i}/a.py", project_path=f"/Users/x/repo{i}", uuid=f"e{i}")
                  for i in range(peel.BATCH + 5)]                    # 205 projects touched in ONE closed bucket → 205 rows
        responses = [(200, {"accepted": peel.BATCH, "duplicates": 0, "rejected_total": 0}), (200, {"accepted": 5, "duplicates": 0, "rejected_total": 0})]
        opener, calls = self.fake_opener(responses)
        with mock.patch.object(peel, "collect", return_value=(events, [], {"catalog": True, "catalog_rows": len(events), "spool_rows": 0, "spool_offset": 1})):
            r = peel.sync(now=now, opener=opener)
        self.assertEqual((r["derived"], r["new"], r["batches"], r["accepted"]), (peel.BATCH + 5, peel.BATCH + 5, 2, peel.BATCH + 5))
        self.assertEqual(calls[0][0], "https://peel.test/api/me?op=observations"); self.assertEqual(calls[0][2], "Bearer peel_dt_" + "t" * 40)
        self.assertEqual(calls[0][3]["source"], "list-desktop"); self.assertEqual(len(calls[0][3]["observations"]), peel.BATCH)
        state = peel.load_state()
        self.assertEqual(state["cursor_at"], "2026-09-27T09:45:00Z", "cursor = the bucket holding `until` (10:00 − 2 min)")
        self.assertEqual(len(state["pushed"]), peel.BATCH + 5)
        # the same events again: everything is remembered, nothing is pushed
        opener2, calls2 = self.fake_opener([])
        with mock.patch.object(peel, "collect", return_value=(events, [], {"catalog": True, "catalog_rows": 0, "spool_rows": 0, "spool_offset": 1})):
            r2 = peel.sync(now=now, opener=opener2)
        self.assertEqual((r2["new"], calls2), (0, []))
        # a revoked token stops the run, keeps the cursor, and says why
        opener3, _ = self.fake_opener([(401, {"code": "bad_device_token", "error": "that device token is not valid"})])
        fresh = [ev(dt.datetime(2026, 9, 27, 9, 30, tzinfo=UTC), "file_changed", doc_path="/Users/x/new/a.py", project_path="/Users/x/new", uuid="n1")]
        with mock.patch.object(peel, "collect", return_value=(fresh, [], {"catalog": True, "catalog_rows": 1, "spool_rows": 0, "spool_offset": 1})):
            r3 = peel.sync(now=now + dt.timedelta(minutes=30), opener=opener3)
        self.assertIn("revoked", r3["error"]); self.assertEqual(peel.load_state()["cursor_at"], "2026-09-27T09:45:00Z")
        # dry run needs no token and pushes nothing
        peel.token_path().unlink()
        with mock.patch.object(peel, "collect", return_value=(fresh, [], {"catalog": True, "catalog_rows": 1, "spool_rows": 0, "spool_offset": 1})):
            r4 = peel.sync(now=now + dt.timedelta(minutes=30), dry_run=True, opener=opener3)
        self.assertEqual(r4["observations"][0]["text"], "Edited 1 file in new")
        with self.assertRaises(ValueError):
            peel.sync(now=now, opener=opener3)

    def test_agent_plist_shape(self):
        p = peel._agent_plist(900)
        self.assertEqual(p["Label"], "com.list.peel-sync"); self.assertEqual(p["StartInterval"], 900)
        self.assertEqual(p["ProgramArguments"][-2:], ["peel", "sync"]); self.assertTrue(p["ProgramArguments"][1].endswith("file_memory.py"))
        self.assertEqual(peel._agent_plist(10)["StartInterval"], 300, "never more often than every five minutes")
        self.assertEqual(p["EnvironmentVariables"]["FILE_MEMORY_BASE_DIR"], str(_resolve_base_dir()))


if __name__ == "__main__":
    unittest.main()
