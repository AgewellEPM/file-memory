#!/usr/bin/env python3
"""Ask query semantics — the flagship recall flow."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_DIR))

from _helpers import BaseDirTestCase  # noqa: E402
from file_memory_storage import ensure_db, remember_file  # noqa: E402
from file_memory_search import (  # noqa: E402
    ask_entries,
    parse_importance_from_query,
    parse_time_window,
    strip_ask_filler,
    tokenize,
)


class TestAskQuerySemantics(BaseDirTestCase):
    def seed_entry(self) -> Path:
        path = self.make_file("IMG_4649.png")
        conn = ensure_db()
        remember_file(
            conn,
            path,
            "Screenshot of Citizens One Deposit Savings balance and transfers",
            "Tracking account transfers for budget reconciliation",
            "",
            "",
            4,
            "banking,screenshot,finance",
            "",
        )
        return path

    def test_tokenize_exact_by_default_stems_only_on_request(self) -> None:
        # Codex P3: naive s-stripping over-expands ('lens'->'len' substring-
        # matches 'lent'); stemming must be opt-in for relaxation stages only.
        self.assertEqual(tokenize("banking screenshots"), ["banking", "screenshots"])
        self.assertEqual(tokenize("banking screenshots", stem=True), ["banking", "screenshot"])

    def test_tokenize_keeps_short_and_ss_words(self) -> None:
        self.assertEqual(tokenize("less", stem=True), ["less"])  # 'ss' never stripped
        self.assertEqual(tokenize("boss", stem=True), ["boss"])

    def test_exact_match_wins_before_stemming_widens(self) -> None:
        conn = ensure_db()
        lens_file = self.make_file("lens.txt")
        lent_file = self.make_file("note.txt")
        remember_file(conn, lens_file, "camera lens attachment", "gear", "", "", 3, "", "")
        remember_file(conn, lent_file, "money lent to a friend", "finance", "", "", 3, "", "")
        rows, _filters, mode = ask_entries(conn, "lens")
        self.assertEqual(mode, "all-terms")
        self.assertEqual(len(rows), 1, "exact 'lens' hit must not widen to 'lent'")
        self.assertIn("lens", rows[0]["summary"])

    def test_time_window_phrase_removed_from_content(self) -> None:
        _, _, cleaned = parse_time_window("what did i do last week")
        self.assertNotIn("week", cleaned)
        _, _, cleaned = parse_time_window("banking today")
        self.assertNotIn("today", cleaned)
        self.assertIn("banking", cleaned)

    def test_importance_phrase_removed_and_negation_wins(self) -> None:
        min_imp, max_imp, cleaned = parse_importance_from_query("important files")
        self.assertEqual((min_imp, max_imp), (4, None))
        self.assertNotIn("important", cleaned)
        # "not important" must hit the LOW branch, not substring-match "important".
        min_imp, max_imp, _ = parse_importance_from_query("not important stuff")
        self.assertEqual((min_imp, max_imp), (None, 2))

    def test_strip_ask_filler(self) -> None:
        self.assertEqual(strip_ask_filler("what did i do"), "what i")

    def test_flagship_queries_return_seeded_entry(self) -> None:
        self.seed_entry()
        conn = ensure_db()
        for query in [
            "what did i do today",
            "important files today",
            "banking screenshots",
            "what was i working on this week",
        ]:
            with self.subTest(query=query):
                rows, _filters, _mode = ask_entries(conn, query)
                self.assertEqual(len(rows), 1, f"ask '{query}' found nothing")
                self.assertIn("Citizens", rows[0]["summary"])

    def test_any_term_fallback_recalls_partial_match(self) -> None:
        self.seed_entry()
        conn = ensure_db()
        rows, _filters, mode = ask_entries(conn, "banking zebra")
        self.assertEqual(len(rows), 1)
        self.assertEqual(mode, "any-term")

    def test_unrelated_query_still_returns_nothing(self) -> None:
        self.seed_entry()
        conn = ensure_db()
        rows, _filters, _mode = ask_entries(conn, "kubernetes deployment")
        self.assertEqual(rows, [])

if __name__ == "__main__":
    unittest.main()
