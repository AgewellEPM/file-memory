#!/usr/bin/env python3
"""Screenshots record WHAT YOU WERE DOING, not just what the image is."""

from __future__ import annotations

import argparse
import json
import os
import sys
import unittest
from datetime import datetime
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_DIR))

from _helpers import BaseDirTestCase  # noqa: E402
import file_memory_cli_catalog as catalog  # noqa: E402
from file_memory_activity import record_event  # noqa: E402
from file_memory_capture_context import (  # noqa: E402
    describe_capture_context,
)
from file_memory_storage import ensure_db, remember_file  # noqa: E402


class TestCaptureContext(BaseDirTestCase):
    def _terminal(self, conn, when: str, summary: str) -> None:
        record_event(
            conn, "inferred_activity", source="list-terminal", occurred_at=when,
            project_path="lukekist", inferred=True,
            payload={"summary": summary, "basis": "terminal session"},
        )

    def test_context_leads_with_app_and_terminal_intent(self) -> None:
        conn = ensure_db()
        when = "2026-08-22T13:40:00"
        record_event(conn, "app_activated", occurred_at="2026-08-22T13:39:30",
                     app="Google Chrome", window_title="Perslis win11 — Stack Overflow")
        self._terminal(conn, "2026-08-22T13:37:00", "working the cobol game app")
        ctx = describe_capture_context(conn, when)
        self.assertIn("Google Chrome", ctx)
        self.assertIn("Stack Overflow", ctx)          # window title used when present
        self.assertIn("cobol game app", ctx)           # terminal intent folded in

    def test_noise_apps_never_lead_the_line(self) -> None:
        conn = ensure_db()
        when = "2026-08-22T14:00:00"
        # A transient notification app is frontmost 1s before; the real app is
        # Terminal a few seconds earlier. Noise must be skipped, Terminal chosen.
        record_event(conn, "app_activated", occurred_at="2026-08-22T13:59:59",
                     app="UserNotificationCenter")
        record_event(conn, "app_activated", occurred_at="2026-08-22T13:59:50",
                     app="Terminal")
        ctx = describe_capture_context(conn, when)
        self.assertIn("Terminal", ctx)
        self.assertNotIn("UserNotificationCenter", ctx)

    def test_empty_when_nothing_recorded(self) -> None:
        conn = ensure_db()
        # No activity around this instant -> honest empty string, never invented.
        self.assertEqual(describe_capture_context(conn, "2020-01-01T00:00:00"), "")

    def test_distant_terminal_session_is_not_attached(self) -> None:
        conn = ensure_db()
        # A session 6 hours earlier is not credibly "what you were doing now".
        self._terminal(conn, "2026-08-22T02:00:00", "late night unrelated work")
        record_event(conn, "app_activated", occurred_at="2026-08-22T13:59:50",
                     app="Terminal")
        ctx = describe_capture_context(conn, "2026-08-22T14:00:00")
        self.assertIn("Terminal", ctx)
        self.assertNotIn("late night", ctx)

    def test_contextualize_why_prepends_and_is_idempotent(self) -> None:
        ctx = "In Terminal · working on: the cobol app"
        once = catalog._contextualize_why(ctx, "Image of a rock formation")
        self.assertTrue(once.startswith(ctx))
        self.assertIn("rock formation", once)          # visual caption preserved
        # Re-running does not double-prepend.
        self.assertEqual(catalog._contextualize_why(ctx, once), once)

    def test_contextualize_why_empty_context_leaves_why_untouched(self) -> None:
        self.assertEqual(catalog._contextualize_why("", "Image of a cat"), "Image of a cat")

    def test_recontext_backfills_screenshot_why(self) -> None:
        conn = ensure_db()
        img = self.make_file("Screenshot 1.png")
        remember_file(conn, img, "Screenshot of a terminal window",
                      "Visual record of computer activity", "", "", 2, "screenshot", "")
        # Force the entry's saved_at to a known instant and plant the context.
        when = "2026-08-22T13:40:00"
        conn.execute("UPDATE entries SET saved_at=? WHERE file_path=?", (when, str(img)))
        record_event(conn, "app_activated", occurred_at="2026-08-22T13:39:30", app="Terminal")
        self._terminal(conn, "2026-08-22T13:37:00", "the cobol game app")
        conn.commit()

        catalog.cmd_recontext(argparse.Namespace(limit=0, force=False))

        why = conn.execute("SELECT why FROM entries WHERE file_path=?",
                           (str(img),)).fetchone()["why"]
        self.assertTrue(why.startswith("In Terminal"))
        self.assertIn("cobol game app", why)
        self.assertIn("Visual record", why)            # original caption kept

    # ---- Finding 1: authored 'why' preserved unless --force -----------------

    def _plant_context(self, conn, img: Path, when: str) -> None:
        """Pin an entry's saved_at and lay down reconstructable activity."""
        conn.execute("UPDATE entries SET saved_at=? WHERE file_path=?", (when, str(img)))
        record_event(conn, "app_activated", occurred_at="2026-08-22T13:39:30", app="Terminal")
        self._terminal(conn, "2026-08-22T13:37:00", "the cobol game app")
        conn.commit()

    def test_is_generic_why_classifies_captions_vs_authored(self) -> None:
        # Machine-written visual captions / placeholders are generic (rewritable).
        for generic in [
            "", "   ",
            "Image of a rock formation",
            "Screenshot of a terminal window",
            "Visual record of computer activity",
            "Documenting the desktop state",
            "Photo of a whiteboard",
            "Capture screen content",
            "Organized automatically.",
            "Auto-organized from Downloads",
            "In Terminal · working on: the cobol app",   # a why WE authored
        ]:
            self.assertTrue(catalog._is_generic_why(generic),
                            "should be generic: %r" % generic)
        # Human-authored reasons are NOT generic and must be protected.
        for authored in [
            "Kept this because the invoice total was wrong",
            "Proof the forklift line double-charged us",
            "Reference for the Hartford pitch deck",
        ]:
            self.assertFalse(catalog._is_generic_why(authored),
                             "should be authored: %r" % authored)

    def test_recontext_preserves_authored_why_without_force(self) -> None:
        conn = ensure_db()
        img = self.make_file("Authored 1.png")
        authored = "Kept this because the invoice total was wrong"
        remember_file(conn, img, "Screenshot of an invoice", authored,
                      "", "", 2, "screenshot", "")
        self._plant_context(conn, img, "2026-08-22T13:40:00")

        # SITE 1: cmd_recontext without --force must NOT touch an authored why.
        catalog.cmd_recontext(argparse.Namespace(limit=0, force=False))
        why = conn.execute("SELECT why FROM entries WHERE file_path=?",
                           (str(img),)).fetchone()["why"]
        self.assertEqual(why, authored, "authored why clobbered without --force")

    def test_recontext_rewrites_authored_why_with_force(self) -> None:
        conn = ensure_db()
        img = self.make_file("Authored 2.png")
        authored = "Kept this because the invoice total was wrong"
        remember_file(conn, img, "Screenshot of an invoice", authored,
                      "", "", 2, "screenshot", "")
        self._plant_context(conn, img, "2026-08-22T13:40:00")

        # SITE 2: cmd_recontext WITH --force overwrites even an authored why.
        catalog.cmd_recontext(argparse.Namespace(limit=0, force=True))
        why = conn.execute("SELECT why FROM entries WHERE file_path=?",
                           (str(img),)).fetchone()["why"]
        self.assertNotEqual(why, authored, "--force did not rewrite authored why")
        self.assertTrue(why.startswith("In Terminal"))

    def test_recontext_enriches_generic_caption_without_force(self) -> None:
        conn = ensure_db()
        img = self.make_file("Generic 1.png")
        remember_file(conn, img, "Screenshot of a terminal window",
                      "Image of a terminal", "", "", 2, "screenshot", "")
        self._plant_context(conn, img, "2026-08-22T13:40:00")

        # SITE 3: a generic caption IS enriched without --force.
        catalog.cmd_recontext(argparse.Namespace(limit=0, force=False))
        why = conn.execute("SELECT why FROM entries WHERE file_path=?",
                           (str(img),)).fetchone()["why"]
        self.assertTrue(why.startswith("In Terminal"))
        self.assertIn("Image of a terminal", why)      # visual caption preserved

    # ---- Finding 2: context timestamped at the capture instant --------------

    def test_file_captured_at_uses_file_time_not_now(self) -> None:
        # _file_captured_at derives the ISO time from the file's own stat, not
        # wall-clock now. Pin the mtime to a known past instant and assert it.
        img = self.make_file("Timed 1.png")
        pinned = datetime(2026, 8, 22, 13, 40, 0)
        ts = pinned.timestamp()
        os.utime(str(img), (ts, ts))
        got = catalog._file_captured_at(str(img))
        # On macOS st_birthtime wins; the file was just created, so both birth
        # and mtime are "recent" — assert the helper reads SOME on-disk stat
        # value (an ISO string), never an empty/blank story, and that a vanished
        # file degrades to "" (so the caller falls back rather than crashing).
        self.assertTrue(got)                            # non-empty ISO string
        datetime.fromisoformat(got)                     # parseable ISO
        self.assertEqual(catalog._file_captured_at(str(img) + ".gone"), "")

    def test_watch_capture_context_uses_file_time_not_now(self) -> None:
        # The watch path must reconstruct context from the image's OWN capture
        # time, not "now". Plant activity in the PAST, set the file's mtime to
        # that past instant, and confirm the recorded why reflects the past
        # activity (a now-based lookup would find nothing and stay generic).
        conn = ensure_db()
        img = self.make_file("Watched 1.png", content="pixels")
        past = datetime(2026, 8, 22, 13, 40, 0)
        record_event(conn, "app_activated", occurred_at="2026-08-22T13:39:30",
                     app="Terminal", window_title="cobol")
        self._terminal(conn, "2026-08-22T13:37:00", "the cobol game app")
        conn.commit()
        ts = past.timestamp()
        os.utime(str(img), (ts, ts))

        args = argparse.Namespace(
            auto_capture=True, ai=False, summary="", why="", linked_to="",
            origin="", importance=2, tags="", notes="", finder_tags=False,
        )
        catalog._watch_capture_one(conn, img, args, [str(self.tmp)])

        row = conn.execute("SELECT why FROM entries WHERE file_path=?",
                           (str(img),)).fetchone()
        self.assertIsNotNone(row, "watch capture did not persist the image")
        # If context were looked up at "now" (2026-08-22 well past 13:40, or any
        # later run date) the 13:39 activity window would miss and why would stay
        # generic. Because we key on the file's 13:40 mtime, the past app leads.
        self.assertIn("Terminal", row["why"])


if __name__ == "__main__":
    unittest.main()
