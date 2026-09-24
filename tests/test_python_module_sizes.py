#!/usr/bin/env python3
"""Pins for the five Python monolith splits (a no-behavior-change refactor).

``file_memory_storage``, ``file_memory_cli``, ``file_memory_journal``,
``file_memory_ai_history`` and ``file_memory_activity`` were each split into
leaf modules behind a facade of the original name.  One assertion per module
and per re-exported name, so a regression names the exact file or symbol
instead of "the split broke".

Modelled on tests/test_video_module_sizes.py, which pins the earlier
file_memory_video split.
"""

from __future__ import annotations

import importlib
import inspect
import re
import sys
import unittest
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_DIR))

import file_memory_storage  # noqa: E402

MODULE_MAX_LINES = 1000
CLI_FACADE = "file_memory_cli.py"
CLI_FACADE_MAX_LINES = 250

# facade module -> { home module : names the facade must hand back unchanged }.
# Every name a sibling module or a test reaches through the facade lives here;
# the facade must expose the very same object its home module defines.
HOME_MODULES = {
    "file_memory_storage": {
        "file_memory_storage_schema": [
            "ensure_entries_schema", "_ensure_node_columns",
            "_ensure_relation_columns", "_ensure_graph_indexes", "ensure_db",
            "open_readonly_db", "ensure_graph_schema",
        ],
        "file_memory_storage_graph": [
            "_ensure_file_node", "_ensure_claim_node", "_ensure_context_node",
            "ensure_typed_node", "link_entry_semantics", "_build_claim_detail",
            "_build_claim_context", "touch_node", "_row_to_node_lookup",
            "_claim_node_for_entry", "resolve_entry_reference", "add_relation",
            "_set_node_status", "add_entry_relation", "get_entry_relations",
        ],
    },
    "file_memory_cli": {
        "file_memory_cli_commands": [
            "cmd_organize", "cmd_search", "cmd_ask", "cmd_ui", "cmd_mcp",
            "cmd_autopilot", "cmd_terminal_observation",
            "_read_terminal_publication", "_active_base_dir",
        ],
        "file_memory_cli_parser": [
            "build_parser", "run_repl", "_print_repl_help",
        ],
    },
    "file_memory_journal": {
        "file_memory_journal_compose": [
            "IMAGE_EXTS", "_bar", "_capsule_ai", "_clean_fragment",
            "_collect_learned", "_group_label", "_human_join", "_journal_dir",
            "collect_day_entries", "collect_terminal_sessions",
            "compose_live_narrative", "compose_markdown", "journal_path_for",
        ],
        "file_memory_journal_summary": [
            "_ai_narrative_prompt", "_clean_ai_narrative", "_day_fingerprint",
            "ai_narrative_path", "build_day_summary", "load_ai_narrative",
            "write_ai_narrative",
        ],
    },
    "file_memory_ai_history": {
        "file_memory_ai_history_sources": [
            "COVERAGE", "SOURCE_CLAUDE", "SOURCE_KIST", "SOURCE_PERSLIS",
            "_EDIT_TOOLS", "_TRUNCATION_MARKERS", "_claude_edits_from_toolcall",
            "_claude_projects_dir", "_decode_claude_project_dir", "_edit_row",
            "_git_project_for_file", "_iso_to_local_naive", "_kist_project_of",
            "_kist_undo_path", "_norm_ts", "_normalized_edit_project",
            "_perslis_receipts_index", "_project_name", "_result_is_truncated",
            "_result_text", "_tool_result_failed", "_uid", "_unified",
            "iter_claude_edits", "iter_kist_edits", "iter_perslis_edits",
        ],
        "file_memory_ai_history_reconstruct": [
            "_READ_LINE_PREFIX", "_collect_file_events", "_stage_edit",
            "_strip_read_numbering", "reconstruct_file",
        ],
    },
    "file_memory_activity": {
        "file_memory_activity_events": [
            "ACTIVITY_VERSION", "DEFAULT_ACTIVITY_EXCLUDES", "DEV_AGENT_LABEL",
            "ENGAGED_IDLE_SECONDS", "HEALTHY_AFTER_SECONDS",
            "HEARTBEAT_RELATIVE_PATH", "MAX_OBSERVED_GAP_SECONDS",
            "NATIVE_SOURCE", "PRODUCTION_AGENT_LABEL", "PYTHON_SOURCE",
            "SPOOL_RELATIVE_PATH", "WORK_SESSION_BREAK_SECONDS", "_clean",
            "_event_from_json", "_index_observed_path", "_iso", "_local_naive",
            "_project_for_path", "_resolve_document_and_project",
            "activity_settings", "command_event", "ingest_spool",
            "prune_activity", "record_event", "record_heartbeat",
            "record_inferred_markers", "record_session_boundary",
            "save_activity_settings", "sync_project_watch_roots",
        ],
        "file_memory_activity_rollup": [
            "_legacy_rollup", "_overlap_seconds", "activity_rollup",
            "current_work_session",
        ],
    },
}

FACADES = sorted(HOME_MODULES)
LEAVES = sorted(leaf for homes in HOME_MODULES.values() for leaf in homes)

