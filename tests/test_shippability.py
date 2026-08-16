#!/usr/bin/env python3
"""Shippability: version + doctor."""

from __future__ import annotations

import argparse
import io
import json
import subprocess
import sys
import unittest
from datetime import date as _date
from unittest import mock
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_DIR))

from _helpers import BaseDirTestCase  # noqa: E402
import file_memory_journal  # noqa: E402
from file_memory_storage import ensure_db, remember_file  # noqa: E402


class TestShippability(BaseDirTestCase):
    def test_version_flag(self) -> None:
        from file_memory_cli import build_parser
        from file_memory_config import FILE_MEMORY_VERSION

        stdout = io.StringIO()
        with mock.patch("sys.stdout", stdout), self.assertRaises(SystemExit):
            build_parser().parse_args(["--version"])
        self.assertIn(FILE_MEMORY_VERSION, stdout.getvalue())

    def test_doctor_runs_and_reports(self) -> None:
        from file_memory_doctor import cmd_doctor

        stdout = io.StringIO()
        try:
            with mock.patch("sys.stdout", stdout):
                cmd_doctor(argparse.Namespace())
        except SystemExit:
            pass  # failures on a CI-like env are acceptable; output must exist
        output = stdout.getvalue()
        self.assertIn("doctor", output)
        self.assertIn("catalog opens", output)

    def test_no_user_specific_paths_anywhere_tracked(self) -> None:
        # Full-repo pin (audit found README JSON blocks escaped the earlier
        # launcher-only pin — same multi-site lesson again): no tracked text
        # file may reference the author's home directory.
        import subprocess as sp

        tracked = sp.run(
            ["git", "ls-files"], cwd=PROJECT_DIR, stdout=sp.PIPE, text=True
        ).stdout.splitlines()
        needle = "/Users/" + "lukekist"  # split so this file passes its own scan
        for name in tracked:
            path = PROJECT_DIR / name
            if not path.is_file():
                continue
            try:
                content = path.read_text()
            except UnicodeDecodeError:
                continue
            with self.subTest(file=name):
                self.assertNotIn(needle, content, f"{name} hardcodes a user path")

    def test_graph_json_shape(self) -> None:
        path = self.make_file("g.txt").resolve()
        conn = ensure_db()
        remember_file(conn, path, "graph seed", "w", "proj", "", 3, "", "")
        data = self._run_cli_graph()
        self.assertGreaterEqual(len(data["nodes"]), 2)  # file + claim at least
        types = {n["type"] for n in data["nodes"]}
        self.assertIn("file", types)
        self.assertIn("claim", types)
        node_ids = {n["id"] for n in data["nodes"]}
        for edge in data["edges"]:
            self.assertIn(edge["from"], node_ids)
            self.assertIn(edge["to"], node_ids)

    def _run_cli_graph(self) -> dict:
        from file_memory_cli import build_parser

        stdout = io.StringIO()
        with mock.patch("sys.stdout", stdout):
            args = build_parser().parse_args(["graph", "--json"])
            args.func(args)
        return json.loads(stdout.getvalue())

    def test_detail_relations_hide_superseded_counterparts(self) -> None:
        # Re-running the journal supersedes old versions; the drill-down
        # pane must only show relations to the ACTIVE picture.
        path = self.make_file("r.txt").resolve()
        conn = ensure_db()
        remember_file(conn, path, "seed", "w", "", "", 3, "", "")
        with mock.patch("file_memory_providers.complete_text", return_value=(None, None)):
            file_memory_journal.write_journal(conn, _date.today())
            file_memory_journal.write_journal(conn, _date.today())  # supersedes v1
        from file_memory_cli import _view_relations

        relations = _view_relations(conn, str(path))
        journal_mentions = [
            r for r in relations
            if "Daily journal" in str(r.get("to") or "") + str(r.get("from") or "")
        ]
        self.assertEqual(len(journal_mentions), 1, "only the active journal version may appear")

    def test_mcp_version_matches_project_version(self) -> None:
        from file_memory_config import FILE_MEMORY_VERSION

        source = (PROJECT_DIR / "file_memory_mcp.py").read_text()
        self.assertIn('FILE_MEMORY_VERSION', source)
        self.assertNotIn('"version": "0.', source, "no hardcoded version strings")

if __name__ == "__main__":
    unittest.main()
