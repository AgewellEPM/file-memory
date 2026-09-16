#!/usr/bin/env python3
"""JSON CLI output contract and loud unreadable-root observability."""

from __future__ import annotations

import io
import json
import os
import sys
import unittest
from datetime import date as _date
from unittest import mock
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_DIR))

from _helpers import BaseDirTestCase  # noqa: E402
import file_memory_journal  # noqa: E402
from file_memory_ops import warn_unreadable_roots  # noqa: E402
from file_memory_storage import ensure_db, remember_file  # noqa: E402


class TestJsonCliOutput(BaseDirTestCase):
    def _seed(self) -> None:
        path = self.make_file("report.pdf")
        conn = ensure_db()
        remember_file(conn, path, "quarterly report", "board prep", "", "", 4, "work", "")

    def _run_cli(self, argv: list) -> dict:
        from file_memory_cli import build_parser

        stdout = io.StringIO()
        with mock.patch("sys.stdout", stdout):
            args = build_parser().parse_args(argv)
            args.func(args)
        return json.loads(stdout.getvalue())

    def test_ask_json_shape(self) -> None:
        self._seed()
        data = self._run_cli(["ask", "quarterly report today", "--json"])
        self.assertEqual(data["query"], "quarterly report today")
        self.assertIn(data["mode"], {"all-terms", "all-terms-stemmed", "any-term", "filter-only"})
        self.assertEqual(len(data["entries"]), 1)
        entry = data["entries"][0]
        for key in ("id", "file_path", "summary", "why", "importance", "tags", "saved_at"):
            self.assertIn(key, entry)
        self.assertTrue(data["window"][0])  # 'today' produced a window

    def test_search_json_shape(self) -> None:
        self._seed()
        data = self._run_cli(["search", "quarterly", "--json"])
        self.assertEqual(len(data["entries"]), 1)
        self.assertIn("files", data)

    def test_view_json_drilldown_shape(self) -> None:
        # The bar's detail pane contract: timeline + graph mapping per file.
        # (Resolved path: every production capture flow normalizes first.)
        path = self.make_file("report.pdf").resolve()
        conn = ensure_db()
        remember_file(conn, path, "quarterly report", "board prep", "acme", "", 4, "work", "")
        with mock.patch("file_memory_providers.complete_text", return_value=(None, None)):
            file_memory_journal.write_journal(conn, _date.today())

        data = self._run_cli(["view", str(path), "--json"])
        self.assertEqual(data["file_path"], str(path.resolve()))
        self.assertEqual(len(data["entries"]), 1)
        entry = data["entries"][0]
        self.assertEqual(entry["linked_to"], "acme")
        self.assertEqual(entry["why"], "board prep")
        self.assertEqual(data["preview"]["kind"], "binary")
        # Graph mapping: the file is evidence for today's journal claim.
        relations = {r["relation"] for r in data["relations"]}
        self.assertIn("evidence_for", relations)
        journal_side = " ".join(
            str(r.get("to") or "") + str(r.get("from") or "") for r in data["relations"]
        )
        self.assertIn("Daily journal", journal_side)

    def test_view_json_includes_readable_source_preview(self) -> None:
        path = self.make_file("Feature.swift", "import Foundation\nstruct Feature {}\n").resolve()
        data = self._run_cli(["view", str(path), "--json"])
        self.assertEqual(data["preview"]["kind"], "source")
        self.assertIn("struct Feature", data["preview"]["text"])
        self.assertFalse(data["preview"]["truncated"])


class TestUnreadableRootsAreLoud(BaseDirTestCase):
    def test_unreadable_root_is_reported_with_remediation(self) -> None:
        locked = self.tmp / "locked"
        locked.mkdir()
        os.chmod(locked, 0o000)
        try:
            stderr = io.StringIO()
            with mock.patch("sys.stderr", stderr):
                unreadable = warn_unreadable_roots([str(locked)])
            self.assertEqual(unreadable, [str(locked)])
            self.assertIn("denied access", stderr.getvalue())
            self.assertIn("Full Disk Access", stderr.getvalue())
        finally:
            os.chmod(locked, 0o755)

    def test_readable_root_stays_quiet(self) -> None:
        stderr = io.StringIO()
        with mock.patch("sys.stderr", stderr):
            unreadable = warn_unreadable_roots([str(self.tmp)])
        self.assertEqual(unreadable, [])
        self.assertEqual(stderr.getvalue(), "")

    def test_all_walks_surface_errors(self) -> None:
        # Per-site pin: every os.walk in ops must carry the onerror handler.
        source = (PROJECT_DIR / "file_memory_ops.py").read_text()
        walks = source.count("os.walk(")
        with_handler = source.count("onerror=_walk_error")
        self.assertEqual(
            walks,
            with_handler,
            f"{walks} os.walk call(s) but only {with_handler} pass onerror=_walk_error — "
            "a silent walk hides TCC denials",
        )

