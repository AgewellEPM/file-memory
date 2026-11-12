#!/usr/bin/env python3
"""Tests for the first-class notes surface (file_memory_notes).

Embeddings are faked with a deterministic bag-of-words embedder so the suite is
hermetic and fast — no dependence on a live ollama. One guarded test exercises
the real ollama path and is skipped when the daemon is unreachable.

Per the repo's multi-site rule, each note surface (create / get / list / update
/ delete / related / search / chat-context / CLI edge) gets its own named
assertion, so a regression names the exact surface that broke.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import sqlite3
import unittest
import urllib.error
from contextlib import redirect_stdout

from _helpers import BaseDirTestCase, PROJECT_DIR

import file_memory_notes as notes
from file_memory_storage import ensure_db


def _fake_embed(text, *, timeout=30.0):
    """Deterministic bag-of-words vector: shared words -> high cosine."""
    text = (text or "").strip().lower()
    if not text:
        return None
    dim = 128
    vec = [0.0] * dim
    for word in text.split():
        bucket = int(hashlib.md5(word.encode("utf-8")).hexdigest(), 16) % dim
        vec[bucket] += 1.0
    return vec if any(vec) else None


class NotesTestCase(BaseDirTestCase):
    def setUp(self) -> None:
        super().setUp()
        # Swap in the deterministic embedder for hermetic ranking assertions.
        self._real_embed = notes.embed_text
        notes.embed_text = _fake_embed
        self.conn = ensure_db()
        notes.ensure_notes_schema(self.conn)

    def tearDown(self) -> None:
        notes.embed_text = self._real_embed
        super().tearDown()

    # -- create / get -------------------------------------------------------

    def test_create_get_roundtrip(self) -> None:
        note = notes.create_note(self.conn, "Title", "Body text here")
        self.assertTrue(note["embedded"], "create should embed via the embedder")
        got = notes.get_note(self.conn, note["id"])
        self.assertEqual(got["title"], "Title")
        self.assertEqual(got["body"], "Body text here")
        self.assertFalse(got["archived"])

    def test_create_requires_content(self) -> None:
        with self.assertRaises(ValueError):
            notes.create_note(self.conn, "   ", "   ")

    def test_get_missing_raises_filenotfound(self) -> None:
        with self.assertRaises(FileNotFoundError):
            notes.get_note(self.conn, "nope")

    # -- list ---------------------------------------------------------------

    def test_list_orders_pinned_then_recent_and_hides_archived(self) -> None:
        a = notes.create_note(self.conn, "Alpha", "one")
        b = notes.create_note(self.conn, "Beta", "two")
        notes.update_note(self.conn, b["id"], pinned=True)
        c = notes.create_note(self.conn, "Gamma", "three")
        notes.update_note(self.conn, c["id"], archived=True)

        listed = notes.list_notes(self.conn)
        titles = [n["title"] for n in listed]
        self.assertEqual(titles[0], "Beta", "pinned note sorts first")
        self.assertNotIn("Gamma", titles, "archived note hidden by default")
        self.assertIn("Alpha", titles)

        with_archived = [n["title"] for n in notes.list_notes(self.conn, include_archived=True)]
        self.assertIn("Gamma", with_archived, "include_archived surfaces archived notes")

    def test_list_and_search_filter_to_calendar_day(self) -> None:
        older = notes.create_note(self.conn, "Older project note", "alpha details")
        selected = notes.create_note(self.conn, "Selected project note", "alpha daily build")
        self.conn.execute(
            "UPDATE notes SET created_at=?, updated_at=? WHERE id=?",
            ("2026-08-25T09:00:00", "2026-08-25T09:00:00", older["id"]),
        )
        self.conn.execute(
            "UPDATE notes SET created_at=?, updated_at=? WHERE id=?",
            ("2026-08-26T10:00:00", "2026-08-26T10:00:00", selected["id"]),
        )
        self.conn.commit()

        listed = notes.list_notes(self.conn, day="2026-08-26")
        self.assertEqual([item["id"] for item in listed], [selected["id"]])
        searched = notes.semantic_search(
            self.conn, "alpha", day="2026-08-26", k=20
        )
        self.assertEqual([item["id"] for item in searched], [selected["id"]])

    # -- update -------------------------------------------------------------

    def test_update_reembeds_only_on_text_change(self) -> None:
        note = notes.create_note(self.conn, "Keep", "original body")
        h0 = notes._existing_source_hash(self.conn, note["id"])
        notes.update_note(self.conn, note["id"], pinned=True)  # metadata only
        h1 = notes._existing_source_hash(self.conn, note["id"])
        self.assertEqual(h0, h1, "metadata-only update must not re-embed")
        notes.update_note(self.conn, note["id"], body="entirely different body")
        h2 = notes._existing_source_hash(self.conn, note["id"])
        self.assertNotEqual(h0, h2, "body change must re-embed")

    def test_update_missing_raises(self) -> None:
        with self.assertRaises(FileNotFoundError):
            notes.update_note(self.conn, "nope", title="x")

    def test_update_cannot_empty_a_note(self) -> None:
        note = notes.create_note(self.conn, "Has title", "")
        with self.assertRaises(ValueError):
            notes.update_note(self.conn, note["id"], title="")

    # -- delete -------------------------------------------------------------

    def test_delete_removes_note_and_cascades_embedding(self) -> None:
        note = notes.create_note(self.conn, "Doomed", "body")
        notes.delete_note(self.conn, note["id"])
        with self.assertRaises(FileNotFoundError):
            notes.get_note(self.conn, note["id"])
        left = self.conn.execute(
            "SELECT COUNT(*) FROM note_embeddings WHERE note_id=?", (note["id"],)
        ).fetchone()[0]
        self.assertEqual(left, 0, "embedding row must be cascaded on delete")

    def test_delete_missing_raises(self) -> None:
        with self.assertRaises(FileNotFoundError):
            notes.delete_note(self.conn, "nope")

    # -- related ------------------------------------------------------------

    def test_related_ranks_by_meaning_and_excludes_self(self) -> None:
        forklift = notes.create_note(self.conn, "Forklift", "hydraulic lift repair warehouse")
        warehouse = notes.create_note(self.conn, "Warehouse", "hydraulic warehouse safety lift")
        notes.create_note(self.conn, "Recipe", "carbonara pasta eggs cheese")
        rel = notes.related_notes(self.conn, forklift["id"], k=5)
        ids = [n["id"] for n in rel]
        self.assertNotIn(forklift["id"], ids, "related must exclude the note itself")
        self.assertEqual(rel[0]["id"], warehouse["id"], "shared-vocabulary note ranks first")

    def test_related_falls_back_when_embedding_missing(self) -> None:
        forklift = notes.create_note(self.conn, "Forklift", "hydraulic lift warehouse")
        notes.create_note(self.conn, "Warehouse", "hydraulic warehouse lift")
        # Simulate an embedding that never got written (ollama was down).
        self.conn.execute("DELETE FROM note_embeddings WHERE note_id=?", (forklift["id"],))
        self.conn.commit()
        rel = notes.related_notes(self.conn, forklift["id"], k=5)
        self.assertTrue(rel, "must fall back to keyword search, not return empty")
        self.assertTrue(any("Warehouse" == n["title"] for n in rel))

    def test_related_filters_embedding_candidates_to_calendar_day(self) -> None:
        source = notes.create_note(self.conn, "Build", "alpha project daily build")
        older = notes.create_note(self.conn, "Older", "alpha project daily build")
        selected = notes.create_note(self.conn, "Selected", "alpha project daily build")
        self.conn.execute(
            "UPDATE notes SET created_at=?, updated_at=? WHERE id=?",
            ("2026-08-25T09:00:00", "2026-08-25T09:00:00", older["id"]),
        )
        for note_id in (source["id"], selected["id"]):
            self.conn.execute(
                "UPDATE notes SET created_at=?, updated_at=? WHERE id=?",
                ("2026-08-26T10:00:00", "2026-08-26T10:00:00", note_id),
            )
        self.conn.commit()

        related = notes.related_notes(
            self.conn, source["id"], day="2026-08-26", k=10
        )
        self.assertEqual([item["id"] for item in related], [selected["id"]])

    def test_related_keyword_fallback_respects_calendar_day(self) -> None:
        source = notes.create_note(self.conn, "Build", "alpha project daily build")
        older = notes.create_note(self.conn, "Older", "alpha project daily build")
        selected = notes.create_note(self.conn, "Selected", "alpha project daily build")
        self.conn.execute("DELETE FROM note_embeddings WHERE note_id=?", (source["id"],))
        self.conn.execute(
            "UPDATE notes SET created_at=?, updated_at=? WHERE id=?",
            ("2026-08-25T09:00:00", "2026-08-25T09:00:00", older["id"]),
        )
        for note_id in (source["id"], selected["id"]):
            self.conn.execute(
                "UPDATE notes SET created_at=?, updated_at=? WHERE id=?",
                ("2026-08-26T10:00:00", "2026-08-26T10:00:00", note_id),
            )
        self.conn.commit()

        related = notes.related_notes(
            self.conn, source["id"], day="2026-08-26", k=10
        )
        self.assertEqual([item["id"] for item in related], [selected["id"]])

    # -- search -------------------------------------------------------------

    def test_semantic_search_ranks_relevant_first(self) -> None:
        notes.create_note(self.conn, "Forklift", "hydraulic lift repair")
        notes.create_note(self.conn, "Recipe", "carbonara pasta eggs")
        hits = notes.semantic_search(self.conn, "hydraulic repair", k=2)
        self.assertEqual(hits[0]["title"], "Forklift")
        self.assertIn("score", hits[0])

    def test_search_text_fallback_when_embedder_down(self) -> None:
        notes.create_note(self.conn, "Forklift", "hydraulic lift repair")
        notes.embed_text = lambda text, *, timeout=30.0: None  # simulate ollama down
        hits = notes.semantic_search(self.conn, "hydraulic", k=5)
        self.assertTrue(hits, "keyword fallback must still find matches offline")
        self.assertEqual(hits[0]["title"], "Forklift")
        self.assertNotIn("score", hits[0], "text fallback rows carry no cosine score")

    def test_empty_query_returns_recent_list(self) -> None:
        notes.create_note(self.conn, "One", "body")
        hits = notes.semantic_search(self.conn, "   ", k=5)
        self.assertEqual(len(hits), 1)

    def test_unembedded_note_still_findable(self) -> None:
        # A note created while the embedder is down (no embedding row) must not
        # vanish from semantic search — it should surface via keyword merge.
        notes.embed_text = lambda text, *, timeout=30.0: None
        notes.create_note(self.conn, "Offline forklift", "hydraulic leak logged offline")
        notes.embed_text = _fake_embed
        notes.create_note(self.conn, "Recipe", "carbonara pasta eggs")
        titles = [h["title"] for h in notes.semantic_search(self.conn, "hydraulic forklift", k=5)]
        self.assertIn("Offline forklift", titles)

    def test_failed_reembed_drops_stale_vector(self) -> None:
        note = notes.create_note(self.conn, "Recipe", "carbonara pasta")
        self.assertIsNotNone(notes._existing_source_hash(self.conn, note["id"]))
        notes.embed_text = lambda text, *, timeout=30.0: None  # ollama goes down
        notes.update_note(self.conn, note["id"], body="unrelated spacecraft telemetry")
        left = self.conn.execute(
            "SELECT COUNT(*) FROM note_embeddings WHERE note_id=?", (note["id"],)
        ).fetchone()[0]
        self.assertEqual(left, 0, "stale vector must be dropped when re-embed fails")

    def test_malformed_embedding_blob_is_skipped_not_fatal(self) -> None:
        corrupt = notes.create_note(self.conn, "Corrupt", "hydraulic lift")
        # A second, valid note so _rank is non-empty — this forces the corrupt
        # note to surface via the keyword merge, not the empty-ranked fallback.
        notes.create_note(self.conn, "Valid hydraulic", "hydraulic pump service")
        self.conn.execute(
            "UPDATE note_embeddings SET vec=? WHERE note_id=?", (b"\x00\x01\x02", corrupt["id"])
        )
        self.conn.commit()
        # Search must degrade gracefully rather than raise struct.error, and the
        # corrupt-embedding note must still be reachable by keyword.
        hits = notes.semantic_search(self.conn, "hydraulic", k=5)
        titles = [h["title"] for h in hits]
        self.assertIn("Corrupt", titles)
        self.assertIn("Valid hydraulic", titles)

    # -- chat context -------------------------------------------------------

    def test_notes_context_applies_relevance_floor(self) -> None:
        notes.create_note(self.conn, "Forklift", "hydraulic lift repair")
        # Relevant query shares vocabulary -> cosine 1.0 -> injected.
        strong = notes.notes_context_for(self.conn, "hydraulic lift repair", limit=4)
        self.assertIn("Forklift", strong)
        # Disjoint vocabulary -> cosine 0.0 -> below floor -> nothing.
        weak = notes.notes_context_for(self.conn, "astronomy telescope nebula", limit=4)
        self.assertEqual(weak, "", "below-floor notes must not be injected")

    def test_notes_context_empty_when_no_notes(self) -> None:
        self.assertEqual(notes.notes_context_for(self.conn, "anything"), "")

    def test_notes_context_filters_to_calendar_day(self) -> None:
        older = notes.create_note(self.conn, "Older", "hydraulic lift repair")
        selected = notes.create_note(self.conn, "Selected", "hydraulic lift repair")
        self.conn.execute(
            "UPDATE notes SET created_at=?, updated_at=? WHERE id=?",
            ("2026-08-25T09:00:00", "2026-08-25T09:00:00", older["id"]),
        )
        self.conn.execute(
            "UPDATE notes SET created_at=?, updated_at=? WHERE id=?",
            ("2026-08-26T10:00:00", "2026-08-26T10:00:00", selected["id"]),
        )
        self.conn.commit()

        context = notes.notes_context_for(
            self.conn, "hydraulic lift repair", day="2026-08-26", limit=10
        )
        self.assertIn("Selected", context)
        self.assertNotIn("Older", context)

    # -- CLI edge (never SystemExit; always JSON) ---------------------------

    def _run_cmd(self, **kwargs) -> dict:
        ns = argparse.Namespace(
            action=kwargs.get("action"),
            id=kwargs.get("id"),
            title=kwargs.get("title"),
            body=kwargs.get("body"),
            tags=kwargs.get("tags"),
            query=kwargs.get("query"),
            limit=kwargs.get("limit"),
            pinned=kwargs.get("pinned"),
            archived=kwargs.get("archived", False),
            archived_set=kwargs.get("archived_set"),
            date=kwargs.get("date"),
        )
        buf = io.StringIO()
        with redirect_stdout(buf):
            notes.cmd_notes(ns)  # must not raise SystemExit
        return json.loads(buf.getvalue().strip())

    def test_cmd_create_and_list_emit_json(self) -> None:
        created = self._run_cmd(action="create", title="CLI note", body="via edge")
        self.assertEqual(created["title"], "CLI note")
        listed = self._run_cmd(action="list")
        self.assertEqual(listed[0]["title"], "CLI note")

    def test_cmd_get_missing_emits_error_not_exit(self) -> None:
        out = self._run_cmd(action="get", id="does-not-exist")
        self.assertTrue(out.get("not_found"))
        self.assertIn("error", out)

    def test_cmd_create_empty_emits_validation_error(self) -> None:
        out = self._run_cmd(action="create", title="", body="")
        self.assertIn("error", out)
        self.assertNotIn("not_found", out)


class NotesViewPinRegressionTestCase(unittest.TestCase):
    """Source-regex guards over bar/NotesView.swift for the pin-state fixes.

    Two Swift-side bugs were fixed and each gets its OWN named assertion so a
    regression tells us exactly which site broke (per the repo multi-site rule):

      SITE 1 (pin button config, ~line 331): pinButton was a momentary
              NSButton but togglePin() relies on persistent .on/.off state, so
              the visual pin state reverted. It must use a toggle type.
      SITE 2 (create path, ~persist(silent:)): a NEW note's pin choice was
              dropped because "notes create" sent only title/body/tags. The
              create args must carry --pinned.
      SITE 3 (togglePin compose branch): with a .pushOnPushOff button the
              type auto-flips .state, so togglePin() must NOT manually flip it
              again (a manual flip double-toggles and cancels the change).
    """

    @classmethod
    def setUpClass(cls) -> None:
        cls.source = (PROJECT_DIR / "bar" / "NotesView.swift").read_text()

    def test_site1_pin_button_is_a_persistent_toggle(self) -> None:
        # The pin button must use a stateful toggle type so .state persists.
        self.assertIn(
            "pinButton.setButtonType(.pushOnPushOff)",
            self.source,
            "SITE 1 (NotesView.swift pin config): pinButton must be a toggle "
            "type so its .on/.off state persists across clicks",
        )

    def test_site2_create_path_passes_pinned(self) -> None:
        # The create branch must forward the compose pin state to the backend.
        self.assertIn(
            'args += ["--pinned", isPinned ? "1" : "0"]',
            self.source,
            "SITE 2 (NotesView.swift create path): notes create must carry "
            "--pinned so a new note's pin choice is not silently discarded",
        )
        # And it must read the pin button's actual state to build that flag.
        self.assertIn(
            "let isPinned = pinButton.state == .on",
            self.source,
            "SITE 2 (NotesView.swift create path): the pinned flag must be "
            "derived from the compose pin button's live state",
        )
        # Guard against the flag being sent on update too (update pins via
        # togglePin's own request); only the create branch adds it.
        self.assertIn(
            "if editingID == nil {",
            self.source,
            "SITE 2 (NotesView.swift create path): --pinned must be gated to "
            "the create branch (editingID == nil)",
        )

    def test_site3_togglePin_does_not_double_flip_state(self) -> None:
        # With .pushOnPushOff the type flips .state for us; the old manual
        # compose-branch flip must be gone or it double-toggles.
        self.assertNotIn(
            "pinButton.state = pinButton.state == .on ? .off : .on",
            self.source,
            "SITE 3 (NotesView.swift togglePin): must NOT manually flip .state "
            "on a .pushOnPushOff button — that double-toggles the pin",
        )


class NotesLiveOllamaTestCase(BaseDirTestCase):
    """Exercises the real ollama embedding path; skipped when unreachable."""

    def setUp(self) -> None:
        super().setUp()
        self.conn = ensure_db()
        notes.ensure_notes_schema(self.conn)

    def _reachable(self) -> bool:
        try:
            return notes.embed_text("connectivity probe") is not None
        except Exception:
            return False

    def test_real_embedding_ranks_forklift_note(self) -> None:
        if not self._reachable():
            self.skipTest("ollama nomic-embed-text not reachable")
        notes.create_note(self.conn, "Forklift repair",
                         "hydraulic fluid leak on the warehouse forklift")
        notes.create_note(self.conn, "Grocery run", "milk eggs bread spinach coffee")
        hits = notes.semantic_search(self.conn, "heavy machinery hydraulic fix", k=2)
        self.assertEqual(hits[0]["title"], "Forklift repair",
                        "real embeddings should rank the machinery note first")
        self.assertGreater(hits[0]["score"], hits[1]["score"])


if __name__ == "__main__":
    unittest.main()