# Which facade each leaf belongs to.  A leaf importing its own facade would be
# an import cycle and would defeat the split.
LEAF_FACADE = {
    leaf: facade
    for facade, homes in HOME_MODULES.items()
    for leaf in homes
}


def _source(name: str) -> str:
    return (PROJECT_DIR / f"{name}.py").read_text(encoding="utf-8")


def _line_count(name: str) -> int:
    return len(_source(name).splitlines())


class TestSplitModuleSizes(unittest.TestCase):
    def test_every_leaf_exists_and_is_within_budget(self) -> None:
        for name in LEAVES:
            with self.subTest(file=f"{name}.py"):
                self.assertTrue(
                    (PROJECT_DIR / f"{name}.py").is_file(), f"{name}.py is missing"
                )
                self.assertLessEqual(
                    _line_count(name), MODULE_MAX_LINES,
                    f"{name}.py exceeds {MODULE_MAX_LINES} lines — split it, don't grow it",
                )

    def test_every_facade_is_within_budget(self) -> None:
        for name in FACADES:
            with self.subTest(file=f"{name}.py"):
                self.assertLessEqual(
                    _line_count(name), MODULE_MAX_LINES,
                    f"{name}.py exceeds {MODULE_MAX_LINES} lines — split it, don't grow it",
                )

    def test_cli_facade_defines_only_main_and_stays_thin(self) -> None:
        source = (PROJECT_DIR / CLI_FACADE).read_text(encoding="utf-8")
        defined = re.findall(r"^(?:def|class) (\w+)", source, re.MULTILINE)
        self.assertEqual(
            defined, ["main"],
            f"library logic crept back into {CLI_FACADE}; it belongs in "
            "file_memory_cli_commands or file_memory_cli_parser",
        )
        self.assertLessEqual(
            len(source.splitlines()), CLI_FACADE_MAX_LINES,
            f"{CLI_FACADE} must stay a thin facade (<= {CLI_FACADE_MAX_LINES} lines)",
        )

    def test_no_leaf_imports_its_own_facade(self) -> None:
        for leaf, facade in sorted(LEAF_FACADE.items()):
            with self.subTest(leaf=f"{leaf}.py", facade=f"{facade}.py"):
                pattern = re.compile(
                    r"^\s*(?:from {0} import|import {0})\b".format(re.escape(facade)),
                    re.MULTILINE,
                )
                self.assertIsNone(
                    pattern.search(_source(leaf)),
                    f"{leaf}.py imports its own facade {facade} — that is an "
                    "import cycle; leaves must never import back",
                )


class TestSplitFacadeReexports(unittest.TestCase):
    def test_every_reexported_name_is_the_home_module_object(self) -> None:
        for facade_name, homes in HOME_MODULES.items():
            facade = importlib.import_module(facade_name)
            for module_name, names in homes.items():
                home = importlib.import_module(module_name)
                for name in names:
                    with self.subTest(facade=facade_name, module=module_name, name=name):
                        self.assertTrue(
                            hasattr(facade, name),
                            f"{facade_name} no longer exports {name}",
                        )
                        self.assertTrue(
                            hasattr(home, name),
                            f"{module_name} no longer defines {name}",
                        )
                        self.assertIs(
                            getattr(facade, name), getattr(home, name),
                            f"{facade_name}.{name} is not the object defined by {module_name}",
                        )


class TestStorageTransactionBoundary(unittest.TestCase):
    """remember_file / migrate_file_path stay atomic across the split.

    The graph module must never commit or roll back: the caller owns the
    transaction so the entry write and its graph writes land together.
    """

    def test_graph_module_never_commits_or_rolls_back(self) -> None:
        source = _source("file_memory_storage_graph")
        for call in ("conn.commit()", "conn.rollback()"):
            with self.subTest(call=call):
                self.assertNotIn(
                    call, source,
                    "file_memory_storage_graph.py must not own the transaction — "
                    f"{call} belongs in the caller (remember_file / migrate_file_path)",
                )

    def test_atomic_writers_keep_commit_and_rollback(self) -> None:
        # Per-site pin: every writer that mixes an entry write with graph
        # writes must carry both halves of the transaction itself.
        for writer in ("remember_file", "migrate_file_path"):
            body = inspect.getsource(getattr(file_memory_storage, writer))
            for call in ("conn.commit()", "conn.rollback()"):
                with self.subTest(writer=writer, call=call):
                    self.assertIn(
                        call, body,
                        f"{writer} lost {call} — entry + graph writes must "
                        "commit together or roll back together",
                    )

    def test_atomic_writers_are_defined_in_the_storage_facade(self) -> None:
        source = _source("file_memory_storage")
        for writer in ("remember_file", "migrate_file_path"):
            with self.subTest(writer=writer):
                self.assertIsNotNone(
                    re.search(rf"^def {writer}\(", source, re.MULTILINE),
                    f"{writer} must stay defined in file_memory_storage.py, "
                    "where it owns the transaction around the graph writes",
                )


if __name__ == "__main__":
    unittest.main()
