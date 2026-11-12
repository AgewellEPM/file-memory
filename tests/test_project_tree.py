#!/usr/bin/env python3
"""Hermetic tests for the read-only Captain/project-tree backend."""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


PROJECT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_DIR))

from file_memory_project_tree import (  # noqa: E402
    ProjectTreeError,
    canonical_git_root,
    captain_context,
    list_project_tree,
)


class ProjectTreeTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.temp = Path(self.temporary.name)
        self.repo = self.temp / "client-project"
        self.repo.mkdir()
        self._git("init", "-q")
        self._git("config", "user.name", "LIST Test")
        self._git("config", "user.email", "list-test@example.invalid")

    def tearDown(self) -> None:
        self.temporary.cleanup()

    def _git(self, *args: str) -> str:
        env = dict(os.environ)
        env["GIT_CONFIG_NOSYSTEM"] = "1"
        result = subprocess.run(
            ["git", "-C", str(self.repo), *args],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=env,
            check=True,
        )
        return result.stdout.strip()

    def _commit_seed(self) -> None:
        (self.repo / "README.md").write_text("seed\n", encoding="utf-8")
        (self.repo / "Sources").mkdir(exist_ok=True)
        (self.repo / "Sources" / "main.swift").write_text(
            'print("seed")\n', encoding="utf-8"
        )
        self._git("add", "README.md", "Sources/main.swift")
        self._git("commit", "-qm", "seed project")


class TestCanonicalProject(ProjectTreeTestCase):
    def test_root_and_subdirectory_resolve_to_canonical_git_root(self) -> None:
        nested = self.repo / "Sources" / "Feature"
        nested.mkdir(parents=True)
        expected = self.repo.resolve()
        self.assertEqual(canonical_git_root(self.repo), expected)
        self.assertEqual(canonical_git_root(nested), expected)

    def test_rejects_non_project_home_root_files_and_symlink_roots(self) -> None:
        ordinary = self.temp / "ordinary"
        ordinary.mkdir()
        plain_file = self.temp / "plain.txt"
        plain_file.write_text("x", encoding="utf-8")
        alias = self.temp / "project-alias"
        alias.symlink_to(self.repo, target_is_directory=True)
        for unsafe in (ordinary, plain_file, Path.home(), Path("/"), alias):
            with self.subTest(path=str(unsafe)), self.assertRaises(ProjectTreeError):
                canonical_git_root(unsafe)


