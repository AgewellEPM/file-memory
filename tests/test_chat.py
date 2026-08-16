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
