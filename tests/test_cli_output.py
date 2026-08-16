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

if __name__ == "__main__":
    unittest.main()