class TestOrganizeExecute(BaseDirTestCase):
    """Regression: cmd_organize's --plan branch once did a function-local
    ``from file_memory_ai import _sanitize_category``, shadowing the
    module-level name for the whole function scope and crashing the execute
    path with UnboundLocalError. Pin both branches, plus a source pin."""

    def _run(self, argv: list) -> str:
        from file_memory_cli import build_parser

        stdout = io.StringIO()
        with mock.patch("sys.stdout", stdout):
            args = build_parser().parse_args(argv)
            args.func(args)
        return stdout.getvalue()

    def _seed_dir(self) -> Path:
        src = self.tmp / "desk"
        src.mkdir()
        (src / "report.pdf").write_text("pdf")
        (src / "shot.png").write_text("png")
        (src / "notes.txt").write_text("txt")
        return src

    def test_execute_moves_files_no_crash(self) -> None:
        src = self._seed_dir()
        self._run(["organize", "--path", str(src), "--no-ai",
                   "--no-recursive", "--no-finder-tags"])
        organized = src / "Organized"
        moved = sorted(p.name for p in organized.rglob("*") if p.is_file())
        self.assertEqual(moved, ["notes.txt", "report.pdf", "shot.png"])
        self.assertEqual([p for p in src.iterdir() if p.is_file()], [])

    def test_plan_branch_still_emits_json(self) -> None:
        src = self._seed_dir()
        payload = json.loads(
            self._run(["organize", "--path", str(src), "--plan", "--no-recursive"])
        )
        self.assertEqual(payload["total"], 3)
        # Plan writes nothing.
        self.assertFalse((src / "Organized").exists())

    def test_source_pin_no_local_sanitize_import(self) -> None:
        # Source pin: any function-local import of _sanitize_category inside
        # cmd_organize re-introduces the UnboundLocalError shadow bug.
        import inspect

        import file_memory_cli

        body = inspect.getsource(file_memory_cli.cmd_organize)
        for line in body.splitlines():
            stripped = line.strip()
            if (stripped.startswith(("from ", "import "))
                    and "_sanitize_category" in stripped):
                self.fail(
                    "cmd_organize contains a local _sanitize_category import; "
                    "it shadows the module-level name and crashes the execute "
                    f"path: {line.strip()!r}"
                )


class TestViewEnrichment(BaseDirTestCase):
    """view --json must explain un-remembered files: honest auto-read
    facts plus which project (git repo) the file belongs to."""

    def _run_view(self, path: Path) -> dict:
        from file_memory_cli import build_parser

        stdout = io.StringIO()
        with mock.patch("sys.stdout", stdout):
            args = build_parser().parse_args(["view", str(path), "--json"])
            args.func(args)
        return json.loads(stdout.getvalue())

    def _make_repo(self) -> Path:
        import subprocess

        repo = self.tmp / "akabana"
        repo.mkdir()
        git = ["git", "-C", str(repo), "-c", "user.email=t@t", "-c", "user.name=t"]
        subprocess.run(git + ["init", "-q"], check=True)
        (repo / "config.yml").write_text("a: 1")
        subprocess.run(git + ["add", "config.yml"], check=True)
        subprocess.run(git + ["commit", "-qm", "add config"], check=True)
        return repo

    def test_unremembered_file_gets_inferred_and_project(self) -> None:
        repo = self._make_repo()
        data = self._run_view(repo / "config.yml")
        self.assertEqual(data["entries"], [])
        inferred = data["inferred"]
        self.assertEqual(inferred["category"], "Data")
        self.assertEqual(inferred["kind"], "yml")
        self.assertEqual(inferred["location"], str((repo / "config.yml").resolve().parent))
        self.assertIsNotNone(inferred["modified"])
        project = data["project"]
        self.assertEqual(project["name"], "akabana")
        self.assertEqual(project["relative_path"], "config.yml")
        self.assertTrue(project["tracked"])
        self.assertIn("add config", project["last_commit"])

    def test_untracked_file_is_honest_about_it(self) -> None:
        repo = self._make_repo()
        loose = repo / "scratch.txt"
        loose.write_text("wip")
        data = self._run_view(loose)
        self.assertFalse(data["project"]["tracked"])
        self.assertIsNone(data["project"]["last_commit"])

    def test_remembered_file_keeps_project_drops_inferred(self) -> None:
        repo = self._make_repo()
        target = (repo / "config.yml").resolve()
        conn = ensure_db()
        remember_file(conn, target, "akabana config", "pins env", "", "", 3, "work", "")
        data = self._run_view(target)
        self.assertIsNone(data["inferred"])
        self.assertEqual(data["project"]["name"], "akabana")


if __name__ == "__main__":
    unittest.main()
