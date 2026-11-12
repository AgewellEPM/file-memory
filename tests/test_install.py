#!/usr/bin/env python3
"""install.sh provisions everything the app advertises — including the Notes
embedding model, without which semantic search silently degrades to keyword-only.

Source-assertion tests (like tests/test_chat.py's Swift guards): they pin the
installer contract so a future edit can't quietly drop the embedding-model pull.
"""

from __future__ import annotations

import re
import sys
import unittest
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_DIR))

import file_memory_notes  # noqa: E402


class TestInstallProvisioning(unittest.TestCase):
    def setUp(self) -> None:
        self.install = (PROJECT_DIR / "install.sh").read_text(encoding="utf-8")

    def test_install_pulls_notes_embedding_model(self) -> None:
        # The installer must pull the embedding model (Codex P2: it previously
        # pulled only the vision model, so every embed request 404'd).
        self.assertIn("ollama pull", self.install)
        self.assertIn("nomic-embed-text", self.install)

    def test_installer_embed_model_matches_source_constant(self) -> None:
        # The pulled model must be EXACTLY the one the code requests, or embeds
        # 404 despite a "successful" install.
        self.assertEqual(file_memory_notes.EMBED_MODEL, "nomic-embed-text")
        match = re.search(r'EMBED_MODEL="([^"]+)"', self.install)
        self.assertIsNotNone(match, "install.sh must define EMBED_MODEL")
        self.assertEqual(match.group(1), file_memory_notes.EMBED_MODEL)

    def test_embed_pull_is_guarded_like_the_vision_pull(self) -> None:
        # Same non-fatal guard as the vision model: missing ollama must warn,
        # never hard-fail the install.
        self.assertIn('ollama pull "$EMBED_MODEL"', self.install)
        self.assertRegex(self.install, r'ollama pull "\$EMBED_MODEL"\s*\|\|\s*warn')


if __name__ == "__main__":
    unittest.main()
