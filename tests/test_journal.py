#!/usr/bin/env python3
"""Journal + git collector: days and commits enter the graph."""

from __future__ import annotations

import json
import os
import plistlib
import subprocess
import sys
import unittest
from datetime import date, date as _date
from unittest import mock
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_DIR))

from _helpers import BaseDirTestCase  # noqa: E402
import file_memory_activity as activity  # noqa: E402
import file_memory_journal  # noqa: E402
from file_memory_storage import ensure_db, remember_file  # noqa: E402


class TestJournal(BaseDirTestCase):
    def _seed_day(self, conn) -> list:
        ids = []
        for name, summary, linked in [
            ("a.pdf", "quarterly report", "acme"),
            ("b.png", "bank screenshot", "finance"),
        ]:
            ids.append(
                remember_file(conn, self.make_file(name), summary, "w", linked, "", 3, "", "")
            )
        return ids

    def test_journal_writes_remembers_and_links(self) -> None:
        conn = ensure_db()
        entry_ids = self._seed_day(conn)
        capsule = json.dumps({"theme": "Finance day", "mission": "Close the books",
                              "status": "productive", "decisions": ["Keep receipts"],
                              "next": ["File taxes"], "lessons": []})
        with mock.patch("file_memory_providers.complete_text", return_value=(capsule, "local")):
            path, journal_id = file_memory_journal.write_journal(conn, _date.today())
        self.assertTrue(path.exists())
        text = path.read_text()
        self.assertIn("DAY CAPSULE", text)
        self.assertIn("quarterly report", text)
        self.assertIn("Finance day", text)
        self.assertIn("Keep receipts", text)
        self.assertIn("File taxes", text)
        # Image entries emit inline-render markers for the bar.
        self.assertIn("![capture](", text)
        self.assertIn("b.png", text)
        self.assertIsNotNone(journal_id)
        # Graph: each day entry is evidence for the journal claim.
        from file_memory_storage import get_entry_relations

        relations = get_entry_relations(conn, str(journal_id))
        related_ids = {r["from_node"] for r in relations} | {r["to_node"] for r in relations}
        self.assertGreaterEqual(len(relations), len(entry_ids))

    def test_journal_no_captures_writes_empty_no_entry(self) -> None:
        conn = ensure_db()
        with mock.patch("file_memory_providers.complete_text", return_value=(None, None)):
            path, journal_id = file_memory_journal.write_journal(conn, _date(2001, 1, 1))
        self.assertTrue(path.exists())
        self.assertIsNone(journal_id)

    def test_journal_rerun_supersedes_previous_version(self) -> None:
        conn = ensure_db()
        self._seed_day(conn)
        with mock.patch("file_memory_providers.complete_text", return_value=(None, None)):
            _path, first_id = file_memory_journal.write_journal(conn, _date.today())
            _path, second_id = file_memory_journal.write_journal(conn, _date.today())
        self.assertNotEqual(first_id, second_id)
        first_claim = conn.execute(
            "SELECT status FROM memory_nodes WHERE node_type='claim' AND entry_id=?",
            (first_id,),
        ).fetchone()
        self.assertEqual(first_claim["status"], "superseded")

    def test_capsule_excludes_memory_systems_own_files(self) -> None:
        conn = ensure_db()
        self._seed_day(conn)
        with mock.patch("file_memory_providers.complete_text", return_value=(None, None)):
            path1, _ = file_memory_journal.write_journal(conn, _date.today())
            # Second run: the first journal file is now itself an entry of
            # today — it must NOT appear as a captured item.
            path2, _ = file_memory_journal.write_journal(conn, _date.today())
        text = path2.read_text()
        self.assertNotIn("Daily journal", text.split("TIMELINE")[-1])
        self.assertEqual(path1, path2)

    def test_bar_cleanup_actions_are_top_level_only(self) -> None:
        # Approving "clean my desktop" must never flatten files out of
        # subfolders: plan and execute both pin --no-recursive.
        source = (PROJECT_DIR / "bar" / "MainViewController+Chat.swift").read_text()
        self.assertEqual(
            source.count('"--no-recursive"'), 2,
            "both the plan call and the execute call must be top-level only",
        )

    def test_journal_survives_no_local_model(self) -> None:
        conn = ensure_db()
        self._seed_day(conn)
        with mock.patch("file_memory_providers.complete_text", return_value=(None, None)):
            path, journal_id = file_memory_journal.write_journal(conn, _date.today())
        self.assertTrue(path.exists())
        self.assertIsNotNone(journal_id)

    def test_live_day_summary_is_readable_and_structured(self) -> None:
        conn = ensure_db()
        self._seed_day(conn)
        rollup = {
            "total_seconds": 5400,
            "apps": [("Xcode", 3600), ("Preview", 1800)],
            "projects": [("acme", 5400)],
            "files": [],
        }
        worktrees = [{
            "name": "file_memory", "changes": 2, "modified": 2,
            "created": 0, "deleted": 0,
            "files": ["bar/FileMemoryBar.swift", "file_memory_journal.py"],
        }]
        with mock.patch("file_memory_tracker.collect_time", return_value=rollup), \
                mock.patch("file_memory_git.collect_git_activity", return_value=[]), \
                mock.patch("file_memory_git.collect_worktree_activity", return_value=worktrees):
            payload = file_memory_journal.build_day_summary(conn, _date.today())
        self.assertEqual(payload["items_captured"], 2)
        self.assertEqual(payload["screenshots"], 1)
        self.assertEqual(payload["active_seconds"], 5400)
        self.assertEqual(payload["active_time"], "1h 30m")
        self.assertIn("Work centered on", payload["narrative"])
        self.assertIn("Work still in motion", payload["narrative"])
        self.assertEqual(len(payload["entries"]), 2)
        self.assertEqual(payload["project_changes"][0]["name"], "file_memory")
        self.assertIn("bar/FileMemoryBar.swift", payload["project_changes"][0]["files"])

    def test_live_day_summary_keeps_file_changes_out_of_timeline_noise(self) -> None:
        conn = ensure_db()
        now = _date.today().isoformat() + "T12:00:00"
        conn.execute(
            """INSERT INTO activity_events
               (event_uuid, event_type, occurred_at, doc_path, project_path,
                inferred, payload, source, created_at)
               VALUES ('test-file-change', 'file_changed', ?, ?, ?, 0, '{}', 'test', ?)""",
            (now, str(self.tmp / "built.app"), str(self.tmp / "client-project"), now),
        )
        conn.commit()
        with mock.patch("file_memory_tracker.collect_time", return_value={}), \
                mock.patch("file_memory_git.collect_git_activity", return_value=[]), \
                mock.patch("file_memory_git.collect_worktree_activity", return_value=[]):
            payload = file_memory_journal.build_day_summary(conn, _date.today())
        self.assertEqual(payload["changed_files"][0]["path"], str(self.tmp / "built.app"))
        self.assertEqual(payload["changed_files"][0]["project"], str(self.tmp / "client-project"))

    def test_snapshot_summary_uses_recorded_evidence_without_writes_or_live_scans(self) -> None:
        conn = ensure_db()
        self._seed_day(conn)
        day = _date.today()
        activity.record_event(conn, "inferred_activity", source="list-reconstruction",
                              app="Git", project_path="/private/tmp/project",
                              occurred_at=day.isoformat() + "T12:00:00", inferred=True,
                              payload={"basis": "git commit", "commit": "a" * 40,
                                       "subject": "Preserve original artwork"})
        before = conn.total_changes
        conn.execute("PRAGMA query_only=ON")
        with mock.patch("file_memory_activity.record_inferred_markers", side_effect=AssertionError("must not reconstruct")), \
                mock.patch("file_memory_terminal.record_terminal_markers", side_effect=AssertionError("must not scan transcripts")), \
                mock.patch("file_memory_git.collect_git_activity", side_effect=AssertionError("must not scan repositories")), \
                mock.patch("file_memory_activity_rollup.ingest_spool", side_effect=AssertionError("must not ingest the spool")):
            payload = file_memory_journal.build_day_summary(conn, day, refresh_evidence=False)
        self.assertEqual(conn.total_changes, before)
        self.assertEqual(payload["items_captured"], 2)
        self.assertEqual(payload["commits"], 1)
        self.assertEqual(payload["project_changes"][0]["commits"][0]["subject"], "Preserve original artwork")
        self.assertEqual(payload["evidence_refresh"], "stored-snapshot")

    def test_scribe_plist_is_periodic_local_and_low_impact(self) -> None:
        parsed = plistlib.loads(plistlib.dumps(file_memory_journal._scribe_plist(180)))
        self.assertEqual(parsed["Label"], file_memory_journal.SCRIBE_AGENT_LABEL)
        self.assertTrue(parsed["RunAtLoad"])
        self.assertEqual(parsed["StartInterval"], 180)
        self.assertTrue(parsed["LowPriorityIO"])
        argv = parsed["ProgramArguments"]
        self.assertIn("day-summary", argv)
        self.assertIn("--write", argv)
        self.assertNotIn("--ai", argv)

    def test_live_summary_cli_commands_are_wired(self) -> None:
        from file_memory_cli import build_parser

        summary = build_parser().parse_args(["day-summary", "--date", "2026-08-04", "--json"])
        self.assertEqual(summary.date, "2026-08-04")
        self.assertTrue(summary.json)
        scribe = build_parser().parse_args(["scribe", "install", "--interval", "180"])
        self.assertEqual(scribe.action, "install")
        self.assertEqual(scribe.interval, 180)


