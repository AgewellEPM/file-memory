#!/usr/bin/env python3
"""Semantic filesystem layer."""

from __future__ import annotations

import argparse
import json
import sys
import unittest
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_DIR))

from _helpers import BaseDirTestCase  # noqa: E402
import file_memory_chat  # noqa: E402
from file_memory_storage import ensure_db, remember_file  # noqa: E402


class TestSemanticFilesystemLayer(BaseDirTestCase):
    def test_topics_people_and_explanation_share_one_graph(self) -> None:
        from file_memory_semantic import explain_file, semantic_facets

        conn = ensure_db()
        project = self.tmp / "project"
        project.mkdir()
        first = project / "brief.md"
        second = project / "plan.md"
        first.write_text("launch notes", encoding="utf-8")
        second.write_text("implementation", encoding="utf-8")
        remember_file(
            conn, first, "Windows compatibility brief", "project planning",
            "List Runtime", "", 4, "Windows,person:Ada,desktop", "",
        )
        remember_file(
            conn, second, "Windows implementation plan", "project planning",
            "List Runtime", "", 4, "Windows", "",
        )
        topics = semantic_facets(conn, "topics")["facets"]
        people = semantic_facets(conn, "people")["facets"]
        self.assertIn("Windows", {item["label"] for item in topics})
        self.assertNotIn("desktop", {item["label"].lower() for item in topics})
        self.assertIn("Ada", {item["label"] for item in people})
        explanation = explain_file(conn, str(first))
        self.assertEqual(explanation["project"], "List Runtime")
        self.assertEqual(explanation["people"], ["Ada"])
        self.assertTrue(any(item["path"] == str(second)
                            for item in explanation["related"]))
        self.assertTrue(explanation["evidence"])

    def test_directory_move_migrates_every_catalog_path(self) -> None:
        from file_memory_storage import migrate_path_tree

        conn = ensure_db()
        old = self.tmp / "old-project"
        old.mkdir()
        nested = old / "Sources"
        nested.mkdir()
        remembered = nested / "main.swift"
        remembered.write_text("print(1)", encoding="utf-8")
        remember_file(conn, remembered, "source", "test", "Mover", "", 3, "swift", "")
        new = self.tmp / "renamed-project"
        old.rename(new)
        migrate_path_tree(conn, old, new)
        expected = str(new / "Sources" / "main.swift")
        self.assertIsNotNone(conn.execute(
            "SELECT id FROM entries WHERE file_path=?", (expected,)
        ).fetchone())
        self.assertIsNotNone(conn.execute(
            "SELECT id FROM memory_nodes WHERE file_path=? AND status='active'", (expected,)
        ).fetchone())

    def test_grounded_chat_sources_become_durable_relations(self) -> None:
        from file_memory_chat import _remember_conversation

        conn = ensure_db()
        source = self.make_file("evidence.md", "important")
        remember_file(conn, source, "project evidence", "test", "Project A", "", 4, "", "")
        conversation = self.make_file("conversation.md", "you: explain it")
        entry_id = _remember_conversation(
            conn, conversation, "explain it",
            [{"file_path": str(source), "name": source.name, "summary": "evidence"}],
        )
        self.assertIsNotNone(entry_id)
        relation = conn.execute(
            "SELECT id FROM memory_relations WHERE relation='discussed_in' AND status='active'"
        ).fetchone()
        self.assertIsNotNone(relation)

    def test_retag_removes_stale_person_relationship(self) -> None:
        from file_memory_cli import cmd_tag
        from file_memory_semantic import semantic_facets

        conn = ensure_db()
        path = self.make_file("people.md", "notes")
        remember_file(conn, path, "notes", "test", "Project", "", 3, "person:Ada", "")
        self.assertIn("Ada", {item["label"] for item in semantic_facets(conn, "people")["facets"]})
        cmd_tag(argparse.Namespace(path=str(path), tags="person:Grace", finder_tags=False))
        people = {item["label"] for item in semantic_facets(conn, "people")["facets"]}
        self.assertIn("Grace", people)
        self.assertNotIn("Ada", people)

    def test_native_ui_exposes_semantic_and_safe_file_actions(self) -> None:
        source = (PROJECT_DIR / "bar" / "FileMemoryBar.swift").read_text()
        for marker in [
            "Why Is This Here?", "Quick Look", "Rename…", "Move To…",
            "Duplicate", "New Folder…", "Move to Trash…",
            "Undo Last File Action", 'loadFacets("topics"', 'loadFacets("people"',
            "Activity & Privacy Inspector", 'caption: "Observed"',
        ]:
            with self.subTest(marker=marker):
                self.assertIn(marker, source)

    def test_native_ui_uses_the_native_perslis_physical_bridge(self) -> None:
        source = (PROJECT_DIR / "bar" / "FileMemoryBar.swift").read_text()
        build = (PROJECT_DIR / "bar" / "build-filememory-bar.sh").read_text()
        for marker in [
            "View Screen", "Check Link", "COBOL Terminal", "PerslisBridgeViewer",
            "PerslisEstate", "PerslisTerminal", "vnc_port",
            "Authenticated bridge · observe-only · signed evidence",
        ]:
            with self.subTest(marker=marker):
                self.assertIn(marker, source + build)
        self.assertNotIn("Kist Work Agent", source)
        self.assertNotIn("WKWebView", source)
        self.assertNotIn("http://127.0.0.1:8765/", source)
        self.assertIn("NSAllowsLocalNetworking", build)
        self.assertNotIn("NSAllowsArbitraryLoadsInWebContent", build)

    def test_native_ui_has_fail_closed_perslis_network_control_plane(self) -> None:
        source = (PROJECT_DIR / "bar" / "FileMemoryBar.swift").read_text()
        for marker in [
            'navItem("Network", symbol: "network", target: .network)',
            "Perslis Physical Legacy Lab",
            "OBSERVE-ONLY DEFAULT",
            "Machine Registry  →  Policy Gate  →  Evidence Log  →  System Map",
            ".perslis/physical-lab/machines.json",
            "authorized_to_operate",
            "baseline drive image required before modification",
            "No network traffic occurs until Check Link or View Screen is explicitly chosen",
            "There is no subnet scan and no machine write",
            "DATA EXCHANGE & ROUTING", "TABLES & SHEETS", "GRAPH & ROUTES",
            "JSON  ·  CSV  ·  SQL  ·  Excel XML", ".perslis/physical-lab/exports",
        ]:
            with self.subTest(marker=marker):
                self.assertIn(marker, source)

if __name__ == "__main__":
    unittest.main()
