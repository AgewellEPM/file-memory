#!/usr/bin/env python3
"""Terminal-conversation collector: Claude Code transcripts feed the journal."""

from __future__ import annotations

import json
import os
import sys
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_DIR))

from _helpers import BaseDirTestCase  # noqa: E402
import file_memory_activity as activity  # noqa: E402
import file_memory_journal  # noqa: E402
import file_memory_providers as providers  # noqa: E402
from file_memory_storage import ensure_db  # noqa: E402


class TestTerminalCollector(BaseDirTestCase):
    """The journal's blind spot: work done in terminal (Claude Code) sessions.

    Fixtures are synthetic JSONL transcripts in a throwaway projects dir; no
    real ~/.claude or local model is ever touched.
    """

    def setUp(self) -> None:
        super().setUp()
        import file_memory_activity as activity

        self.activity = activity
        activity.save_activity_settings({"conversation_capture": "summarized"})
        self.projects = self.tmp / "claude" / "projects" / "-Users-tester-proj"
        self.projects.mkdir(parents=True, exist_ok=True)
        # Point the collector at the fixture dir so the journal path stays hermetic.
        self._prev_projects_env = os.environ.get("FILE_MEMORY_CLAUDE_PROJECTS")
        os.environ["FILE_MEMORY_CLAUDE_PROJECTS"] = str(self.projects.parent)

    def tearDown(self) -> None:
        if self._prev_projects_env is None:
            os.environ.pop("FILE_MEMORY_CLAUDE_PROJECTS", None)
        else:
            os.environ["FILE_MEMORY_CLAUDE_PROJECTS"] = self._prev_projects_env
        super().tearDown()

    def _write_session(self, name: str, records: list) -> Path:
        path = self.projects.parent / "-Users-tester-proj" / f"{name}.jsonl"
        path.write_text(
            "\n".join(json.dumps(r) for r in records) + "\n", encoding="utf-8"
        )
        return path

    def _human(self, sid, ts, text, **extra):
        rec = {"type": "user", "sessionId": sid, "timestamp": ts, "cwd": "/Users/tester/proj",
               "gitBranch": "main", "message": {"role": "user", "content": text}}
        rec.update(extra)
        return rec

    def _assistant(self, sid, ts, blocks):
        return {"type": "assistant", "sessionId": sid, "timestamp": ts,
                "cwd": "/Users/tester/proj", "gitBranch": "main",
                "message": {"role": "assistant", "content": blocks}}

    def _sessions(self, day):
        import file_memory_terminal as t
        return t.collect_day_sessions(day, projects_dir=self.projects.parent)

    def test_parses_human_intents_and_filters_noise(self) -> None:
        import datetime as dt
        day = dt.date(2026, 8, 15)
        base = "2026-08-15T15:00:00.000Z"
        self._write_session("s1", [
            self._human("s1", base, "add terminal capture to the journal"),
            self._assistant("s1", "2026-08-15T15:00:05.000Z",
                            [{"type": "tool_use", "name": "Bash", "input": {}}]),
            # A tool_result user turn is NOT a human intent.
            self._human("s1", "2026-08-15T15:00:06.000Z",
                        [{"type": "tool_result", "content": "ok"}]),
            # An injected system prompt is NOT a human intent.
            self._human("s1", "2026-08-15T15:00:07.000Z", "[system]\nyou are a helper"),
            # A sidechain sub-agent turn is NOT a human intent.
            self._human("s1", "2026-08-15T15:00:08.000Z", "internal", isSidechain=True),
            self._human("s1", "2026-08-15T15:00:09.000Z", "now run the tests"),
        ])
        sessions = self._sessions(day)
        self.assertEqual(len(sessions), 1)
        agg = sessions[0]
        self.assertEqual(agg["human_messages"], 2)
        self.assertEqual(agg["tool_uses"], 1)
        self.assertEqual(agg["intents"],
                         ["add terminal capture to the journal", "now run the tests"])
        self.assertEqual(agg["project_path"], "/Users/tester/proj")

    def test_harness_blobs_are_not_human_intent(self) -> None:
        import datetime as dt
        day = dt.date(2026, 8, 15)
        # A pasted task-notification / reminder must not become the session intent.
        self._write_session("noise", [
            self._human("noise", "2026-08-15T10:00:00.000Z",
                        "<task-notification>\n<task-id>abc</task-id> done"),
            self._assistant("noise", "2026-08-15T10:00:01.000Z", [{"type": "text", "text": "ok"}]),
            self._human("noise", "2026-08-15T10:00:02.000Z", "fix the drag and drop panel"),
        ])
        sessions = self._sessions(day)
        self.assertEqual(len(sessions), 1)
        self.assertEqual(sessions[0]["intents"], ["fix the drag and drop panel"])

    def test_session_without_human_prompt_is_dropped(self) -> None:
        import datetime as dt
        day = dt.date(2026, 8, 15)
        # Headless researcher call: only a system prompt + assistant reply.
        self._write_session("headless", [
            self._human("h1", "2026-08-15T10:00:00.000Z", "[system]\nresearch this"),
            self._assistant("h1", "2026-08-15T10:00:01.000Z", [{"type": "text", "text": "done"}]),
        ])
        self.assertEqual(self._sessions(day), [])

    def test_records_idempotent_upsert(self) -> None:
        import datetime as dt
        import file_memory_terminal as t
        day = dt.date(2026, 8, 15)
        self._write_session("s2", [
            self._human("s2", "2026-08-15T12:00:00.000Z", "build the collector"),
            self._assistant("s2", "2026-08-15T12:00:01.000Z", [{"type": "text", "text": "ok"}]),
        ])
        conn = ensure_db()
        r1 = t.record_terminal_markers(conn, day, summarize=False,
                                       projects_dir=self.projects.parent)
        r2 = t.record_terminal_markers(conn, day, summarize=False,
                                       projects_dir=self.projects.parent)
        self.assertEqual(r1["recorded"], 1)
        self.assertEqual(r2["recorded"], 1)
        rows = conn.execute(
            "SELECT COUNT(*) FROM activity_events WHERE source='list-terminal'"
        ).fetchone()[0]
        self.assertEqual(rows, 1)  # upsert, not a duplicate

    def test_off_mode_records_nothing(self) -> None:
        import datetime as dt
        import file_memory_terminal as t
        self.activity.save_activity_settings({"conversation_capture": "off"})
        day = dt.date(2026, 8, 15)
        self._write_session("s3", [
            self._human("s3", "2026-08-15T12:00:00.000Z", "should not be captured"),
            self._assistant("s3", "2026-08-15T12:00:01.000Z", [{"type": "text", "text": "ok"}]),
        ])
        conn = ensure_db()
        report = t.record_terminal_markers(conn, day, projects_dir=self.projects.parent)
        self.assertEqual(report["mode"], "off")
        rows = conn.execute(
            "SELECT COUNT(*) FROM activity_events WHERE source='list-terminal'"
        ).fetchone()[0]
        self.assertEqual(rows, 0)

    def test_counts_mode_stores_no_intent_text(self) -> None:
        import datetime as dt
        import file_memory_terminal as t
        self.activity.save_activity_settings({"conversation_capture": "counts"})
        day = dt.date(2026, 8, 15)
        secret = "my api key is sk-supersecret-should-never-persist"
        self._write_session("s4", [
            self._human("s4", "2026-08-15T12:00:00.000Z", secret),
            self._assistant("s4", "2026-08-15T12:00:01.000Z", [{"type": "text", "text": "ok"}]),
        ])
        conn = ensure_db()
        t.record_terminal_markers(conn, day, projects_dir=self.projects.parent)
        payload = conn.execute(
            "SELECT payload FROM activity_events WHERE source='list-terminal'"
        ).fetchone()[0]
        self.assertNotIn("supersecret", payload)
        data = json.loads(payload)
        self.assertEqual(data["summary"], "")
        self.assertEqual(data["summary_source"], "counts")
        self.assertEqual(data["human_messages"], 1)

    def test_summarized_falls_back_to_redacted_without_model(self) -> None:
        import datetime as dt
        import file_memory_terminal as t
        day = dt.date(2026, 8, 15)
        self._write_session("s5", [
            self._human("s5", "2026-08-15T12:00:00.000Z", "wire the journal narrative"),
            self._assistant("s5", "2026-08-15T12:00:01.000Z", [{"type": "text", "text": "ok"}]),
        ])
        conn = ensure_db()
        # summarize=False never calls the model → redacted fallback, flagged pending.
        report = t.record_terminal_markers(conn, day, summarize=False,
                                           projects_dir=self.projects.parent)
        self.assertEqual(report["pending"], 1)
        data = json.loads(conn.execute(
            "SELECT payload FROM activity_events WHERE source='list-terminal'"
        ).fetchone()[0])
        self.assertEqual(data["summary_source"], "redacted-fallback")
        self.assertEqual(data["summary"], "wire the journal narrative")

    def test_summarized_uses_and_upgrades_model_summary(self) -> None:
        import datetime as dt
        import file_memory_terminal as t
        day = dt.date(2026, 8, 15)
        self._write_session("s6", [
            self._human("s6", "2026-08-15T12:00:00.000Z", "raw noisy pasted prompt text"),
            self._assistant("s6", "2026-08-15T12:00:01.000Z", [{"type": "text", "text": "ok"}]),
        ])
        conn = ensure_db()
        calls = []
        original = t._model_summary
        t._model_summary = lambda agg: (calls.append(agg["session_id"]) or "Clean neutral summary.")
        try:
            report = t.record_terminal_markers(conn, day, summarize=True,
                                               projects_dir=self.projects.parent)
            self.assertEqual(report["pending"], 0)
            self.assertEqual(calls, ["s6"])
            data = json.loads(conn.execute(
                "SELECT payload FROM activity_events WHERE source='list-terminal'"
            ).fetchone()[0])
            self.assertEqual(data["summary"], "Clean neutral summary.")
            self.assertEqual(data["summary_source"], "local-model")
            # Second fast pass reuses the cached summary — no model call.
            report2 = t.record_terminal_markers(conn, day, summarize=False,
                                                projects_dir=self.projects.parent)
            self.assertEqual(report2["pending"], 0)
            self.assertEqual(calls, ["s6"])  # not called again
        finally:
            t._model_summary = original

    def test_long_session_split_per_day(self) -> None:
        import datetime as dt
        import file_memory_terminal as t
        # One session with turns on two different local days.
        self._write_session("span", [
            self._human("span", "2026-08-15T20:00:00.000Z", "day one work"),
            self._assistant("span", "2026-08-15T20:00:01.000Z", [{"type": "text", "text": "ok"}]),
            self._human("span", "2026-08-16T09:00:00.000Z", "day two work"),
            self._assistant("span", "2026-08-16T09:00:01.000Z", [{"type": "text", "text": "ok"}]),
        ])
        d1 = self._sessions(dt.date(2026, 8, 15))
        d2 = self._sessions(dt.date(2026, 8, 16))
        self.assertEqual(len(d1), 1)
        self.assertEqual(len(d2), 1)
        self.assertEqual(d1[0]["intents"], ["day one work"])
        self.assertEqual(d2[0]["intents"], ["day two work"])
        # Distinct anchors per day, no collision.
        conn = ensure_db()
        t.record_terminal_markers(conn, dt.date(2026, 8, 15), summarize=False,
                                  projects_dir=self.projects.parent)
        t.record_terminal_markers(conn, dt.date(2026, 8, 16), summarize=False,
                                  projects_dir=self.projects.parent)
        rows = conn.execute(
            "SELECT COUNT(*) FROM activity_events WHERE source='list-terminal'"
        ).fetchone()[0]
        self.assertEqual(rows, 2)

    def test_journal_surfaces_terminal_sessions(self) -> None:
        import datetime as dt
        import file_memory_terminal as t
        from file_memory_journal import build_day_summary
        day = dt.date(2026, 8, 15)
        self._write_session("s7", [
            self._human("s7", "2026-08-15T12:00:00.000Z", "capture terminal work in the journal"),
            self._assistant("s7", "2026-08-15T12:00:01.000Z",
                            [{"type": "tool_use", "name": "Edit", "input": {}}]),
        ])
        conn = ensure_db()
        # The journal build has no projects_dir hook, so record explicitly first,
        # then confirm build_day_summary reflects the recorded anchors.
        t.record_terminal_markers(conn, day, summarize=False,
                                  projects_dir=self.projects.parent)
        summary = build_day_summary(conn, day)
        self.assertGreaterEqual(summary["terminal_session_count"], 1)
        self.assertIn("terminal session", summary["narrative"].lower())

    def test_capsule_judgment_sees_terminal_work(self) -> None:
        # The day's JUDGMENT (theme/status/decisions) must weigh terminal work,
        # not just captures and commits — that was the whole point.
        import file_memory_journal as journal
        import file_memory_providers as providers
        import datetime as dt
        captured = {}
        original = providers.complete_text
        providers.complete_text = lambda prompt, **kw: (captured.setdefault("prompt", prompt), ('{"theme":"t"}', "local"))[1]
        try:
            journal._capsule_ai(
                dt.date(2026, 8, 15), rows=[], learned=[], git_activity=[],
                terminal_sessions=[{"time": "14:00", "project": "list",
                                    "summary": "wired terminal capture into the journal"}],
            )
        finally:
            providers.complete_text = original
        self.assertIn("TERMINAL SESSIONS TODAY", captured["prompt"])
        self.assertIn("wired terminal capture into the journal", captured["prompt"])

    def test_markdown_renders_terminal_section(self) -> None:
        import file_memory_journal as journal
        import datetime as dt
        md = journal.compose_markdown(
            dt.date(2026, 8, 15), rows=[], capsule={}, learned=[], conversations=0,
            git_activity=[], terminal_sessions=[
                {"time": "09:30", "project": "list", "tool_uses": 12,
                 "summary": "investigated the AI model regression"}],
        )
        self.assertIn("TERMINAL", md)
        self.assertIn("investigated the AI model regression", md)
        self.assertIn("12 tool actions", md)
        # A pure-terminal day must NOT collapse to the empty-day message.
        self.assertNotIn("No files were created", md)

    def test_pure_terminal_day_still_judged(self) -> None:
        # No captures, no commits — only terminal work. write_journal must still
        # produce a capsule (gate fix) and a non-empty page.
        import file_memory_journal as journal
        import datetime as dt
        day = dt.date(2026, 8, 15)
        self._write_session("only", [
            self._human("only", "2026-08-15T11:00:00.000Z", "spent the whole day in the terminal"),
            self._assistant("only", "2026-08-15T11:00:01.000Z", [{"type": "text", "text": "ok"}]),
        ])
        calls = {}
        original = journal._capsule_ai
        def _fake_capsule(*a, **k):
            calls["hit"] = True
            return {"theme": "Terminal day"}
        journal._capsule_ai = _fake_capsule
        try:
            path, _entry = journal.write_journal(ensure_db(), day, use_ai=True)
        finally:
            journal._capsule_ai = original
        self.assertTrue(calls.get("hit"), "capsule judgment skipped on a pure-terminal day")
        text = path.read_text()
        self.assertIn("TERMINAL", text)
        self.assertNotIn("No files were created", text)

    def test_summary_cache_prune(self) -> None:
        import file_memory_terminal as t
        old = (__import__("datetime").datetime.now()
               - __import__("datetime").timedelta(days=200)).isoformat()
        fresh = __import__("datetime").datetime.now().isoformat()
        t._save_cache({
            "old-sid": {"content_hash": "a", "summary": "x", "updated": old},
            "new-sid": {"content_hash": "b", "summary": "y", "updated": fresh},
        })
        removed = t.prune_summary_cache(retention_days=90)
        self.assertEqual(removed, 1)
        cache = t._load_cache()
        self.assertIn("new-sid", cache)
        self.assertNotIn("old-sid", cache)

    def test_scheduler_plist_shape(self) -> None:
        import file_memory_terminal as t
        plist = t._terminal_agent_plist(interval=3600, days=2)
        self.assertEqual(plist["Label"], "com.list.terminal-scan")
        # Periodic (StartInterval), not a resident daemon (no KeepAlive).
        self.assertEqual(plist["StartInterval"], 3600)
        self.assertNotIn("KeepAlive", plist)
        args = plist["ProgramArguments"]
        self.assertIn("terminal-scan", args)
        self.assertIn("activity", args)
        self.assertEqual(args[0], "/usr/bin/python3")
        self.assertTrue(args[1].endswith("file_memory.py"))

if __name__ == "__main__":
    unittest.main()