class TestGitCollector(BaseDirTestCase):
    def setUp(self) -> None:
        super().setUp()
        # Git collector tests must not discover unrelated repositories from
        # the developer machine's home directory.
        self._scan_roots = mock.patch("file_memory_git._SCAN_PARENTS", [])
        self._scan_roots.start()

    def tearDown(self) -> None:
        self._scan_roots.stop()
        super().tearDown()

    def _make_repo(self) -> Path:
        import subprocess as sp

        repo = self.tmp / "proj"
        repo.mkdir()
        env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t",
                   GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t")
        sp.run(["git", "init", "-q"], cwd=repo, env=env, check=True)
        (repo / "a.txt").write_text("one")
        sp.run(["git", "add", "-A"], cwd=repo, env=env, check=True)
        sp.run(["git", "commit", "-qm", "add a.txt"], cwd=repo, env=env, check=True)
        (repo / "a.txt").write_text("two")
        (repo / "b.txt").write_text("new")
        sp.run(["git", "add", "-A"], cwd=repo, env=env, check=True)
        sp.run(["git", "commit", "-qm", "modify a, add b"], cwd=repo, env=env, check=True)
        return repo

    def test_collects_today_commits_and_file_counts(self) -> None:
        import file_memory_git

        repo = self._make_repo()
        file_memory_git.add_repo(str(repo))
        activity = file_memory_git.collect_git_activity(_date.today())
        self.assertEqual(len(activity), 1)
        entry = activity[0]
        self.assertEqual(len(entry["commits"]), 2)
        self.assertEqual(entry["commits"][0]["subject"], "add a.txt")  # chronological
        self.assertEqual(entry["created"], 2)   # a.txt + b.txt both born today
        self.assertEqual(entry["deleted"], 0)

    def test_collects_uncommitted_work_for_live_scribe(self) -> None:
        import file_memory_git

        repo = self._make_repo()
        file_memory_git.add_repo(str(repo))
        (repo / "a.txt").write_text("work in progress")
        (repo / "draft.swift").write_text("new")
        activity = file_memory_git.collect_worktree_activity()
        self.assertEqual(len(activity), 1)
        self.assertEqual(activity[0]["changes"], 2)
        self.assertIn("a.txt", activity[0]["files"])
        self.assertIn("draft.swift", activity[0]["files"])

    def test_capsule_includes_built_section_and_totals(self) -> None:
        import file_memory_git

        repo = self._make_repo()
        file_memory_git.add_repo(str(repo))
        conn = ensure_db()
        remember_file(conn, self.make_file("x.png"), "shot", "w", "p", "", 3, "", "")
        with mock.patch("file_memory_providers.complete_text", return_value=(None, None)):
            path, _id = file_memory_journal.write_journal(conn, _date.today())
        text = path.read_text()
        self.assertIn("BUILT (git)", text)
        self.assertIn("modify a, add b", text)
        self.assertIn("Commits: 2", text)
        self.assertIn("commit: add a.txt", text)  # merged into TIMELINE

    def test_add_repo_rejects_non_repo(self) -> None:
        import file_memory_git

        with self.assertRaises(ValueError):
            file_memory_git.add_repo(str(self.tmp))

    def test_repo_registry_flags_wired(self) -> None:
        from file_memory_cli import build_parser

        args = build_parser().parse_args(["journal", "--add-repo", "/tmp/x"])
        self.assertEqual(args.add_repo, "/tmp/x")
        self.assertTrue(build_parser().parse_args(["journal", "--list-repos"]).list_repos)

    def test_project_inventory_matches_query_and_describes_layout(self) -> None:
        import file_memory_git

        root = self.tmp / "projects"
        repo = root / "kist-alpha"
        (repo / "Sources").mkdir(parents=True)
        (repo / "README.md").write_text(
            "# Kist Alpha\n\nA focused agent shell for testing project inventory answers.\n"
        )
        (repo / "Sources" / "main.swift").write_text("print(\"hello\")")
        (repo / "Package.swift").write_text("// package")
        (root / "unrelated-notes").mkdir()

        projects = file_memory_git.discover_matching_projects(
            "show me every kist project", roots=[root]
        )
        self.assertEqual([project["name"] for project in projects], ["kist-alpha"])
        self.assertIn("agent shell", projects[0]["synopsis"])
        self.assertIn("Sources", projects[0]["folders"])
        self.assertIn("Package.swift", projects[0]["files"])
        self.assertEqual(projects[0]["git_state"], "not a git repository")

    def test_read_only_project_research_returns_answer_and_clickable_sources(self) -> None:
        import file_memory_research

        root = self.tmp / "projects"
        repo = root / "kist-loop"
        docs = repo / "docs"
        docs.mkdir(parents=True)
        (repo / "README.md").write_text(
            "# Kist Loop\n\nA local orchestration loop for researched, verified work.\n"
        )
        (docs / "ARCHITECTURE.md").write_text(
            "# Architecture\n\nResearch feeds planning, specialist builds, and independent review.\n"
        )
        with mock.patch.object(
            file_memory_research,
            "chat_complete",
            return_value=(
                f"# Project Research\nkist-loop coordinates researched and verified work.\n"
                f"Exact location: {repo}",
                "local",
            ),
        ):
            result = file_memory_research.research_query(
                "what is the kist-loop system", roots=[root]
            )

        self.assertIn("coordinates", result["summary"])
        paths = {source["file_path"] for source in result["sources"]}
        self.assertIn(str(repo / "README.md"), paths)
        self.assertTrue(any(entry["file_path"] in paths for entry in result["entries"]))
        self.assertFalse((self.tmp / "base" / "conversations").exists())

    def test_project_research_structurally_filters_selected_calendar_day(self) -> None:
        import file_memory_research

        root = self.tmp / "projects"
        repo = root / "kist-date"
        repo.mkdir(parents=True)
        subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
        subprocess.run(["git", "config", "user.name", "LIST Test"], cwd=repo, check=True)
        subprocess.run(["git", "config", "user.email", "list@example.test"], cwd=repo, check=True)

        def commit(name: str, body: str, at: str) -> None:
            (repo / name).write_text(body)
            subprocess.run(["git", "add", name], cwd=repo, check=True)
            environment = os.environ.copy()
            environment["GIT_AUTHOR_DATE"] = at
            environment["GIT_COMMITTER_DATE"] = at
            subprocess.run(
                ["git", "commit", "-qm", "build " + name], cwd=repo,
                check=True, env=environment,
            )

        commit("README.md", "older documentation", "2026-08-25T09:00:00-0400")
        commit("built.txt", "selected-day artifact", "2026-08-26T10:00:00-0400")
        commit("later.txt", "later artifact", "2026-08-27T11:00:00-0400")

        older_memory = repo / "older-memory.bin"
        selected_memory = repo / "selected-memory.bin"
        older_memory.write_bytes(b"old")
        selected_memory.write_bytes(b"selected")
        conn = ensure_db()
        older_id = remember_file(
            conn, older_memory, "kist-date build memory", "test", "kist-date",
            "", 3, "", "",
        )
        selected_id = remember_file(
            conn, selected_memory, "kist-date build memory", "test", "kist-date",
            "", 3, "", "",
        )
        conn.execute(
            "UPDATE entries SET saved_at=? WHERE id=?",
            ("2026-08-25T12:00:00", older_id),
        )
        conn.execute(
            "UPDATE entries SET saved_at=? WHERE id=?",
            ("2026-08-26T12:00:00", selected_id),
        )
        conn.commit()

        result = file_memory_research.research_query(
            "what did the kist-date project build yesterday",
            day="2026-08-26", roots=[root], synthesize=False,
        )

        self.assertEqual(result["date"], "2026-08-26")
        source_paths = {Path(item["file_path"]).name for item in result["sources"]}
        self.assertEqual(source_paths, {"built.txt"})
        entry_paths = {Path(item["file_path"]).name for item in result["entries"]}
        self.assertIn("selected-memory.bin", entry_paths)
        self.assertNotIn("older-memory.bin", entry_paths)
        self.assertNotIn("README.md", source_paths)
        self.assertNotIn("later.txt", source_paths)

    def test_research_command_is_wired_for_scoped_file_followups(self) -> None:
        from file_memory_cli import build_parser

        args = build_parser().parse_args([
            "research", "explain this file", "--path", "/tmp/example.md", "--json",
        ])
        self.assertEqual(args.query, "explain this file")
        self.assertEqual(args.path, "/tmp/example.md")
        self.assertTrue(args.json)
        scan = build_parser().parse_args(["research", "kist loop", "--scan-only"])
        self.assertTrue(scan.scan_only)
        dated = build_parser().parse_args([
            "research", "kist loop", "--date", "2026-08-26",
        ])
        self.assertEqual(dated.date, "2026-08-26")

if __name__ == "__main__":
    unittest.main()
