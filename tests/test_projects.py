#!/usr/bin/env python3
"""Hermetic aggregation tests for LIST's project backend."""

from __future__ import annotations

import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock


PROJECT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_DIR))

import file_memory_ai_history as ai_history  # noqa: E402
import file_memory_projects as projects  # noqa: E402
import file_memory_recovery as recovery  # noqa: E402
import file_memory_tasks as tasks  # noqa: E402


class ProjectAggregateTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory(prefix="fm_projects_")
        self.temp = Path(self.temporary.name)
        self.repo = self._make_repo("client-alpha")
        self.other = self._make_repo("client-beta")
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row

    def tearDown(self) -> None:
        self.conn.close()
        self.temporary.cleanup()

    def _make_repo(self, name: str) -> Path:
        repo = self.temp / name
        repo.mkdir()
        self._git(repo, "init", "-q")
        self._git(repo, "config", "user.name", "LIST Test")
        self._git(repo, "config", "user.email", "list-test@example.invalid")
        return repo

    def _git(
        self,
        repo: Path,
        *arguments: str,
        author_at: str = "2026-08-24T08:00:00-04:00",
        committed_at: str = "2026-08-24T08:00:00-04:00",
    ) -> str:
        env = dict(os.environ)
        env.update({
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_AUTHOR_DATE": author_at,
            "GIT_COMMITTER_DATE": committed_at,
        })
        result = subprocess.run(
            ["git", "-C", str(repo), *arguments],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=env,
            check=True,
        )
        return result.stdout.strip()

    def _commit_file(self, repo: Path, name: str, content: str, message: str,
                     when: str) -> str:
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        self._git(repo, "add", name)
        self._git(
            repo, "commit", "-qm", message,
            author_at=when, committed_at=when,
        )
        return self._git(repo, "rev-parse", "HEAD")

    def _activity_schema(self) -> None:
        self.conn.execute("""
            CREATE TABLE activity_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                event_uuid TEXT NOT NULL UNIQUE,
                source TEXT NOT NULL,
                event_type TEXT NOT NULL,
                occurred_at TEXT NOT NULL,
                app TEXT,
                window_title TEXT,
                doc_path TEXT,
                project_path TEXT,
                payload TEXT
            )
        """)
        self.conn.commit()

    def _insert_activity(self, uid: str, project: Path, at: str,
                         event_type: str = "file_changed") -> None:
        self.conn.execute("""
            INSERT INTO activity_events(
                event_uuid, source, event_type, occurred_at, app,
                window_title, doc_path, project_path, payload
            ) VALUES(?,?,?,?,?,?,?,?,?)
        """, (
            uid, "list-test", event_type, at, "Terminal", None,
            str(project / "README.md"), str(project.resolve()), "{}",
        ))
        self.conn.commit()

    def _insert_ai(self, uid: str, project: Path, at: str) -> None:
        self.conn.execute("""
            INSERT INTO ai_edits(
                edit_uid, source, coverage, session_id, project, project_name,
                agent, tool, file_path, change_kind, occurred_at, before_text,
                after_text, diff_text, added, removed, summary, seq
            ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        """, (
            uid, "claude-code", "full", "session-1", str(project.resolve()),
            project.name, "test-agent", "Edit", str(project / "README.md"),
            "modify", at, "before", "after", "diff", 1, 1,
            "AI updated README", 1,
        ))
        self.conn.commit()

    def _insert_checkpoint(self, checkpoint_id: str, project: Path, at: str) -> None:
        project_id = "project-" + project.name
        self.conn.execute("""
            INSERT OR IGNORE INTO recovery_projects(
                project_id, project_path, shadow_git_dir, created_at, updated_at
            ) VALUES(?,?,?,?,?)
        """, (
            project_id, str(project.resolve()), str(self.temp / (project.name + ".git")),
            at, at,
        ))
        self.conn.execute("""
            INSERT INTO recovery_checkpoints(
                checkpoint_id, project_id, commit_oid, tree_oid,
                parent_checkpoint_id, source_head_oid, source_branch, reason,
                started_at, completed_at, file_count, byte_count,
                added_count, modified_count, deleted_count
            ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        """, (
            checkpoint_id, project_id, "c" * 40 + checkpoint_id,
            "t" * 40 + checkpoint_id, None, None, "main", "automatic",
            at, at, 3, 30, 1, 1, 0,
        ))
        self.conn.commit()

    def test_selected_day_includes_only_repositories_with_that_day_evidence(self) -> None:
        self._commit_file(
            self.repo, "README.md", "alpha\n", "alpha today",
            "2026-08-26T09:00:00-04:00",
        )
        self._commit_file(
            self.other, "README.md", "beta\n", "beta yesterday",
            "2026-08-25T09:00:00-04:00",
        )

        with mock.patch.object(projects, "known_repos", return_value=[self.repo, self.other]):
            selected = projects.list_projects(
                self.conn, day="2026-08-26", limit=10
            )
            current = projects.list_projects(self.conn, limit=10)

        self.assertEqual(selected["date"], "2026-08-26")
        self.assertEqual([row["path"] for row in selected["projects"]], [str(self.repo.resolve())])
        self.assertEqual(selected["projects"][0]["commits"], 1)
        self.assertEqual(selected["projects"][0]["files_changed"], 1)
        self.assertEqual(
            {row["path"] for row in current["projects"]},
            {str(self.repo.resolve()), str(self.other.resolve())},
        )

    def test_git_timeline_preserves_created_and_deleted_file_evidence(self) -> None:
        self._commit_file(
            self.repo, "README.md", "seed\n", "seed",
            "2026-08-25T08:00:00-04:00",
        )
        self._commit_file(
            self.repo, "built.txt", "result\n", "create result",
            "2026-08-26T09:00:00-04:00",
        )
        (self.repo / "built.txt").unlink()
        self._git(self.repo, "add", "-u")
        self._git(
            self.repo, "commit", "-qm", "remove result",
            author_at="2026-08-26T10:00:00-04:00",
            committed_at="2026-08-26T10:00:00-04:00",
        )

        result = projects.project_history(
            self.conn, self.repo, day="2026-08-26"
        )
        file_events = [
            row for row in result["timeline"]
            if row["kind"] == "git_file" and row["file_path"] == "built.txt"
        ]
        self.assertEqual([row["status"] for row in file_events], ["A", "D"])
        self.assertEqual(
            [row["title"] for row in file_events],
            ["Created built.txt", "Deleted built.txt"],
        )
        self.assertFalse((self.repo / "built.txt").exists())

    def test_activity_ai_tasks_and_recovery_merge_and_all_obey_day_filter(self) -> None:
        self._commit_file(
            self.repo, "README.md", "seed\n", "seed",
            "2026-08-25T08:00:00-04:00",
        )
        self._activity_schema()
        ai_history.ensure_ai_history_schema(self.conn)
        tasks.ensure_tasks_schema(self.conn)
        recovery.ensure_recovery_schema(self.conn)

        self._insert_activity("activity-selected", self.repo, "2026-08-26T09:00:00")
        self._insert_activity("activity-other", self.repo, "2026-08-27T09:00:00")
        self._insert_ai("ai-selected", self.repo, "2026-08-26T10:00:00")
        self._insert_ai("ai-other", self.repo, "2026-08-27T10:00:00")
        card = tasks.create_task(
            self.conn, self.repo, "Client review",
            occurred_at="2026-08-26T11:00:00",
        )
        tasks.update_task(
            self.conn, self.repo, card["id"], description="later",
            occurred_at="2026-08-27T11:00:00",
        )
        self._insert_checkpoint("selected", self.repo, "2026-08-26T12:00:00-04:00")
        self._insert_checkpoint("other", self.repo, "2026-08-27T12:00:00-04:00")

        history = projects.project_history(
            self.conn, self.repo, day="2026-08-26", limit=300
        )
        kinds = {row["kind"] for row in history["timeline"]}
        self.assertTrue({"activity", "ai_edit", "task", "checkpoint"}.issubset(kinds))
        self.assertTrue(all(row["at"].startswith("2026-08-26") for row in history["timeline"]))
        self.assertEqual([row["id"] for row in history["tasks"]], [card["id"]])
        self.assertEqual([row["checkpoint_id"] for row in history["checkpoints"]], ["selected"])

        with mock.patch.object(projects, "known_repos", return_value=[self.repo]):
            listed = projects.list_projects(self.conn, day="2026-08-26")
        summary = listed["projects"][0]
        self.assertEqual(summary["ai_edits"], 1)
        self.assertEqual(summary["checkpoints"], 1)
        self.assertEqual(summary["tasks"], 1)
        self.assertEqual(summary["last_activity"], "2026-08-26T12:00:00")

    def test_current_worktree_state_and_missing_optional_schemas_are_safe(self) -> None:
        head = self._commit_file(
            self.repo, "README.md", "seed\n", "seed",
            "2026-08-26T08:00:00-04:00",
        )
        (self.repo / "README.md").write_text("dirty\n", encoding="utf-8")
        (self.repo / "draft.txt").write_text("untracked\n", encoding="utf-8")
        self.conn.execute("PRAGMA query_only=ON")

        result = projects.project_history(self.conn, self.repo)

        self.assertEqual(result["project"]["head"], head)
        self.assertEqual(
            result["project"]["branch"],
            self._git(self.repo, "branch", "--show-current"),
        )
        self.assertTrue(result["project"]["dirty"])
        self.assertEqual(result["checkpoints"], [])
        self.assertEqual(result["tasks"], [])
        tree_names = {entry["name"] for entry in result["tree"]["entries"]}
        self.assertIn("README.md", tree_names)
        self.assertIn("draft.txt", tree_names)

    def test_git_day_uses_committer_time_not_mismatched_author_time(self) -> None:
        (self.repo / "README.md").write_text("truth\n", encoding="utf-8")
        self._git(self.repo, "add", "README.md")
        self._git(
            self.repo, "commit", "-qm", "committed today",
            author_at="2026-08-01T09:00:00-04:00",
            committed_at="2026-08-26T09:00:00-04:00",
        )

        result = projects.project_history(
            self.conn, self.repo, day="2026-08-26"
        )
        git_events = [row for row in result["timeline"] if row["kind"].startswith("git_")]
        self.assertTrue(git_events)
        self.assertTrue(all(row["at"].startswith("2026-08-26") for row in git_events))


if __name__ == "__main__":
    unittest.main()