class TestLazyProjectTree(ProjectTreeTestCase):
    def test_lists_one_level_and_excludes_git_ignored_and_build_caches(self) -> None:
        self._commit_seed()
        (self.repo / ".gitignore").write_text(
            "ignored.log\nScratch/\n", encoding="utf-8"
        )
        (self.repo / "ignored.log").write_text("noise", encoding="utf-8")
        (self.repo / "Scratch").mkdir()
        (self.repo / "Scratch" / "secret.txt").write_text("hidden", encoding="utf-8")
        for directory in ("build", ".build", "node_modules", "__pycache__"):
            (self.repo / directory).mkdir()
            (self.repo / directory / "cache.bin").write_bytes(b"cache")
        (self.repo / "visible.txt").write_text("visible", encoding="utf-8")

        root = list_project_tree(self.repo)
        names = {entry["name"] for entry in root["entries"]}
        self.assertIn("README.md", names)
        self.assertIn("Sources", names)
        self.assertIn("visible.txt", names)
        self.assertNotIn(".git", names)
        self.assertNotIn("ignored.log", names)
        self.assertNotIn("Scratch", names)
        self.assertTrue({"build", ".build", "node_modules", "__pycache__"}.isdisjoint(names))
        self.assertGreaterEqual(root["excluded"]["hard_excluded"], 5)  # .git + four caches
        self.assertEqual(root["excluded"]["git_ignored"], 2)

        sources = list_project_tree(self.repo, "Sources")
        self.assertEqual([entry["name"] for entry in sources["entries"]], ["main.swift"])
        self.assertFalse(any(entry["relative_path"].count("/") > 1
                             for entry in sources["entries"]))

    def test_safe_relative_paths_and_symlink_boundaries_fail_closed(self) -> None:
        self._commit_seed()
        external = self.temp / "external"
        external.mkdir()
        (external / "outside.txt").write_text("outside", encoding="utf-8")
        outside_link = self.repo / "outside-link"
        outside_link.symlink_to(external, target_is_directory=True)
        inside_link = self.repo / "sources-link"
        inside_link.symlink_to(self.repo / "Sources", target_is_directory=True)
        broken_link = self.repo / "broken-link"
        broken_link.symlink_to(self.temp / "missing", target_is_directory=True)

        root = list_project_tree(self.repo)
        names = {entry["name"] for entry in root["entries"]}
        self.assertNotIn("outside-link", names)
        self.assertNotIn("broken-link", names)
        self.assertIn("sources-link", names)
        internal = next(entry for entry in root["entries"] if entry["name"] == "sources-link")
        self.assertEqual(internal["kind"], "symlink")
        self.assertFalse(internal["expandable"])
        self.assertEqual(root["excluded"]["external_symlinks"], 1)
        self.assertEqual(root["excluded"]["broken_symlinks"], 1)

        for unsafe in ("../external", "/tmp", "Sources/../.git", "outside-link", "sources-link"):
            with self.subTest(path=unsafe), self.assertRaises(ProjectTreeError):
                list_project_tree(self.repo, unsafe)

    def test_tree_entries_include_file_and_directory_git_status(self) -> None:
        self._commit_seed()
        (self.repo / "README.md").write_text("changed\n", encoding="utf-8")
        (self.repo / "Sources" / "new.swift").write_text("new\n", encoding="utf-8")

        tree = list_project_tree(self.repo)
        by_name = {entry["name"]: entry for entry in tree["entries"]}
        self.assertEqual(by_name["README.md"]["git"]["state"], "modified")
        self.assertEqual(by_name["Sources"]["git"]["state"], "untracked")
        self.assertEqual(by_name["Sources"]["git"]["changed_count"], 1)
        sources = list_project_tree(self.repo, "Sources")
        nested = {entry["name"]: entry for entry in sources["entries"]}
        self.assertEqual(nested["main.swift"]["git"]["state"], "clean")
        self.assertEqual(nested["new.swift"]["git"]["state"], "untracked")

    def test_listing_is_bounded_after_safe_filtering(self) -> None:
        for index in range(8):
            (self.repo / ("file-%02d.txt" % index)).write_text("x", encoding="utf-8")
        tree = list_project_tree(self.repo, limit=3)
        self.assertEqual(tree["returned_entries"], 3)
        self.assertEqual(tree["visible_entries"], 8)
        self.assertTrue(tree["truncated"])


class TestCaptainContext(ProjectTreeTestCase):
    def test_context_is_bounded_content_free_and_reports_current_status(self) -> None:
        self._commit_seed()
        secret_contents = "captain-must-never-read-this-value"
        for index in range(7):
            (self.repo / ("draft-%02d.txt" % index)).write_text(
                secret_contents + str(index), encoding="utf-8"
            )
        (self.repo / "README.md").write_text("modified\n", encoding="utf-8")

        context = captain_context(self.repo, tree_limit=2, status_limit=3)
        self.assertEqual(context["schema"], "list.captain-context.v1")
        self.assertTrue(context["read_only"])
        self.assertEqual(context["project"]["root"], str(self.repo.resolve()))
        self.assertLessEqual(len(context["tree"]["entries"]), 2)
        self.assertLessEqual(len(context["git"]["changes"]), 3)
        self.assertTrue(context["tree"]["truncated"])
        self.assertTrue(context["git"]["dirty"])
        self.assertTrue(context["git"]["truncated"])
        self.assertEqual(context["git"]["head_subject"], "seed project")
        self.assertNotIn(secret_contents, repr(context))

    def test_context_does_not_refresh_index_or_change_project_files(self) -> None:
        self._commit_seed()
        (self.repo / "README.md").write_text("dirty but untouched\n", encoding="utf-8")
        index = self.repo / ".git" / "index"
        before_index = index.read_bytes()
        before_mtime = index.stat().st_mtime_ns
        before_file = (self.repo / "README.md").read_bytes()

        context = captain_context(self.repo)

        self.assertTrue(context["git"]["dirty"])
        self.assertEqual(index.read_bytes(), before_index)
        self.assertEqual(index.stat().st_mtime_ns, before_mtime)
        self.assertEqual((self.repo / "README.md").read_bytes(), before_file)


if __name__ == "__main__":
    unittest.main()
