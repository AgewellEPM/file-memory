#!/usr/bin/env python3
"""Storage correctness, migrate-on-move, and Finder-tag publishing."""

from __future__ import annotations

import io
import os
import shutil
import sys
import unittest
from datetime import date, datetime
from unittest import mock
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_DIR))

from _helpers import BaseDirTestCase  # noqa: E402
from file_memory_config import (  # noqa: E402
    SearchFilters,
    _metadata_sidecar_dir,
    _metadata_sidecar_path,
    parse_datetime_end,
)
from file_memory_storage import (  # noqa: E402
    _read_finder_tags,
    ensure_db,
    migrate_file_path,
    publish_finder_tags,
    remember_file,
    search_entries,
)


class TestStorageCorrectness(BaseDirTestCase):
    def test_parse_datetime_end_bare_date_includes_that_day(self) -> None:
        self.assertEqual(parse_datetime_end("2026-08-03"), datetime(2026, 8, 4, 0, 0))
        # Explicit timestamps are honored verbatim.
        self.assertEqual(
            parse_datetime_end("2026-08-03T15:30:00"), datetime(2026, 8, 3, 15, 30)
        )
        self.assertIsNone(parse_datetime_end(None))
        self.assertIsNone(parse_datetime_end(""))

    def test_until_today_returns_entries_saved_today(self) -> None:
        path = self.make_file()
        conn = ensure_db()
        remember_file(conn, path, "quarterly report", "review", "", "", 3, "", "")
        today_str = date.today().isoformat()
        filters = SearchFilters(query="", end=parse_datetime_end(today_str))
        rows = search_entries(conn, filters)
        self.assertEqual(len(rows), 1, "--until <today> must include today's entries")

    def test_all_until_sites_use_end_of_day_parser(self) -> None:
        # Multi-site pin: every 'until' consumer must route through
        # parse_datetime_end, named per file.
        sites = {
            "file_memory_cli_commands.py": 1,  # cmd_search
            "file_memory_mcp.py": 2,   # _mcp_search + _mcp_ask
        }
        for name, expected in sites.items():
            with self.subTest(file=name):
                source = (PROJECT_DIR / name).read_text()
                self.assertEqual(
                    source.count("parse_datetime_end("),
                    expected,
                    f"{name}: every --until/'until' must use parse_datetime_end",
                )

    def test_db_uses_wal_journal_mode(self) -> None:
        conn = ensure_db()
        mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
        self.assertEqual(mode.lower(), "wal")

    def test_sidecar_write_failure_is_loud_not_silent(self) -> None:
        path = self.make_file()
        conn = ensure_db()
        sidecar_dir = _metadata_sidecar_dir()
        os.chmod(sidecar_dir, 0o500)
        try:
            stderr = io.StringIO()
            with mock.patch("sys.stderr", stderr):
                entry_id = remember_file(conn, path, "s", "w", "", "", 3, "", "")
            self.assertIsInstance(entry_id, int)  # DB write still succeeds
            self.assertIn("could not write metadata sidecar", stderr.getvalue())
        finally:
            os.chmod(sidecar_dir, 0o755)


