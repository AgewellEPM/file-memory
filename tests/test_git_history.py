#!/usr/bin/env python3
"""Complete per-project and per-file Git history for LIST."""

from __future__ import annotations

import os
import subprocess
import tempfile
import unittest
from datetime import date
from pathlib import Path

from file_memory_git import git_file_history, git_project_history


class GitHistoryTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.repo = Path(self.temp.name) / "project"
        self.repo.mkdir()
        self._git("init")
        self._git("config", "user.name", "LIST Test")
        self._git("config", "user.email", "list-test@local")

    def tearDown(self) -> None:
        self.temp.cleanup()

    def _git(self, *args: str, when: str = "2026-08-26T12:00:00-04:00") -> str:
        env = os.environ.copy()
        env["GIT_AUTHOR_DATE"] = when
        env["GIT_COMMITTER_DATE"] = when
        return subprocess.run(
            ["git", "-C", str(self.repo), *args], check=True,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env,
        ).stdout.strip()

    def test_project_history_has_oids_authors_parents_and_per_commit_files(self) -> None:
        source = self.repo / "main.py"
        source.write_text("print(1)\n", encoding="utf-8")
        self._git("add", "main.py")
        self._git("commit", "-m", "create source")
        first_oid = self._git("rev-parse", "HEAD")
        source.write_text("print(2)\n", encoding="utf-8")
        self._git("commit", "-am", "modify source", when="2026-08-26T13:00:00-04:00")

        history = git_project_history(self.repo, day=date(2026, 8, 26))
        self.assertEqual([row["subject"] for row in history], ["modify source", "create source"])
        latest = history[0]
        self.assertEqual(len(latest["id"]), 40)
        self.assertEqual(latest["author"], "LIST Test")
        self.assertEqual(latest["parents"], [first_oid])
        self.assertEqual(latest["files"][0]["path"], "main.py")
        self.assertEqual(latest["files"][0]["status"], "M")

    def test_file_history_follows_a_rename(self) -> None:
        old = self.repo / "old.txt"
        old.write_text("one\n", encoding="utf-8")
        self._git("add", "old.txt")
        self._git("commit", "-m", "add old")
        self._git("mv", "old.txt", "new.txt")
        self._git("commit", "-m", "rename file", when="2026-08-27T09:00:00-04:00")

        history = git_file_history(self.repo, "new.txt")
        self.assertEqual([row["subject"] for row in history], ["rename file", "add old"])
        self.assertEqual(history[0]["files"][0]["old_path"], "old.txt")
        self.assertEqual(history[0]["files"][0]["path"], "new.txt")

    def test_file_history_rejects_paths_outside_project(self) -> None:
        with self.assertRaises(ValueError):
            git_file_history(self.repo, self.repo.parent / "outside.txt")

    def test_selected_day_and_display_time_use_committer_timestamp(self) -> None:
        source = self.repo / "clock.txt"
        source.write_text("clock\n", encoding="utf-8")
        self._git("add", "clock.txt")
        env = os.environ.copy()
        env.update({
            "GIT_AUTHOR_NAME": "LIST Test",
            "GIT_AUTHOR_EMAIL": "list-test@local",
            "GIT_COMMITTER_NAME": "LIST Test",
            "GIT_COMMITTER_EMAIL": "list-test@local",
            "GIT_AUTHOR_DATE": "2026-08-25T23:55:00-04:00",
            "GIT_COMMITTER_DATE": "2026-08-26T00:05:00-04:00",
        })
        subprocess.run(
            ["git", "-C", str(self.repo), "commit", "-m", "cross midnight"],
            check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, env=env,
        )

        history = git_project_history(self.repo, day=date(2026, 8, 26))
        self.assertEqual(len(history), 1)
        self.assertTrue(history[0]["occurred_at"].startswith("2026-08-26"))
        self.assertTrue(history[0]["committed_at"].startswith("2026-08-26"))
        self.assertTrue(history[0]["authored_at"].startswith("2026-08-25"))


if __name__ == "__main__":
    unittest.main()
