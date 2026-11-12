#!/usr/bin/env python3
"""AI day-narrative layer: model-authored story cached per day.

Pins the contract that fixes "the day summary says the same thing every
day": build_day_summary overlays a cached model-authored narrative, past
days keep their story unconditionally, today's story only applies while its
fingerprint matches, and a provider failure raises (never a fake refresh).
"""

from __future__ import annotations

import json
from datetime import date, timedelta
from unittest import mock

from _helpers import BaseDirTestCase

import file_memory_journal as journal
from file_memory_storage import ensure_db


class AINarrativeStoreTests(BaseDirTestCase):
    def setUp(self):
        super().setUp()
        self.conn = ensure_db()

    def tearDown(self):
        self.conn.close()
        super().tearDown()

    def test_write_ai_narrative_persists_and_reloads(self):
        with mock.patch("file_memory_providers.complete_text",
                        return_value=("A real story for the day, long enough to count as prose.", "local")):
            record = journal.write_ai_narrative(self.conn, date.today())
        self.assertEqual(record["provider"], "local")
        loaded = journal.load_ai_narrative(date.today())
        self.assertIsNotNone(loaded)
        self.assertEqual(loaded["narrative"],
                         "A real story for the day, long enough to count as prose.")
        self.assertTrue(journal.ai_narrative_path(date.today()).is_file())

    def test_write_ai_narrative_honors_explicit_provider_and_model(self):
        with mock.patch("file_memory_providers.complete_text",
                        return_value=("A grok-authored story with plenty of substance in it.", "grok")) as call:
            journal.write_ai_narrative(self.conn, date.today(),
                                       provider="grok", model="grok-4")
        self.assertEqual(call.call_args.kwargs.get("provider"), "grok")
        self.assertEqual(call.call_args.kwargs.get("model"), "grok-4")

    def test_no_provider_answer_raises_and_writes_nothing(self):
        with mock.patch("file_memory_providers.complete_text",
                        return_value=(None, None)):
            with self.assertRaises(ValueError):
                journal.write_ai_narrative(self.conn, date.today())
        self.assertIsNone(journal.load_ai_narrative(date.today()))

    def test_json_wrapped_prose_is_unwrapped(self):
        wrapped = json.dumps({"date": "2026-09-12",
                              "journal_entry": "I spent the morning on GhostBridge, "
                                               "salvaging the 9:39 AM controller state."})
        with mock.patch("file_memory_providers.complete_text",
                        return_value=(wrapped, "local")):
            record = journal.write_ai_narrative(self.conn, date.today())
        self.assertNotIn("{", record["narrative"])
        self.assertIn("GhostBridge", record["narrative"])

    def test_nested_json_prose_is_unwrapped(self):
        nested = json.dumps({"2026-09-07": {
            "summary": "The day was primarily dedicated to Jeeves grounding "
                       "and vcard capture across the legacy fleet."}})
        with mock.patch("file_memory_providers.complete_text",
                        return_value=(nested, "local")):
            record = journal.write_ai_narrative(self.conn, date.today())
        self.assertIn("Jeeves grounding", record["narrative"])
        self.assertNotIn("{", record["narrative"])

    def test_fenced_output_is_unwrapped(self):
        fenced = "```\nA fenced but perfectly good story about the day's work.\n```"
        with mock.patch("file_memory_providers.complete_text",
                        return_value=(fenced, "local")):
            record = journal.write_ai_narrative(self.conn, date.today())
        self.assertEqual(record["narrative"],
                         "A fenced but perfectly good story about the day's work.")

    def test_empty_json_answer_is_rejected(self):
        with mock.patch("file_memory_providers.complete_text",
                        return_value=("{ }", "local")):
            with self.assertRaises(ValueError):
                journal.write_ai_narrative(self.conn, date.today())
        self.assertIsNone(journal.load_ai_narrative(date.today()))

    def test_load_rejects_blank_narrative(self):
        path = journal.ai_narrative_path(date.today())
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"narrative": "   "}), encoding="utf-8")
        self.assertIsNone(journal.load_ai_narrative(date.today()))


class AINarrativeOverlayTests(BaseDirTestCase):
    """One assertion per overlay site/behavior in build_day_summary."""

    def setUp(self):
        super().setUp()
        self.conn = ensure_db()

    def tearDown(self):
        self.conn.close()
        super().tearDown()

    def _write_record(self, day, narrative, fingerprint):
        path = journal.ai_narrative_path(day)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({
            "date": day.isoformat(),
            "narrative": narrative,
            "provider": "local",
            # Unambiguously old: the 30-minute today-freshness window must
            # never accidentally cover this record, whatever the wall clock.
            "generated_at": "2020-01-01T00:00:00",
            "fingerprint": fingerprint,
        }), encoding="utf-8")

    def test_without_record_source_is_live_template(self):
        payload = journal.build_day_summary(self.conn, date.today())
        self.assertEqual(payload["narrative_source"], "live-template")

    def test_today_fresh_record_overlays_narrative(self):
        base = journal.build_day_summary(self.conn, date.today())
        self._write_record(date.today(), "Today's real story.",
                           journal._day_fingerprint(base))
        payload = journal.build_day_summary(self.conn, date.today())
        self.assertEqual(payload["narrative"], "Today's real story.")
        self.assertEqual(payload["narrative_source"], "ai:local")

    def test_today_stale_record_keeps_template_and_flags(self):
        # Old timestamp AND wrong fingerprint → genuinely stale.
        self._write_record(date.today(), "Old story.", "not-the-fingerprint")
        payload = journal.build_day_summary(self.conn, date.today())
        self.assertNotEqual(payload["narrative"], "Old story.")
        self.assertEqual(payload["narrative_source"], "live-template")
        self.assertTrue(payload.get("narrative_ai_stale"))

    def test_today_recent_record_survives_fingerprint_drift(self):
        # Today's inputs tick constantly (engaged seconds); a story written
        # minutes ago must still show even if the fingerprint moved on.
        from datetime import datetime
        path = journal.ai_narrative_path(date.today())
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({
            "date": date.today().isoformat(),
            "narrative": "Fresh story despite drift.",
            "provider": "local",
            "generated_at": datetime.now().isoformat(timespec="seconds"),
            "fingerprint": "already-drifted",
        }), encoding="utf-8")
        payload = journal.build_day_summary(self.conn, date.today())
        self.assertEqual(payload["narrative"], "Fresh story despite drift.")
        self.assertEqual(payload["narrative_source"], "ai:local")

    def test_past_day_record_overlays_even_with_mismatched_fingerprint(self):
        past = date.today() - timedelta(days=3)
        self._write_record(past, "The settled past story.", "whatever")
        payload = journal.build_day_summary(self.conn, past)
        self.assertEqual(payload["narrative"], "The settled past story.")
        self.assertEqual(payload["narrative_source"], "ai:local")


if __name__ == "__main__":  # pragma: no cover
    import unittest

    unittest.main()
