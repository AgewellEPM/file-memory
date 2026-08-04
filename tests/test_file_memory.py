#!/usr/bin/env python3
"""Regression tests for file_memory.

Run:  python3 -m unittest discover -s tests -v
Each multi-site fix pins the invariant on EVERY site it touched, with the
file/site named in the test, so a regressed sibling is identifiable without
re-running the original bug.
"""

from __future__ import annotations

import argparse
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_DIR))

from file_memory_config import parse_datetime, set_base_dir  # noqa: E402
from file_memory_ops import _resolve_organize_roots, _resolve_watch_roots  # noqa: E402
from file_memory_storage import ensure_db, remember_file  # noqa: E402


class BaseDirTestCase(unittest.TestCase):
    """Isolate every test in a throwaway metadata base dir."""

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="fm_test_"))
        set_base_dir(str(self.tmp / "base"))

    def tearDown(self) -> None:
        set_base_dir(None)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def make_file(self, name: str = "sample.txt", content: str = "hello") -> Path:
        path = self.tmp / name
        path.write_text(content)
        return path


# ---------------------------------------------------------------------------
# Task 2 — no SystemExit from library code (kills MCP server / watch loop)
# ---------------------------------------------------------------------------

class TestNoLibrarySystemExit(BaseDirTestCase):
    def test_parse_datetime_bad_input_raises_valueerror(self) -> None:
        with self.assertRaises(ValueError):
            parse_datetime("notadate")

    def test_remember_file_missing_path_raises_filenotfound(self) -> None:
        conn = ensure_db()
        with self.assertRaises(FileNotFoundError):
            remember_file(conn, Path("/nonexistent/x.txt"), "s", "w", "", "", 3, "", "")

    def test_resolve_watch_roots_invalid_raises_valueerror(self) -> None:
        args = argparse.Namespace(path=["/nonexistent-root-xyz"], all=False)
        with self.assertRaises(ValueError):
            _resolve_watch_roots(args)

    def test_resolve_organize_roots_invalid_raises_valueerror(self) -> None:
        args = argparse.Namespace(path=["/nonexistent-root-xyz"], all=False)
        with self.assertRaises(ValueError):
            _resolve_organize_roots(args)

    def test_no_raise_systemexit_in_any_library_module(self) -> None:
        # Invariant pinned per file: library modules must never SystemExit.
        library_files = [
            "file_memory_config.py",
            "file_memory_storage.py",
            "file_memory_search.py",
            "file_memory_ai.py",
            "file_memory_ops.py",
        ]
        import re

        for name in library_files:
            with self.subTest(file=name):
                source = (PROJECT_DIR / name).read_text()
                self.assertIsNone(
                    re.search(r"^\s*raise SystemExit", source, re.MULTILINE),
                    f"{name} raises SystemExit — library code must raise "
                    "ValueError/FileNotFoundError and let the CLI edge convert",
                )


if __name__ == "__main__":
    unittest.main()