class TestMigrateOnMove(BaseDirTestCase):
    def test_move_migrates_entries_files_nodes_and_sidecar(self) -> None:
        old = self.make_file("report.pdf")
        conn = ensure_db()
        entry_id = remember_file(
            conn, old, "quarterly report", "board prep", "acme", "email", 4, "work", ""
        )

        new_dir = self.tmp / "Organized" / "PDFs"
        new_dir.mkdir(parents=True)
        new = new_dir / "report.pdf"
        shutil.move(str(old), str(new))
        migrate_file_path(conn, old, new)

        # entries follow
        row = conn.execute("SELECT file_path FROM entries WHERE id=?", (entry_id,)).fetchone()
        self.assertEqual(row["file_path"], str(new))
        # files row follows (old gone, new present)
        self.assertIsNone(
            conn.execute("SELECT 1 FROM files WHERE file_path=?", (str(old),)).fetchone()
        )
        self.assertIsNotNone(
            conn.execute("SELECT 1 FROM files WHERE file_path=?", (str(new),)).fetchone()
        )
        # graph nodes follow
        stale_nodes = conn.execute(
            "SELECT COUNT(*) AS c FROM memory_nodes WHERE file_path=?", (str(old),)
        ).fetchone()["c"]
        self.assertEqual(stale_nodes, 0)
        # sidecar follows (old key removed, new key present, content repointed)
        self.assertFalse(_metadata_sidecar_path(old).exists())
        new_sidecar = _metadata_sidecar_path(new)
        self.assertTrue(new_sidecar.exists())
        self.assertIn(str(new), new_sidecar.read_text())

    def test_move_onto_previously_tracked_path_merges_file_nodes(self) -> None:
        # Codex P2: destination already has an active file node -> the
        # unique (node_type, file_path) index must not abort migration.
        conn = ensure_db()
        dest = self.make_file("shared.txt", "old occupant")
        remember_file(conn, dest, "old occupant", "w", "", "", 3, "", "")
        source = self.make_file("incoming.txt", "new content")
        entry_id = remember_file(conn, source, "incoming doc", "w", "", "", 3, "", "")

        # Simulate an overwrite-move onto the tracked destination path.
        shutil.move(str(source), str(dest))
        migrate_file_path(conn, source, dest)  # must not raise

        row = conn.execute("SELECT file_path FROM entries WHERE id=?", (entry_id,)).fetchone()
        self.assertEqual(row["file_path"], str(dest))
        active_dest_nodes = conn.execute(
            "SELECT COUNT(*) AS c FROM memory_nodes WHERE node_type='file' AND file_path=? AND status='active'",
            (str(dest),),
        ).fetchone()["c"]
        self.assertEqual(active_dest_nodes, 1, "exactly one active file node after merge")
        stale = conn.execute(
            "SELECT COUNT(*) AS c FROM memory_nodes WHERE file_path=? AND status='active'",
            (str(source),),
        ).fetchone()["c"]
        self.assertEqual(stale, 0, "no active nodes may keep pointing at the old path")

    def test_organize_calls_migration_after_move(self) -> None:
        # Source pin: the organize command must migrate memory after shutil.move.
        source = (PROJECT_DIR / "file_memory_cli_commands.py").read_text()
        move_idx = source.find("shutil.move(str(source_path), str(target_path))")
        migrate_idx = source.find("migrate_file_path(conn, source_path, target_path)")
        self.assertGreater(move_idx, 0)
        self.assertGreater(migrate_idx, move_idx, "migrate_file_path must follow the move")


class TestFinderTags(BaseDirTestCase):
    def test_publish_and_read_back(self) -> None:
        path = self.make_file("tagged.txt")
        self.assertTrue(publish_finder_tags(path, "banking,screenshot"))
        self.assertEqual(_read_finder_tags(path), ["banking", "screenshot"])

    def test_merge_preserves_existing_user_tags(self) -> None:
        path = self.make_file("tagged.txt")
        publish_finder_tags(path, "Red\n6")  # user tag with Finder color suffix
        publish_finder_tags(path, "banking,red")  # 'red' dupes case-insensitively
        tags = _read_finder_tags(path)
        self.assertIn("Red\n6", tags)
        self.assertIn("banking", tags)
        self.assertEqual(len([t for t in tags if t.lower().startswith("red")]), 1)

    def test_remember_file_writes_finder_tags_by_default(self) -> None:
        path = self.make_file("doc.txt")
        conn = ensure_db()
        remember_file(conn, path, "s", "w", "", "", 3, "banking,finance", "")
        self.assertEqual(_read_finder_tags(path), ["banking", "finance"])

    def test_remember_file_finder_tags_opt_out(self) -> None:
        path = self.make_file("doc.txt")
        conn = ensure_db()
        remember_file(conn, path, "s", "w", "", "", 3, "banking", "", finder_tags=False)
        self.assertEqual(_read_finder_tags(path), [])

    def test_no_finder_tags_flag_wired_on_all_capture_commands(self) -> None:
        from file_memory_cli import build_parser

        parser = build_parser()
        # Per-site pin: every capture flow must expose the opt-out.
        for argv in (
            ["remember", "x", "--no-finder-tags"],
            ["capture", "x", "--no-finder-tags"],
            ["watch", "--no-finder-tags"],
            ["organize", "--no-finder-tags"],
        ):
            with self.subTest(command=argv[0]):
                self.assertFalse(parser.parse_args(argv).finder_tags)

    def test_publish_failure_never_raises(self) -> None:
        # Nonexistent file: xattr fails; capture must not care.
        self.assertFalse(
            publish_finder_tags(Path("/nonexistent/nope.txt"), "banking")
        )

if __name__ == "__main__":
    unittest.main()
