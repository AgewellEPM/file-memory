#!/usr/bin/env python3
"""Watcher hardening: None importance, atomicity, per-file isolation."""

from __future__ import annotations

import argparse
import io
import sys
import unittest
from unittest import mock
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_DIR))

from _helpers import BaseDirTestCase  # noqa: E402
from file_memory_ops import collect_capture_input  # noqa: E402
from file_memory_storage import ensure_db, remember_file  # noqa: E402


class TestWatcherHardening(BaseDirTestCase):
    def test_remember_file_importance_none_defaults_to_3(self) -> None:
        path = self.make_file()
        conn = ensure_db()
        entry_id = remember_file(conn, path, "s", "w", None, None, None, "", None)
        row = conn.execute("SELECT importance FROM entries WHERE id=?", (entry_id,)).fetchone()
        self.assertEqual(row["importance"], 3)

    def test_remember_file_is_atomic_on_bad_supersedes(self) -> None:
        path = self.make_file()
        conn = ensure_db()
        with self.assertRaises(ValueError):
            remember_file(conn, path, "s", "w", "", "", 3, "", "", supersedes="99999")
        count = conn.execute(
            "SELECT COUNT(*) AS c FROM entries WHERE file_path=?", (str(path),)
        ).fetchone()["c"]
        self.assertEqual(count, 0, "failed remember must not leave an orphaned entry row")

    def test_interactive_capture_enter_on_importance_yields_3(self) -> None:
        path = self.make_file()
        args = argparse.Namespace(
            summary="", why="", linked_to="", origin="", importance=None, tags="", notes=""
        )
        with mock.patch("builtins.input", return_value=""):
            _s, _w, _l, _o, importance, _t, _n = collect_capture_input(
                path, args, interactive=True
            )
        self.assertEqual(importance, 3)

    def test_watch_capture_survives_vanished_file(self) -> None:
        from file_memory_cli import _watch_capture_one

        conn = ensure_db()
        args = argparse.Namespace(
            auto_capture=True, ai=False, summary="", why="", linked_to="",
            origin="", importance=None, tags="", notes="", ai_model=None,
        )
        # Must not raise even though the file no longer exists.
        import io as _io

        with mock.patch("sys.stdout", _io.StringIO()), mock.patch("sys.stderr", _io.StringIO()):
            _watch_capture_one(conn, Path(self.tmp / "vanished.txt"), args, [str(self.tmp)])

if __name__ == "__main__":
    unittest.main()
