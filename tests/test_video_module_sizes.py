#!/usr/bin/env python3
"""Pins for the file_memory_video monolith split (a no-behavior-change refactor).

One assertion per module and per re-exported name, so a regression names the
exact file or symbol instead of "the split broke".
"""

from __future__ import annotations

import importlib
import re
import sys
import unittest
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_DIR))

import file_memory_video  # noqa: E402

FACADE = "file_memory_video.py"
FACADE_MAX_LINES = 300
MODULE_MAX_LINES = 1200

# Every sibling module the split produced.  A new module must be added here
# (and to tests/test_library_invariants.py) or these pins fail.
SPLIT_MODULES = [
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
]

# Facade attribute -> the module that actually defines it.  This is every
# name tests or sibling modules reach through ``file_memory_video``; the
# facade must hand back the very same object its home module owns.
HOME_MODULES = {
    "file_memory_video_schema": [
        "VIDEO_SCHEMA_VERSION", "BEHAVIOR_PROFILE_SCHEMA_VERSION", "SERVICE_LABEL",
        "DEFAULT_ARCHIVE", "ARCHIVE_ENV", "VISION_MODEL_ENV", "DEFAULT_VISION_MODEL",
        "PYTHON_BIN", "PROJECT_DIR", "MINUTE_SAMPLE_SECONDS", "MINUTE_SAMPLE_COUNT",
        "MAX_MODEL_STRING", "CAPTURE_GAP_THRESHOLD_SECONDS", "LocalVisionUnavailable",
        "ensure_video_schema", "archive_root",
    ],
    "file_memory_video_redact": [
        "redact_secrets", "_neutralize_actor_claim", "_normalize_app_mentions",
        "_normalize_app_list", "_normalize_app_label",
    ],
    "file_memory_video_discovery": [
        "discover_archives", "list_archives", "show_archive", "_manifest_candidates",
    ],
    "file_memory_video_vision": [
        "analyze_minute", "_vision_model", "_extract_minute_sheet",
    ],
    "file_memory_video_synthesis": [
        "activity_evidence", "synthesize_analysis", "_fallback_analysis",
    ],
    "file_memory_video_sidecars": ["render_transcript"],
    "file_memory_video_processor": [
        "processor_lock", "process_archive", "repair_privacy_artifacts",
        "finalize_durable_synthesis_fallbacks", "run_processor",
    ],
    "file_memory_video_behavior": ["build_behavior_profile"],
    "file_memory_video_behavior_render": [
        "render_behavior_profile", "render_workflow_candidate",
        "behavior_context_for_chat", "refresh_behavior_profile",
    ],
    "file_memory_video_service": [
        "install_service", "uninstall_service", "service_status", "_service_plist",
    ],
    # Foreign helpers the old monolith exposed and tests still reach.
    "file_memory_activity": ["ingest_spool"],
    "file_memory_ai": ["_call_ollama_generate", "_ollama_list_models"],
}


def _line_count(name: str) -> int:
    return len((PROJECT_DIR / name).read_text(encoding="utf-8").splitlines())


class TestVideoModuleSizes(unittest.TestCase):
    def test_each_split_module_exists_and_is_within_budget(self) -> None:
        for name in SPLIT_MODULES:
            with self.subTest(file=name):
                self.assertTrue((PROJECT_DIR / name).is_file(), f"{name} is missing")
                self.assertLessEqual(
                    _line_count(name), MODULE_MAX_LINES,
                    f"{name} exceeds {MODULE_MAX_LINES} lines — split it, don't grow it",
                )

    def test_facade_stays_thin(self) -> None:
        self.assertLessEqual(
            _line_count(FACADE), FACADE_MAX_LINES,
            f"{FACADE} must stay a thin facade (<= {FACADE_MAX_LINES} lines)",
        )

    def test_facade_defines_only_the_cli_edge(self) -> None:
        source = (PROJECT_DIR / FACADE).read_text(encoding="utf-8")
        defined = re.findall(r"^(?:def|class) (\w+)", source, re.MULTILINE)
        self.assertEqual(
            defined, ["cmd_videos"],
            "library logic crept back into the facade; it belongs in a split module",
        )


class TestVideoFacadeReexports(unittest.TestCase):
    def test_every_reexported_name_is_the_home_module_object(self) -> None:
        for module_name, names in HOME_MODULES.items():
            home = importlib.import_module(module_name)
            for name in names:
                with self.subTest(module=module_name, name=name):
                    self.assertTrue(
                        hasattr(file_memory_video, name), f"facade no longer exports {name}"
                    )
                    self.assertTrue(
                        hasattr(home, name), f"{module_name} no longer defines {name}"
                    )
                    self.assertIs(
                        getattr(file_memory_video, name), getattr(home, name),
                        f"facade.{name} is not the object defined by {module_name}",
                    )

    def test_every_dunder_all_name_resolves(self) -> None:
        for name in file_memory_video.__all__:
            with self.subTest(name=name):
                self.assertTrue(hasattr(file_memory_video, name), f"__all__ lists missing {name}")

    def test_every_module_in_facade_import_list_exists(self) -> None:
        source = (PROJECT_DIR / FACADE).read_text(encoding="utf-8")
        imported = sorted(set(
            re.findall(r"^from (file_memory_video_\w+) import", source, re.MULTILINE)
        ))
        self.assertTrue(imported, "facade imports no split module")
        for module_name in imported:
            with self.subTest(module=module_name):
                self.assertTrue(
                    (PROJECT_DIR / f"{module_name}.py").is_file(),
                    f"facade imports {module_name} but {module_name}.py does not exist",
                )
                self.assertIn(
                    f"{module_name}.py", SPLIT_MODULES,
                    f"{module_name} is not registered in SPLIT_MODULES",
                )


if __name__ == "__main__":
    unittest.main()
