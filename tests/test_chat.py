#!/usr/bin/env python3
"""Chat: conversations enter the graph."""

from __future__ import annotations

import argparse
import io
import json
import sys
import unittest
from datetime import date as _date
from unittest import mock
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_DIR))

from _helpers import BaseDirTestCase  # noqa: E402
import file_memory_chat  # noqa: E402
from file_memory_storage import ensure_db, remember_file  # noqa: E402


class TestChat(BaseDirTestCase):
    def test_one_shot_chat_grounds_persists_and_learns(self) -> None:
        conn = ensure_db()
        remember_file(
            conn, self.make_file("d2.txt"), "Diablo 2 render notes", "wine debugging",
            "perslis", "", 4, "gaming", "",
        )
        replies = iter([
            ("You were debugging Diablo 2 rendering under Wine.", "local"),
            ('["User is working on running Diablo 2 on macOS"]', "local"),
        ])
        with mock.patch.object(
            file_memory_chat, "chat_complete", side_effect=lambda *a, **k: next(replies)
        ), mock.patch("sys.stdout", io.StringIO()) as stdout:
            file_memory_chat.cmd_chat(argparse.Namespace(message=["what", "about", "diablo"]))

        conv = file_memory_chat._conversation_path(_date.today())
        self.assertTrue(conv.exists())
        text = conv.read_text()
        self.assertIn("what about diablo", text)
        self.assertIn("debugging Diablo 2", text)
        # Conversation remembered into the catalog.
        row = conn.execute(
            "SELECT COUNT(*) AS c FROM entries WHERE file_path=?", (str(conv),)
        ).fetchone()
        self.assertEqual(row["c"], 1)
        # Learned fact became a context node.
        node = conn.execute(
            "SELECT COUNT(*) AS c FROM memory_nodes WHERE node_type='context' AND label LIKE '%Diablo 2%'"
        ).fetchone()
        self.assertEqual(node["c"], 1)
        self.assertIn("learned about you", stdout.getvalue())

    def test_chat_degrades_when_model_unavailable(self) -> None:
        ensure_db()
        with mock.patch.object(file_memory_chat, "chat_complete", return_value=(None, None)), \
                mock.patch("sys.stdout", io.StringIO()) as stdout:
            file_memory_chat.cmd_chat(argparse.Namespace(message=["hello"]))
        self.assertIn("local model unavailable", stdout.getvalue())

    def test_memory_context_injected_into_model_messages(self) -> None:
        conn = ensure_db()
        remember_file(conn, self.make_file("x.txt"), "tax documents 2026", "filing",
                      "", "", 3, "taxes", "")
        captured: list = []

        def fake_chat(messages, **kwargs):
            captured.append([m["content"] for m in messages])
            return ("ok", "local")

        with mock.patch.object(file_memory_chat, "chat_complete", side_effect=fake_chat):
            messages = [{"role": "system", "content": "s"}]
            file_memory_chat.chat_turn(conn, messages, "taxes")
        self.assertTrue(any("tax documents 2026" in c for c in captured[0]))

    def test_project_question_has_grounded_fallback_without_model(self) -> None:
        conn = ensure_db()
        project = {
            "name": "kist-alpha", "path": "/tmp/kist-alpha",
            "source_path": "/tmp/kist-alpha/README.md",
            "synopsis": "Agent shell prototype", "branch": "main",
            "latest": "2026-08-10|Ship search", "tracked_file_count": 12,
            "git_state": "git repository",
            "folders": ["Sources", "Tests"], "folder_count": 2,
            "files": ["README.md", "Package.swift"], "top_level_file_count": 2,
        }
        with mock.patch("file_memory_git.discover_matching_projects", return_value=[project]), \
                mock.patch.object(file_memory_chat, "chat_complete", return_value=(None, None)):
            reply, sources = file_memory_chat.chat_turn(
                conn, [{"role": "system", "content": "s"}],
                "what were the kist projects",
            )
        self.assertIsNotNone(reply)
        self.assertIn("kist-alpha", reply)
        self.assertIn("Sources", reply)
        self.assertEqual(sources[0]["kind"], "project")

    def test_grounding_injects_terminal_history_without_written_journal(self) -> None:
        # The nightly journal file does NOT exist during the day. Chat must still
        # surface today's terminal (Claude Code) session history from the live
        # summary — the "no access to terminal connections history" gap.
        conn = ensure_db()
        from file_memory_journal import journal_path_for
        self.assertFalse(journal_path_for(_date.today()).exists())

        live = {
            "narrative": "Work centered on file_memory today.",
            "terminal_sessions": [
                {"time": "13:37", "project": "crt-dive-trip",
                 "summary": "cobol game app work", "tool_uses": 71},
            ],
            "active_time": "4h 15m", "coverage_percent": 99.9, "items_captured": 4,
        }
        with mock.patch("file_memory_journal.build_day_summary", return_value=live):
            grounding = file_memory_chat._todays_grounding(conn)
        self.assertIn("cobol game app work", grounding)
        self.assertIn("crt-dive-trip", grounding)
        self.assertIn("71 tool uses", grounding)
        self.assertIn("live activity summary", grounding)

    def test_grounding_includes_yesterday_when_message_asks(self) -> None:
        # "what did I do yesterday" must ground on yesterday, not only today.
        conn = ensure_db()
        from datetime import date as _d, timedelta

        def per_day(_conn, day):
            label = "TODAY-WORK" if day == _d.today() else "YESTERDAY-WORK"
            return {"narrative": label, "terminal_sessions": [], "active_time": "1h"}

        with mock.patch("file_memory_journal.build_day_summary", side_effect=per_day):
            g = file_memory_chat._todays_grounding(conn, "what did I do yesterday?")
        self.assertIn("YESTERDAY", g)
        self.assertIn("YESTERDAY-WORK", g)
        self.assertIn((_d.today() - timedelta(days=1)).isoformat(), g)

    def test_grounding_omits_yesterday_without_reference(self) -> None:
        conn = ensure_db()
        from datetime import date as _d

        def per_day(_conn, day):
            return {"narrative": "TODAY-ONLY" if day == _d.today() else "OTHER",
                    "terminal_sessions": [], "active_time": "1h"}

        with mock.patch("file_memory_journal.build_day_summary", side_effect=per_day):
            g = file_memory_chat._todays_grounding(conn, "what am I doing now?")
        self.assertIn("TODAY", g)
        self.assertNotIn("YESTERDAY", g)

    def test_grounding_reaches_the_model_as_a_system_message(self) -> None:
        conn = ensure_db()
        captured: list = []

        def fake_chat(messages, **kwargs):
            captured.append([m["content"] for m in messages])
            return ("ok", "local")

        live = {
            "narrative": "n", "active_time": "1h",
            "terminal_sessions": [
                {"time": "09:00", "project": "kist", "summary": "router fix",
                 "tool_uses": 5},
            ],
        }
        with mock.patch("file_memory_journal.build_day_summary", return_value=live), \
                mock.patch.object(file_memory_chat, "chat_complete", side_effect=fake_chat):
            file_memory_chat.cmd_chat(
                argparse.Namespace(message=["what", "did", "i", "do"], json=False)
            )
        self.assertTrue(any("router fix" in c for c in captured[0]))

    def test_grounding_falls_back_to_most_recent_written_journal(self) -> None:
        # If the live build yields nothing usable, chat still grounds on the
        # most recent written journal rather than going blind.
        conn = ensure_db()
        from file_memory_journal import _journal_dir
        _journal_dir().mkdir(parents=True, exist_ok=True)
        old = _journal_dir() / "2026-01-01.md"
        old.write_text("# Old journal\nShipped the invoice auditor.", encoding="utf-8")
        empty = {"narrative": "", "terminal_sessions": []}
        with mock.patch("file_memory_journal.build_day_summary", return_value=empty):
            grounding = file_memory_chat._todays_grounding(conn)
        self.assertIn("invoice auditor", grounding)
        self.assertIn("2026-01-01", grounding)

    def test_relative_day_phrases_do_not_overlap_count(self) -> None:
        # "day before yesterday" ALSO substring-matches "yesterday". A naive
        # per-phrase membership test injects BOTH offset 2 and offset 1, so the
        # model may answer from the wrong day. Longer phrases must win and
        # suppress the shorter phrase nested inside them.
        # Per-site assertions: name each phrase-site explicitly so a regression
        # tells us WHICH phrase broke without re-deriving the bug.
        def offsets(msg: str) -> set:
            return {n for _day, n in file_memory_chat._referenced_past_days(msg)}

        # SITE "day before yesterday": the nested "yesterday" must NOT leak in.
        self.assertEqual(
            offsets("what did I do the day before yesterday?"), {2},
            "day before yesterday must yield ONLY {2}, not {1, 2}",
        )
        # SITE "yesterday": plain yesterday still resolves to a single offset.
        self.assertEqual(
            offsets("what did I do yesterday?"), {1},
            "plain yesterday must yield {1}",
        )
        # SITE both-phrases: when the user genuinely names both distinct days,
        # both offsets survive (the longer match consumes only its own span).
        self.assertEqual(
            offsets("yesterday and the day before yesterday"), {1, 2},
            "both distinct days must yield {1, 2}",
        )
        # SITE "last night" (a separate offset-1 phrase) is unaffected.
        self.assertEqual(offsets("what shipped last night?"), {1})
        # SITE no-reference: nothing beyond today.
        self.assertEqual(offsets("what am I doing now?"), set())

    def test_interactive_turn_grounds_on_yesterday_when_message_asks(self) -> None:
        # In INTERACTIVE mode `one_shot` is empty, so grounding used to be
        # computed BEFORE any user input; a later "what did I do yesterday?"
        # never got yesterday's activity. Grounding must now refresh per turn
        # INSIDE exchange() from THIS turn's message. Per-site: the interactive
        # (input()-driven) path, distinct from the one-shot/bar path.
        conn = ensure_db()
        from datetime import date as _d, timedelta

        def per_day(_conn, day):
            label = "TODAY-WORK" if day == _d.today() else "YESTERDAY-WORK"
            return {"narrative": label, "terminal_sessions": [], "active_time": "1h"}

        captured: list = []

        def fake_chat(messages, **kwargs):
            captured.append([m["content"] for m in messages])
            return ("ok", "local")

        # Feed one interactive turn that names "yesterday", then EOF to end.
        inputs = iter(["what did I do yesterday?"])

        def fake_input(_prompt=""):
            try:
                return next(inputs)
            except StopIteration:
                raise EOFError

        with mock.patch("file_memory_journal.build_day_summary", side_effect=per_day), \
                mock.patch.object(file_memory_chat, "chat_complete", side_effect=fake_chat), \
                mock.patch("builtins.input", side_effect=fake_input), \
                mock.patch("sys.stdout", io.StringIO()):
            # No message => interactive REPL path (one_shot == "").
            file_memory_chat.cmd_chat(argparse.Namespace(message=[], json=False))

        self.assertTrue(captured, "the interactive turn never reached the model")
        turn = captured[0]
        # Yesterday's grounding reached the model for THIS interactive message.
        self.assertTrue(
            any("YESTERDAY-WORK" in c for c in turn),
            "interactive turn did not ground on yesterday",
        )
        self.assertTrue(
            any((_d.today() - timedelta(days=1)).isoformat() in c for c in turn),
            "interactive turn did not carry yesterday's date",
        )

    def test_interactive_grounding_message_has_no_marker_keys(self) -> None:
        # The per-turn grounding slot is tracked BY IDENTITY, not by a marker
        # key on the dict, so nothing extra leaks into the provider payload.
        conn = ensure_db()

        captured_dicts: list = []

        def fake_chat(messages, **kwargs):
            # Snapshot the exact dict key-shape the provider would serialize.
            captured_dicts.append([dict(m) for m in messages])
            return ("ok", "local")

        live = {"narrative": "n", "terminal_sessions": [], "active_time": "1h"}
        inputs = iter(["what did I do yesterday?"])

        def fake_input(_prompt=""):
            try:
                return next(inputs)
            except StopIteration:
                raise EOFError

        with mock.patch("file_memory_journal.build_day_summary", return_value=live), \
                mock.patch.object(file_memory_chat, "chat_complete", side_effect=fake_chat), \
                mock.patch("builtins.input", side_effect=fake_input), \
                mock.patch("sys.stdout", io.StringIO()):
            file_memory_chat.cmd_chat(argparse.Namespace(message=[], json=False))

        self.assertTrue(captured_dicts)
        for msg in captured_dicts[0]:
            self.assertEqual(
                set(msg.keys()), {"role", "content"},
                "message dict leaked non-wire keys into the provider payload",
            )

    def test_global_swift_search_routes_questions_to_file_results(self) -> None:
        source = (PROJECT_DIR / "bar" / "FileMemoryBar.swift").read_text()
        self.assertIn("runResearch(retrievalQuery)", source)
        self.assertIn('["research", query, "--json", "--limit", "40"]', source)
        self.assertIn('token.hasSuffix("find")', source)
        self.assertIn("tokens.count >= 8 && !looksLikePath", source)
        self.assertIn("Ask AI About This", source)
        self.assertIn("Ask a follow-up about these grounded files…", source)
        self.assertIn("researchFollowupSubmitted", source)
        self.assertIn("showMode(.files)", source)
        self.assertNotIn("composer.stringValue = query", source)
        self.assertIn("generation == self.daysReloadGeneration", source)

if __name__ == "__main__":
    unittest.main()
