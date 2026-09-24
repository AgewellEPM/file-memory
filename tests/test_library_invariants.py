#!/usr/bin/env python3
"""Library modules never raise SystemExit; they raise typed errors."""

from __future__ import annotations

import argparse
import sys
import unittest
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_DIR))

from _helpers import BaseDirTestCase  # noqa: E402
from file_memory_config import parse_datetime  # noqa: E402
from file_memory_ops import (  # noqa: E402
    _resolve_organize_roots,
    _resolve_watch_roots,
)
from file_memory_storage import (  # noqa: E402
    ensure_db,
    preview_cache_path,
    remember_file,
)


class TestNoLibrarySystemExit(BaseDirTestCase):
    def test_parse_datetime_bad_input_raises_valueerror(self) -> None:
        with self.assertRaises(ValueError):
            parse_datetime("notadate")

    def test_remember_file_missing_path_raises_filenotfound(self) -> None:
        conn = ensure_db()
        with self.assertRaises(FileNotFoundError):
            remember_file(conn, Path("/nonexistent/x.txt"), "s", "w", "", "", 3, "", "")

    def test_preview_cache_identity_changes_with_source_revision(self) -> None:
        path = self.make_file("capture.png", "first")
        first = preview_cache_path(path)
        path.write_text("a different image revision")
        second = preview_cache_path(path)
        self.assertNotEqual(first, second)
        self.assertEqual(first.parent, self.tmp / "base" / "previews")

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
            # file_memory_video.py was split into these sibling library
            # modules; the facade keeps only the cmd_videos CLI edge.
            "file_memory_video_schema.py",
            "file_memory_video_redact.py",
            "file_memory_video_discovery.py",
            "file_memory_video_vision.py",
            "file_memory_video_synthesis.py",
            "file_memory_video_persist.py",
            "file_memory_video_sidecars.py",
            "file_memory_video_behavior.py",
            "file_memory_video_behavior_render.py",
            "file_memory_video_service.py",
            "file_memory_video_processor.py",
            # file_memory_storage.py was split into these library leaves.
            "file_memory_storage_schema.py",
            "file_memory_storage_graph.py",
            # file_memory_journal.py was split into these library leaves; the
            # facade keeps the writers and the journal/scribe CLI edges.
            "file_memory_journal_compose.py",
            "file_memory_journal_summary.py",
            # file_memory_ai_history.py was split into these library leaves;
            # the facade keeps the cmd_ai_history CLI edge.
            "file_memory_ai_history_sources.py",
            "file_memory_ai_history_reconstruct.py",
            # file_memory_activity.py was split into these library leaves.
            "file_memory_activity_events.py",
            "file_memory_activity_rollup.py",
            # NOTE: file_memory_cli_commands.py and file_memory_cli_parser.py
            # are deliberately absent — they are CLI edges, and converting a
            # library error into SystemExit is exactly their job.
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
