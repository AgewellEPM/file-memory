#!/usr/bin/env python3
"""AI metadata: non-string JSON must not crash; loud fallback marker."""

from __future__ import annotations

import io
import json
import os
import sys
import unittest
from unittest import mock
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_DIR))

from _helpers import BaseDirTestCase, _NO_PROVIDER_ENV  # noqa: E402
import file_memory_ai  # noqa: E402
from file_memory_ai import infer_file_metadata  # noqa: E402
from file_memory_config import DEFAULT_ORGANIZE_CATEGORY  # noqa: E402


class TestAiMetadataRobustness(BaseDirTestCase):
    # One assertion per field site (summary/why/linked_to/origin/category):
    # the same .strip()-before-str bug lived at each, so each is pinned.
    FIELD_SITES = ["summary", "why", "linked_to", "origin", "category"]

    def _infer_with_response(self, payload: dict):
        path = self.make_file("doc.txt")
        with mock.patch.object(
            file_memory_ai, "_call_gemini", return_value=json.dumps(payload)
        ):
            return infer_file_metadata(path, origin_hint="test", provider="gemini")

    def test_non_string_json_values_do_not_crash_any_field(self) -> None:
        for field in self.FIELD_SITES:
            for bad_value in (42, ["a", "b"], None):
                with self.subTest(field=field, value=bad_value):
                    meta = self._infer_with_response({field: bad_value, "importance": 3})
                    self.assertIsNotNone(meta)

    def test_none_category_does_not_create_none_folder(self) -> None:
        meta = self._infer_with_response({"summary": "x", "category": None})
        self.assertEqual(meta.category, DEFAULT_ORGANIZE_CATEGORY)
        meta = self._infer_with_response({"summary": "x"})
        self.assertEqual(meta.category, DEFAULT_ORGANIZE_CATEGORY)

    def test_none_summary_uses_fallback_not_the_string_none(self) -> None:
        meta = self._infer_with_response({"summary": None})
        self.assertNotIn("None", meta.summary)
        self.assertIn("doc.txt", meta.summary)

    def test_ai_failure_marks_fallback_and_warns(self) -> None:
        import file_memory_providers

        path = self.make_file("doc.txt")
        stderr = io.StringIO()
        # Isolate from the environment: no providers at all (live Ollama or
        # the dev machine's claude/codex CLIs must not satisfy this test).
        with mock.patch.object(file_memory_ai, "_ollama_list_models", return_value=[]), \
                mock.patch.object(file_memory_providers, "_has_cli", return_value=False), \
                mock.patch.dict(os.environ, _NO_PROVIDER_ENV), \
                mock.patch("sys.stderr", stderr):
            meta = infer_file_metadata(path, origin_hint="test", use_gemini=True)
        self.assertIn("ai-fallback", meta.tags)
        self.assertIn("AI metadata unavailable", stderr.getvalue())

    def test_deliberate_no_ai_is_not_marked_as_fallback(self) -> None:
        path = self.make_file("doc.txt")
        meta = infer_file_metadata(path, origin_hint="test", use_gemini=False)
        self.assertNotIn("ai-fallback", meta.tags)

class TestFallbackCategories(BaseDirTestCase):
    """Secretary-grade Clean Up: one assertion per (filename, category)
    site so a regressed extension names itself."""

    CASES = [
        ("Screenshot 2026-09-02 at 3.05.07 AM.png", "Screenshots"),
        ("Screen Recording 2026-09-02.mov", "Screen Recordings"),
        ("photo.heic", "Images"),
        ("clip.mp4", "Videos"),
        ("song.mp3", "Audio"),
        ("bundle.zip", "Archives"),
        ("installer.dmg", "Installers"),
        ("setup.pkg", "Installers"),
        ("report.pdf", "PDFs"),
        ("numbers.xlsx", "Spreadsheets"),
        ("data.csv", "Spreadsheets"),
        ("deck.key", "Presentations"),
        ("slides.pptx", "Presentations"),
        ("logo.svg", "Design"),
        ("mock.sketch", "Design"),
        ("novel.epub", "Books"),
        ("face.ttf", "Fonts"),
        ("letter.docx", "Documents"),
        ("notes.md", "Documents"),
        ("config.yml", "Data"),
        ("payload.json", "Data"),
        ("site.webloc", "Links"),
        ("script.sh", "Code"),
        ("query.sql", "Code"),
        ("page.html", "Code"),
        ("mystery.xyz", DEFAULT_ORGANIZE_CATEGORY),
    ]

    def test_every_category_site(self) -> None:
        from file_memory_ai import _fallback_category

        for name, expected in self.CASES:
            with self.subTest(file=name):
                self.assertEqual(
                    _fallback_category(Path(name)), expected,
                    f"{name} must categorize as {expected}",
                )

    def test_screenshot_name_beats_image_extension(self) -> None:
        # The name check must run before the suffix check.
        from file_memory_ai import _fallback_category

        self.assertEqual(
            _fallback_category(Path("Screenshot anything.png")), "Screenshots"
        )
        self.assertEqual(_fallback_category(Path("holiday.png")), "Images")


if __name__ == "__main__":
    unittest.main()
