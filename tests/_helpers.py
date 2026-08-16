#!/usr/bin/env python3
"""Shared test scaffolding for the file_memory suite.

Every split test file imports :class:`BaseDirTestCase` (and, where needed,
:data:`_NO_PROVIDER_ENV`) from here. This module owns the sys.path bootstrap
that puts the project root on the import path, the throwaway-base-dir
isolation, the per-case provider-readiness cache reset, and the module-level
fixtures shared by more than one class.

`from _helpers import BaseDirTestCase` resolves because `unittest discover
-s tests` places the tests directory on sys.path.
"""

from __future__ import annotations

import shutil
import sys
import tempfile
import unittest
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_DIR))

from file_memory_config import set_base_dir  # noqa: E402


# Environment with every provider API key / custom URL blanked. Tests that
# must run with no reachable provider (local Ollama, dev-machine CLIs, or any
# hosted key) mock.patch.dict os.environ with this so the machine's real
# credentials never satisfy an assertion. Shared by several test files.
_NO_PROVIDER_ENV = {
    key: ""
    for key in [
        "OPENAI_API_KEY", "XAI_API_KEY", "DEEPSEEK_API_KEY", "DASHSCOPE_API_KEY",
        "MOONSHOT_API_KEY", "ZHIPUAI_API_KEY", "ANTHROPIC_API_KEY",
        "GEMINI_API_KEY", "GOOGLE_API_KEY", "FILE_MEMORY_CUSTOM_URL",
    ]
}


class BaseDirTestCase(unittest.TestCase):
    """Isolate every test in a throwaway metadata base dir."""

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="fm_test_"))
        set_base_dir(str(self.tmp / "base"))
        # Provider readiness is cached 60s in-process; tests mock env/CLIs
        # per-case, so every case starts with a cold cache.
        import file_memory_providers

        file_memory_providers._ready_cache = (0.0, set())

    def tearDown(self) -> None:
        set_base_dir(None)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def make_file(self, name: str = "sample.txt", content: str = "hello") -> Path:
        path = self.tmp / name
        path.write_text(content)
        return path
