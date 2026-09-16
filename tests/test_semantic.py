#!/usr/bin/env python3
"""Semantic filesystem layer."""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import sys
import threading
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

    def test_topics_and_people_follow_selected_calendar_day(self) -> None:
        from file_memory_semantic import semantic_facets

        conn = ensure_db()
        older = self.make_file("older.md", "old")
        selected = self.make_file("selected.md", "selected")
        remember_file(
            conn, older, "Roadmap older", "planning", "Project", "", 3,
            "Roadmap,person:Ada", "",
        )
        remember_file(
            conn, selected, "Roadmap selected", "planning", "Project", "", 3,
            "Roadmap,person:Ada", "",
        )
        conn.execute(
            "UPDATE entries SET saved_at='2026-08-25T09:00:00' WHERE file_path=?",
            (str(older),),
        )
        conn.execute(
            "UPDATE entries SET saved_at='2026-08-26T10:00:00' WHERE file_path=?",
            (str(selected),),
        )
        conn.commit()

        topics = semantic_facets(conn, "topics", day="2026-08-26")["facets"]
        roadmap = next(item for item in topics if item["label"] == "Roadmap")
        self.assertEqual(roadmap["count"], 1)
        self.assertEqual(roadmap["paths"], [str(selected)])
        people = semantic_facets(conn, "people", day="2026-08-26")["facets"]
        ada = next(item for item in people if item["label"] == "Ada")
        self.assertEqual(ada["count"], 1)
        self.assertEqual(ada["paths"], [str(selected)])

    def test_topics_and_people_are_read_only_under_concurrent_load(self) -> None:
        from file_memory_semantic import semantic_facets
        from file_memory_storage import open_readonly_db

        writer = ensure_db()
        selected = self.make_file("parallel.md", "selected")
        remember_file(
            writer, selected, "Parallel roadmap", "planning", "Project", "", 3,
            "Roadmap,person:Ada", "",
        )
        writer.execute(
            "UPDATE entries SET saved_at='2026-08-26T10:00:00' WHERE file_path=?",
            (str(selected),),
        )
        writer.commit()

        changes_before = writer.total_changes
        semantic_facets(writer, "topics", day="2026-08-26")
        self.assertEqual(writer.total_changes, changes_before)

        # Hold SQLite's one writer slot while Topics and People read the same
        # committed snapshot.  The facet path must neither wait for nor steal
        # that slot.
        writer.execute("BEGIN IMMEDIATE")
        writer.execute(
            "UPDATE memory_nodes SET detail=detail WHERE node_type='topic'"
        )
        ready = threading.Barrier(2)

        def load(kind: str) -> tuple[str, set[str]]:
            conn = open_readonly_db()
            try:
                self.assertEqual(conn.execute("PRAGMA query_only").fetchone()[0], 1)
                ready.wait(timeout=5)
                result = semantic_facets(conn, kind, day="2026-08-26")
                return kind, {item["label"] for item in result["facets"]}
            finally:
                conn.close()

        try:
            with ThreadPoolExecutor(max_workers=2) as pool:
                futures = [pool.submit(load, kind) for kind in ("topics", "people")]
                loaded = dict(future.result(timeout=5) for future in futures)
        finally:
            writer.rollback()

        self.assertIn("Roadmap", loaded["topics"])
        self.assertIn("Ada", loaded["people"])

    def test_selected_day_is_filtered_before_facet_limit(self) -> None:
        from file_memory_semantic import semantic_facets

        conn = ensure_db()
        old_one = self.make_file("old-one.md", "old")
        old_two = self.make_file("old-two.md", "old")
        selected = self.make_file("selected-only.md", "selected")
        for path in (old_one, old_two):
            remember_file(
                conn, path, "Old hot topic", "planning", "Project", "", 3,
                "OldHot", "",
            )
        remember_file(
            conn, selected, "Selected topic", "planning", "Project", "", 3,
            "SelectedOnly", "",
        )
        conn.execute(
            "UPDATE entries SET saved_at='2026-08-25T09:00:00' "
            "WHERE file_path IN (?,?)",
            (str(old_one), str(old_two)),
        )
        conn.execute(
            "UPDATE entries SET saved_at='2026-08-26T10:00:00' WHERE file_path=?",
            (str(selected),),
        )
        conn.commit()

        facets = semantic_facets(
            conn, "topics", day="2026-08-26", limit=1,
        )["facets"]
        self.assertEqual([item["label"] for item in facets], ["SelectedOnly"])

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

    def test_native_ui_journal_refresh_is_manual_and_model_free(self) -> None:
        source = (PROJECT_DIR / "bar" / "FileMemoryBar.swift").read_text()
        build = (PROJECT_DIR / "bar" / "build-filememory-bar.sh").read_text()
        for marker in [
            'journalFetchButton.title = "Fetch Journal"',
            '["activity", "ingest"]',
            '["activity", "terminal-scan", "--days", "1", "--no-summarize"]',
            '["journal", "--no-ai"]',
            'labelWithString: "MANUAL"',
        ]:
            with self.subTest(marker=marker):
                self.assertIn(marker, source)
        self.assertNotRegex(
            source,
            r"Timer\.scheduledTimer\(withTimeInterval:\s*30(?:\.0)?\s*[,)]",
        )
        self.assertNotIn("registerActivityCollector", source)
        # Journal generation stays manual, while raw activity collection is a
        # separate always-on evidence service requested by the product.
        self.assertIn("SMAppService.agent", source)
        self.assertIn("ensureEmbeddedCollectorRunning", source)
        self.assertIn("ListActivityCollector", build)
        self.assertIn("KeepAlive", build)

    def test_native_calendar_day_reaches_every_temporal_surface(self) -> None:
        source = (PROJECT_DIR / "bar" / "FileMemoryBar.swift").read_text()
        notes = (PROJECT_DIR / "bar" / "NotesView.swift").read_text()
        ai_history = (PROJECT_DIR / "bar" / "AIHistoryView.swift").read_text()
        projects = (PROJECT_DIR / "bar" / "ProjectWorkspaceView.swift").read_text()

        calendar_path = source[
            source.index("private func openDay(_ iso: String)"):
            source.index("private func setStatus", source.index("private func openDay(_ iso: String)"))
        ]
        for marker in [
            "selectedDayISO = iso",
            "runSearch()",                              # Files
            "reloadSessions(day: selectedDayISO)",      # Chat
            'loadFacets("topics", into: topicStack)',   # Topics
            'loadFacets("people", into: peopleStack)',  # People
            "loadVirtualMachines()",                   # Virtual Machines
            "notesPane.reload(day: selectedDayISO)",    # Notes
            "aiHistoryPane.reload(day: selectedDayISO)",
            "projectWorkspacePane.reload(day: selectedDayISO)",
        ]:
            with self.subTest(marker=marker):
                self.assertIn(marker, calendar_path)

        # Files uses the same ISO day for both indexed results and Git/build
        # evidence, and rejects responses from a superseded selection.
        self.assertIn('args += ["--since", day, "--until", day]', source)
        self.assertIn('["day-summary", "--date", day, "--json"]', source)
        self.assertIn("self.selectedDayISO == day else { return }", source)
        # Chat session selection and future answers share the calendar day.
        self.assertIn("sessionPopup.selectItem(withTitle: day)", source)
        self.assertIn('chatArgs += ["--date", day]', source)
        self.assertIn("self.selectedDayISO == requestedDay else", source)
        # The remaining asynchronous panes capture the requested day and
        # refuse to paint an older response after another calendar click.
        self.assertIn('args += ["--date", day]', notes)
        self.assertIn("self.selectedDayISO == requestedDay else { return }", notes)
        self.assertIn("self.reload(day: self.selectedDayISO)", notes)
        self.assertIn("return args + [\"--date\", day]", ai_history)
        self.assertIn("self.selectedDayISO == requestedDay else { return }", ai_history)
        self.assertIn('["vm-usage", "--date", day, "--json"]', source)
        self.assertIn("guard self.selectedDayISO == requestedDay else { return }", source)
        self.assertIn('if let selectedDayISO { args += ["--date", selectedDayISO] }', projects)
        self.assertIn('if let requestedDay { args += ["--date", requestedDay] }', projects)
        self.assertIn("self.selectedDayISO == requestedDay else { return }", projects)
        self.assertIn('["notes", "related", "--id", id, "--limit", "6"]', notes)
        related_path = notes[
            notes.index("private func fetchRelated"):
            notes.index("private func clearRelated", notes.index("private func fetchRelated"))
        ]
        self.assertIn('args += ["--date", day]', related_path)
        research_path = source[
            source.index("private func runResearch"):
            source.index("private func researchLine", source.index("private func runResearch"))
        ]
        self.assertIn('args += ["--date", requestedDay]', research_path)
        self.assertIn("response.date == requestedDay", research_path)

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
