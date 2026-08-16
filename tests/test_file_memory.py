#!/usr/bin/env python3
"""Regression tests for file_memory.

Run:  python3 -m unittest discover -s tests -v
Each multi-site fix pins the invariant on EVERY site it touched, with the
file/site named in the test, so a regressed sibling is identifiable without
re-running the original bug.
"""

from __future__ import annotations

import argparse
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_DIR))

from file_memory_config import parse_datetime, set_base_dir  # noqa: E402
from file_memory_ops import _resolve_organize_roots, _resolve_watch_roots  # noqa: E402
from file_memory_storage import (  # noqa: E402
    ensure_db,
    preview_cache_path,
    remember_file,
)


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


# ---------------------------------------------------------------------------
# Task 2 — no SystemExit from library code (kills MCP server / watch loop)
# ---------------------------------------------------------------------------

class TestNoLibrarySystemExit(BaseDirTestCase):
    def test_parse_datetime_bad_input_raises_valueerror(self) -> None:
        with self.assertRaises(ValueError):
            parse_datetime("notadate")

    def test_remember_file_missing_path_raises_filenotfound(self) -> None:
        conn = ensure_db()
        with self.assertRaises(FileNotFoundError):
            remember_file(conn, Path("/nonexistent/x.txt"), "s", "w", "", "", 3, "", "")

    def test_preview_cache_identity_changes_with_source_revision(self) -> None:
        path = self.make_file("capture.png", "first")
        first = preview_cache_path(path)
        path.write_text("a different image revision")
        second = preview_cache_path(path)
        self.assertNotEqual(first, second)
        self.assertEqual(first.parent, self.tmp / "base" / "previews")

    def test_resolve_watch_roots_invalid_raises_valueerror(self) -> None:
        args = argparse.Namespace(path=["/nonexistent-root-xyz"], all=False)
        with self.assertRaises(ValueError):
            _resolve_watch_roots(args)

    def test_resolve_organize_roots_invalid_raises_valueerror(self) -> None:
        args = argparse.Namespace(path=["/nonexistent-root-xyz"], all=False)
        with self.assertRaises(ValueError):
            _resolve_organize_roots(args)

    def test_no_raise_systemexit_in_any_library_module(self) -> None:
        # Invariant pinned per file: library modules must never SystemExit.
        library_files = [
            "file_memory_config.py",
            "file_memory_storage.py",
            "file_memory_search.py",
            "file_memory_ai.py",
            "file_memory_ops.py",
        ]
        import re

        for name in library_files:
            with self.subTest(file=name):
                source = (PROJECT_DIR / name).read_text()
                self.assertIsNone(
                    re.search(r"^\s*raise SystemExit", source, re.MULTILINE),
                    f"{name} raises SystemExit — library code must raise "
                    "ValueError/FileNotFoundError and let the CLI edge convert",
                )


# ---------------------------------------------------------------------------
# Task 3 — ask query semantics (the flagship "what did i do last week" flow)
# ---------------------------------------------------------------------------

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


# ---------------------------------------------------------------------------
# Task 4 — watcher hardening: None importance, atomicity, per-file isolation
# ---------------------------------------------------------------------------

from unittest import mock  # noqa: E402

from file_memory_ops import collect_capture_input  # noqa: E402


class TestWatcherHardening(BaseDirTestCase):
    def test_remember_file_importance_none_defaults_to_3(self) -> None:
        path = self.make_file()
        conn = ensure_db()
        entry_id = remember_file(conn, path, "s", "w", None, None, None, "", None)
        row = conn.execute("SELECT importance FROM entries WHERE id=?", (entry_id,)).fetchone()
        self.assertEqual(row["importance"], 3)

    def test_remember_file_is_atomic_on_bad_supersedes(self) -> None:
        path = self.make_file()
        conn = ensure_db()
        with self.assertRaises(ValueError):
            remember_file(conn, path, "s", "w", "", "", 3, "", "", supersedes="99999")
        count = conn.execute(
            "SELECT COUNT(*) AS c FROM entries WHERE file_path=?", (str(path),)
        ).fetchone()["c"]
        self.assertEqual(count, 0, "failed remember must not leave an orphaned entry row")

    def test_interactive_capture_enter_on_importance_yields_3(self) -> None:
        path = self.make_file()
        args = argparse.Namespace(
            summary="", why="", linked_to="", origin="", importance=None, tags="", notes=""
        )
        with mock.patch("builtins.input", return_value=""):
            _s, _w, _l, _o, importance, _t, _n = collect_capture_input(
                path, args, interactive=True
            )
        self.assertEqual(importance, 3)

    def test_watch_capture_survives_vanished_file(self) -> None:
        from file_memory_cli import _watch_capture_one

        conn = ensure_db()
        args = argparse.Namespace(
            auto_capture=True, ai=False, summary="", why="", linked_to="",
            origin="", importance=None, tags="", notes="", ai_model=None,
        )
        # Must not raise even though the file no longer exists.
        import io as _io

        with mock.patch("sys.stdout", _io.StringIO()), mock.patch("sys.stderr", _io.StringIO()):
            _watch_capture_one(conn, Path(self.tmp / "vanished.txt"), args, [str(self.tmp)])


# ---------------------------------------------------------------------------
# Task 5 — AI metadata: non-string JSON must not crash; loud fallback marker
# ---------------------------------------------------------------------------

import io  # noqa: E402
import json  # noqa: E402

import file_memory_ai  # noqa: E402
from file_memory_config import DEFAULT_ORGANIZE_CATEGORY  # noqa: E402
from file_memory_ai import infer_file_metadata  # noqa: E402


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


# ---------------------------------------------------------------------------
# Task 6 — storage correctness: until end-of-day, WAL, loud sidecar failure
# ---------------------------------------------------------------------------

import os  # noqa: E402
from datetime import date, datetime, timedelta  # noqa: E402

from file_memory_config import parse_datetime_end  # noqa: E402
from file_memory_config import SearchFilters, _metadata_sidecar_dir  # noqa: E402
from file_memory_storage import search_entries  # noqa: E402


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
            "file_memory_cli.py": 1,   # cmd_search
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


# ---------------------------------------------------------------------------
# Task 7 — memories follow moved files
# ---------------------------------------------------------------------------

from file_memory_config import _metadata_sidecar_path  # noqa: E402
from file_memory_storage import migrate_file_path  # noqa: E402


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
        source = (PROJECT_DIR / "file_memory_cli.py").read_text()
        move_idx = source.find("shutil.move(str(source_path), str(target_path))")
        migrate_idx = source.find("migrate_file_path(conn, source_path, target_path)")
        self.assertGreater(move_idx, 0)
        self.assertGreater(migrate_idx, move_idx, "migrate_file_path must follow the move")


# ---------------------------------------------------------------------------
# Task 8 — MCP server speaks real MCP: newline framing, contained errors,
# protocol-pure stdout
# ---------------------------------------------------------------------------

import subprocess  # noqa: E402


class TestMcpProtocol(BaseDirTestCase):
    def _run_server(self, requests: list[dict]) -> list[dict]:
        env = dict(os.environ, FILE_MEMORY_BASE_DIR=str(self.tmp / "base"))
        payload = "".join(json.dumps(r) + "\n" for r in requests)
        proc = subprocess.run(
            [sys.executable, "file_memory_mcp.py"],
            input=payload.encode(),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env,
            cwd=str(PROJECT_DIR),
            timeout=30,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr.decode()[:500])
        responses = []
        for line in proc.stdout.decode().splitlines():
            if not line.strip():
                continue
            # Protocol purity: EVERY stdout line must be valid JSON.
            responses.append(json.loads(line))
        return responses

    def test_full_client_session_newline_framed(self) -> None:
        responses = self._run_server(
            [
                {"jsonrpc": "2.0", "id": 0, "method": "initialize",
                 "params": {"protocolVersion": "2025-03-26", "capabilities": {},
                            "clientInfo": {"name": "t", "version": "1"}}},
                {"jsonrpc": "2.0", "method": "notifications/initialized"},
                {"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
                # Poison argument: previously killed the whole server.
                {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                 "params": {"name": "search", "arguments": {"query": "x", "since": "notadate"}}},
                # Bogus index root: previously corrupted stdout with a bare print.
                {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                 "params": {"name": "index",
                            "arguments": {"paths": ["/tmp/does-not-exist-xyz"], "dry_run": True}}},
                # Proves the server is still alive and serving after the error.
                {"jsonrpc": "2.0", "id": 4, "method": "tools/call",
                 "params": {"name": "status", "arguments": {}}},
            ]
        )

        by_id = {r.get("id"): r for r in responses}
        # Notification got no response: exactly the 5 request ids answered.
        self.assertEqual(sorted(by_id), [0, 1, 2, 3, 4])
        self.assertEqual(by_id[0]["result"]["protocolVersion"], "2025-03-26")
        self.assertTrue(by_id[1]["result"]["tools"])
        self.assertIn("error", by_id[2], "bad 'since' must be an error response")
        self.assertIn("Invalid datetime", by_id[2]["error"]["message"])
        self.assertIn("result", by_id[3])
        self.assertIn("result", by_id[4], "server must survive a tool error")

    def test_base_dir_accepted_both_before_and_after_mcp_subcommand(self) -> None:
        # README documents both positions; both must parse.
        from file_memory_cli import build_parser

        parser = build_parser()
        self.assertEqual(
            parser.parse_args(["mcp", "--base-dir", "/tmp/x"]).base_dir, "/tmp/x"
        )
        self.assertEqual(
            parser.parse_args(["--base-dir", "/tmp/y", "mcp"]).base_dir, "/tmp/y"
        )

    def test_repo_launchers_are_portable_no_user_paths(self) -> None:
        # Codex P2 (both rounds): repo launchers self-locate and carry NO
        # user-specific paths; Desktop copies are GENERATED with the path
        # baked in by `launcher` instead of being cp'd.
        for name in [
            "launch_file_memory_mcp.command",
            "launch_file_memory_repl.command",
            "launch_file_memory_ui.command",
        ]:
            with self.subTest(launcher=name):
                source = (PROJECT_DIR / name).read_text()
                self.assertIn('dirname "$0"', source, "must run in place from any checkout")
                self.assertNotIn("/Users/", source, "repo launchers must be user-agnostic")

    def test_generated_launcher_bakes_project_dir(self) -> None:
        from file_memory_agent import LAUNCHER_SPECS, generate_launcher

        for kind in LAUNCHER_SPECS:
            with self.subTest(kind=kind):
                text = generate_launcher(kind)
                self.assertIn(f"cd {PROJECT_DIR}", text)
                self.assertNotIn('dirname "$0"', text)

    def test_cmd_launcher_writes_executable_files(self) -> None:
        from file_memory_agent import cmd_launcher

        dest = self.tmp / "launchers"
        dest.mkdir()
        with mock.patch("sys.stdout", io.StringIO()):
            cmd_launcher(argparse.Namespace(kind=[], dest=str(dest)))
        written = sorted(p.name for p in dest.iterdir())
        self.assertEqual(
            written,
            ["FileMemory-MCP.command", "FileMemory-REPL.command", "FileMemory-Search.command"],
        )
        for p in dest.iterdir():
            self.assertTrue(os.access(p, os.X_OK), f"{p.name} must be executable")

    def test_cmd_launcher_rejects_unknown_kind(self) -> None:
        from file_memory_agent import cmd_launcher

        with self.assertRaises(ValueError):
            cmd_launcher(argparse.Namespace(kind=["bogus"], dest=str(self.tmp)))

    def test_ask_tool_schema_exposes_supported_filters(self) -> None:
        # Codex P3: the server parses these; the schema must advertise them.
        from file_memory_mcp import _list_tools

        ask = next(t for t in _list_tools() if t["name"] == "ask")
        for field in ("since", "until", "min_importance", "max_importance"):
            self.assertIn(field, ask["inputSchema"]["properties"], field)

    def test_mcp_module_never_prints_to_stdout(self) -> None:
        source = (PROJECT_DIR / "file_memory_mcp.py").read_text()
        self.assertNotIn(
            "print(",
            source,
            "file_memory_mcp.py stdout is a protocol stream; use _send_response/stderr",
        )


# ---------------------------------------------------------------------------
# Task 10 — LaunchAgent installer (plist generation; no live launchd calls)
# ---------------------------------------------------------------------------

import plistlib  # noqa: E402

from file_memory_agent import AGENT_LABEL, build_agent_plist  # noqa: E402


class TestAgentPlist(BaseDirTestCase):
    def test_plist_shape_and_privacy_default(self) -> None:
        plist = build_agent_plist(
            ["/Users/x/Desktop"], ai=False, interval=15.0, min_age=10.0, base_dir=None
        )
        # Round-trips as a real plist.
        parsed = plistlib.loads(plistlib.dumps(plist))
        self.assertEqual(parsed["Label"], AGENT_LABEL)
        self.assertTrue(parsed["RunAtLoad"])
        self.assertTrue(parsed["KeepAlive"])
        argv = parsed["ProgramArguments"]
        self.assertIn("watch", argv)
        self.assertIn("--auto-capture", argv)
        self.assertIn("/Users/x/Desktop", argv)
        # Privacy default: no Gemini unless explicitly requested.
        self.assertNotIn("--ai", argv)
        # launchd logs are pipes: unbuffered output is mandatory for a daemon.
        self.assertEqual(parsed["EnvironmentVariables"]["PYTHONUNBUFFERED"], "1")
        self.assertNotIn("FILE_MEMORY_BASE_DIR", parsed["EnvironmentVariables"])

    def test_plist_ai_and_base_dir_opt_ins(self) -> None:
        plist = build_agent_plist(
            ["/tmp/watchme"], ai=True, interval=8.0, min_age=5.0, base_dir="/tmp/meta"
        )
        argv = plist["ProgramArguments"]
        self.assertIn("--ai", argv)
        # Agent AI defaults to the local provider — content stays on-machine.
        self.assertIn("--ai-provider", argv)
        self.assertEqual(argv[argv.index("--ai-provider") + 1], "local")
        self.assertEqual(
            plist["EnvironmentVariables"]["FILE_MEMORY_BASE_DIR"], "/tmp/meta"
        )

    def test_agent_subcommand_wired(self) -> None:
        from file_memory_cli import build_parser

        args = build_parser().parse_args(["agent", "status"])
        self.assertEqual(args.action, "status")
        self.assertFalse(args.ai)

    def test_agent_install_rejects_bad_path_before_touching_launchd(self) -> None:
        import file_memory_agent

        args = argparse.Namespace(
            path=["/nonexistent-dir-xyz"], ai=False, interval=15.0,
            min_age=10.0, base_dir=None, action="install",
        )
        with mock.patch.object(file_memory_agent, "_launchctl") as launchctl:
            with self.assertRaises(ValueError):
                file_memory_agent._agent_install(args)
            launchctl.assert_not_called()


# ---------------------------------------------------------------------------
# Task 11 — local (Ollama) metadata provider; privacy routing
# ---------------------------------------------------------------------------

_NO_PROVIDER_ENV = {
    key: ""
    for key in [
        "OPENAI_API_KEY", "XAI_API_KEY", "DEEPSEEK_API_KEY", "DASHSCOPE_API_KEY",
        "MOONSHOT_API_KEY", "ZHIPUAI_API_KEY", "ANTHROPIC_API_KEY",
        "GEMINI_API_KEY", "GOOGLE_API_KEY", "FILE_MEMORY_CUSTOM_URL",
    ]
}


class TestLocalAiProvider(BaseDirTestCase):
    GOOD_JSON = json.dumps(
        {"summary": "test doc", "why": "testing", "category": "Documents",
         "tags": ["test"], "importance": 2}
    )

    def test_provider_local_never_calls_gemini(self) -> None:
        path = self.make_file("doc.txt")
        with mock.patch.object(
            file_memory_ai, "_call_ollama_generate", return_value=self.GOOD_JSON
        ), mock.patch.object(
            file_memory_ai, "_ollama_list_models",
            return_value=[{"name": "qwen3-vl:4b-instruct", "details": {"families": ["qwen3vl"]}}],
        ), mock.patch.object(file_memory_ai, "_call_gemini") as gemini:
            meta = infer_file_metadata(path, origin_hint="t", provider="local")
        self.assertEqual(meta.summary, "test doc")
        gemini.assert_not_called()

    def test_auto_without_model_prefers_local(self) -> None:
        import file_memory_providers

        path = self.make_file("doc.txt")
        with mock.patch.object(
            file_memory_ai, "_call_ollama_generate", return_value=self.GOOD_JSON
        ), mock.patch.object(
            file_memory_ai, "_ollama_list_models",
            return_value=[{"name": "qwen3-vl:4b-instruct", "details": {"families": ["qwen3vl"]}}],
        ), mock.patch.object(
            file_memory_providers, "_has_cli", return_value=False
        ), mock.patch.dict(os.environ, _NO_PROVIDER_ENV), \
                mock.patch.object(file_memory_ai, "_call_gemini") as gemini:
            meta = infer_file_metadata(path, origin_hint="t", provider="auto")
        self.assertEqual(meta.summary, "test doc")
        gemini.assert_not_called()

    def test_explicit_gemini_provider_uses_gemini(self) -> None:
        path = self.make_file("doc.txt")
        with mock.patch.object(
            file_memory_ai, "_call_gemini", return_value=self.GOOD_JSON
        ) as gemini:
            meta = infer_file_metadata(path, origin_hint="t", provider="gemini")
        self.assertEqual(meta.summary, "test doc")
        gemini.assert_called()

    def test_vision_model_selection(self) -> None:
        models = [
            {"name": "qwen2.5-coder:7b", "details": {"families": ["qwen2"]}},
            {"name": "qwen3-vl:4b-instruct", "details": {"families": ["qwen3vl"]}},
        ]
        picked = file_memory_ai._pick_local_metadata_model(models, needs_vision=True)
        self.assertEqual(picked, "qwen3-vl:4b-instruct")
        self.assertIsNone(
            file_memory_ai._pick_local_metadata_model(models[:1], needs_vision=True)
        )

    def test_ai_provider_flags_wired(self) -> None:
        from file_memory_cli import build_parser

        parser = build_parser()
        self.assertEqual(
            parser.parse_args(["watch", "--ai-provider", "local"]).ai_provider, "local"
        )
        self.assertEqual(parser.parse_args(["organize"]).ai_provider, "auto")
        self.assertEqual(parser.parse_args(["agent", "install"]).ai_provider, "local")


# ---------------------------------------------------------------------------
# Task 13 — AI tags published as native Finder/Spotlight tags
# ---------------------------------------------------------------------------

from file_memory_storage import (  # noqa: E402
    _read_finder_tags,
    publish_finder_tags,
)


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


# ---------------------------------------------------------------------------
# JSON CLI output — the contract native UIs (menu bar app) consume
# ---------------------------------------------------------------------------

class TestJsonCliOutput(BaseDirTestCase):
    def _seed(self) -> None:
        path = self.make_file("report.pdf")
        conn = ensure_db()
        remember_file(conn, path, "quarterly report", "board prep", "", "", 4, "work", "")

    def _run_cli(self, argv: list) -> dict:
        from file_memory_cli import build_parser

        stdout = io.StringIO()
        with mock.patch("sys.stdout", stdout):
            args = build_parser().parse_args(argv)
            args.func(args)
        return json.loads(stdout.getvalue())

    def test_ask_json_shape(self) -> None:
        self._seed()
        data = self._run_cli(["ask", "quarterly report today", "--json"])
        self.assertEqual(data["query"], "quarterly report today")
        self.assertIn(data["mode"], {"all-terms", "all-terms-stemmed", "any-term", "filter-only"})
        self.assertEqual(len(data["entries"]), 1)
        entry = data["entries"][0]
        for key in ("id", "file_path", "summary", "why", "importance", "tags", "saved_at"):
            self.assertIn(key, entry)
        self.assertTrue(data["window"][0])  # 'today' produced a window

    def test_search_json_shape(self) -> None:
        self._seed()
        data = self._run_cli(["search", "quarterly", "--json"])
        self.assertEqual(len(data["entries"]), 1)
        self.assertIn("files", data)

    def test_view_json_drilldown_shape(self) -> None:
        # The bar's detail pane contract: timeline + graph mapping per file.
        # (Resolved path: every production capture flow normalizes first.)
        path = self.make_file("report.pdf").resolve()
        conn = ensure_db()
        remember_file(conn, path, "quarterly report", "board prep", "acme", "", 4, "work", "")
        with mock.patch("file_memory_providers.complete_text", return_value=(None, None)):
            file_memory_journal.write_journal(conn, _date.today())

        data = self._run_cli(["view", str(path), "--json"])
        self.assertEqual(data["file_path"], str(path.resolve()))
        self.assertEqual(len(data["entries"]), 1)
        entry = data["entries"][0]
        self.assertEqual(entry["linked_to"], "acme")
        self.assertEqual(entry["why"], "board prep")
        self.assertEqual(data["preview"]["kind"], "binary")
        # Graph mapping: the file is evidence for today's journal claim.
        relations = {r["relation"] for r in data["relations"]}
        self.assertIn("evidence_for", relations)
        journal_side = " ".join(
            str(r.get("to") or "") + str(r.get("from") or "") for r in data["relations"]
        )
        self.assertIn("Daily journal", journal_side)

    def test_view_json_includes_readable_source_preview(self) -> None:
        path = self.make_file("Feature.swift", "import Foundation\nstruct Feature {}\n").resolve()
        data = self._run_cli(["view", str(path), "--json"])
        self.assertEqual(data["preview"]["kind"], "source")
        self.assertIn("struct Feature", data["preview"]["text"])
        self.assertFalse(data["preview"]["truncated"])


# ---------------------------------------------------------------------------
# TCC observability — unreadable watch roots must be loud, never silent
# ---------------------------------------------------------------------------

from file_memory_ops import warn_unreadable_roots  # noqa: E402


class TestUnreadableRootsAreLoud(BaseDirTestCase):
    def test_unreadable_root_is_reported_with_remediation(self) -> None:
        locked = self.tmp / "locked"
        locked.mkdir()
        os.chmod(locked, 0o000)
        try:
            stderr = io.StringIO()
            with mock.patch("sys.stderr", stderr):
                unreadable = warn_unreadable_roots([str(locked)])
            self.assertEqual(unreadable, [str(locked)])
            self.assertIn("denied access", stderr.getvalue())
            self.assertIn("Full Disk Access", stderr.getvalue())
        finally:
            os.chmod(locked, 0o755)

    def test_readable_root_stays_quiet(self) -> None:
        stderr = io.StringIO()
        with mock.patch("sys.stderr", stderr):
            unreadable = warn_unreadable_roots([str(self.tmp)])
        self.assertEqual(unreadable, [])
        self.assertEqual(stderr.getvalue(), "")

    def test_all_walks_surface_errors(self) -> None:
        # Per-site pin: every os.walk in ops must carry the onerror handler.
        source = (PROJECT_DIR / "file_memory_ops.py").read_text()
        walks = source.count("os.walk(")
        with_handler = source.count("onerror=_walk_error")
        self.assertEqual(
            walks,
            with_handler,
            f"{walks} os.walk call(s) but only {with_handler} pass onerror=_walk_error — "
            "a silent walk hides TCC denials",
        )


# ---------------------------------------------------------------------------
# Shippability: version + doctor
# ---------------------------------------------------------------------------

class TestShippability(BaseDirTestCase):
    def test_version_flag(self) -> None:
        from file_memory_cli import build_parser
        from file_memory_config import FILE_MEMORY_VERSION

        stdout = io.StringIO()
        with mock.patch("sys.stdout", stdout), self.assertRaises(SystemExit):
            build_parser().parse_args(["--version"])
        self.assertIn(FILE_MEMORY_VERSION, stdout.getvalue())

    def test_doctor_runs_and_reports(self) -> None:
        from file_memory_doctor import cmd_doctor

        stdout = io.StringIO()
        try:
            with mock.patch("sys.stdout", stdout):
                cmd_doctor(argparse.Namespace())
        except SystemExit:
            pass  # failures on a CI-like env are acceptable; output must exist
        output = stdout.getvalue()
        self.assertIn("doctor", output)
        self.assertIn("catalog opens", output)

    def test_no_user_specific_paths_anywhere_tracked(self) -> None:
        # Full-repo pin (audit found README JSON blocks escaped the earlier
        # launcher-only pin — same multi-site lesson again): no tracked text
        # file may reference the author's home directory.
        import subprocess as sp

        tracked = sp.run(
            ["git", "ls-files"], cwd=PROJECT_DIR, stdout=sp.PIPE, text=True
        ).stdout.splitlines()
        needle = "/Users/" + "lukekist"  # split so this file passes its own scan
        for name in tracked:
            path = PROJECT_DIR / name
            if not path.is_file():
                continue
            try:
                content = path.read_text()
            except UnicodeDecodeError:
                continue
            with self.subTest(file=name):
                self.assertNotIn(needle, content, f"{name} hardcodes a user path")

    def test_graph_json_shape(self) -> None:
        path = self.make_file("g.txt").resolve()
        conn = ensure_db()
        remember_file(conn, path, "graph seed", "w", "proj", "", 3, "", "")
        data = self._run_cli_graph()
        self.assertGreaterEqual(len(data["nodes"]), 2)  # file + claim at least
        types = {n["type"] for n in data["nodes"]}
        self.assertIn("file", types)
        self.assertIn("claim", types)
        node_ids = {n["id"] for n in data["nodes"]}
        for edge in data["edges"]:
            self.assertIn(edge["from"], node_ids)
            self.assertIn(edge["to"], node_ids)

    def _run_cli_graph(self) -> dict:
        from file_memory_cli import build_parser

        stdout = io.StringIO()
        with mock.patch("sys.stdout", stdout):
            args = build_parser().parse_args(["graph", "--json"])
            args.func(args)
        return json.loads(stdout.getvalue())

    def test_detail_relations_hide_superseded_counterparts(self) -> None:
        # Re-running the journal supersedes old versions; the drill-down
        # pane must only show relations to the ACTIVE picture.
        path = self.make_file("r.txt").resolve()
        conn = ensure_db()
        remember_file(conn, path, "seed", "w", "", "", 3, "", "")
        with mock.patch("file_memory_providers.complete_text", return_value=(None, None)):
            file_memory_journal.write_journal(conn, _date.today())
            file_memory_journal.write_journal(conn, _date.today())  # supersedes v1
        from file_memory_cli import _view_relations

        relations = _view_relations(conn, str(path))
        journal_mentions = [
            r for r in relations
            if "Daily journal" in str(r.get("to") or "") + str(r.get("from") or "")
        ]
        self.assertEqual(len(journal_mentions), 1, "only the active journal version may appear")

    def test_mcp_version_matches_project_version(self) -> None:
        from file_memory_config import FILE_MEMORY_VERSION

        source = (PROJECT_DIR / "file_memory_mcp.py").read_text()
        self.assertIn('FILE_MEMORY_VERSION', source)
        self.assertNotIn('"version": "0.', source, "no hardcoded version strings")


# ---------------------------------------------------------------------------
# Journal + chat: days and conversations enter the graph
# ---------------------------------------------------------------------------

import file_memory_journal  # noqa: E402
import file_memory_chat  # noqa: E402
from datetime import date as _date  # noqa: E402


class TestJournal(BaseDirTestCase):
    def _seed_day(self, conn) -> list:
        ids = []
        for name, summary, linked in [
            ("a.pdf", "quarterly report", "acme"),
            ("b.png", "bank screenshot", "finance"),
        ]:
            ids.append(
                remember_file(conn, self.make_file(name), summary, "w", linked, "", 3, "", "")
            )
        return ids

    def test_journal_writes_remembers_and_links(self) -> None:
        conn = ensure_db()
        entry_ids = self._seed_day(conn)
        capsule = json.dumps({"theme": "Finance day", "mission": "Close the books",
                              "status": "productive", "decisions": ["Keep receipts"],
                              "next": ["File taxes"], "lessons": []})
        with mock.patch("file_memory_providers.complete_text", return_value=(capsule, "local")):
            path, journal_id = file_memory_journal.write_journal(conn, _date.today())
        self.assertTrue(path.exists())
        text = path.read_text()
        self.assertIn("DAY CAPSULE", text)
        self.assertIn("quarterly report", text)
        self.assertIn("Finance day", text)
        self.assertIn("Keep receipts", text)
        self.assertIn("File taxes", text)
        # Image entries emit inline-render markers for the bar.
        self.assertIn("![capture](", text)
        self.assertIn("b.png", text)
        self.assertIsNotNone(journal_id)
        # Graph: each day entry is evidence for the journal claim.
        from file_memory_storage import get_entry_relations

        relations = get_entry_relations(conn, str(journal_id))
        related_ids = {r["from_node"] for r in relations} | {r["to_node"] for r in relations}
        self.assertGreaterEqual(len(relations), len(entry_ids))

    def test_journal_no_captures_writes_empty_no_entry(self) -> None:
        conn = ensure_db()
        with mock.patch("file_memory_providers.complete_text", return_value=(None, None)):
            path, journal_id = file_memory_journal.write_journal(conn, _date(2001, 1, 1))
        self.assertTrue(path.exists())
        self.assertIsNone(journal_id)

    def test_journal_rerun_supersedes_previous_version(self) -> None:
        conn = ensure_db()
        self._seed_day(conn)
        with mock.patch("file_memory_providers.complete_text", return_value=(None, None)):
            _path, first_id = file_memory_journal.write_journal(conn, _date.today())
            _path, second_id = file_memory_journal.write_journal(conn, _date.today())
        self.assertNotEqual(first_id, second_id)
        first_claim = conn.execute(
            "SELECT status FROM memory_nodes WHERE node_type='claim' AND entry_id=?",
            (first_id,),
        ).fetchone()
        self.assertEqual(first_claim["status"], "superseded")

    def test_capsule_excludes_memory_systems_own_files(self) -> None:
        conn = ensure_db()
        self._seed_day(conn)
        with mock.patch("file_memory_providers.complete_text", return_value=(None, None)):
            path1, _ = file_memory_journal.write_journal(conn, _date.today())
            # Second run: the first journal file is now itself an entry of
            # today — it must NOT appear as a captured item.
            path2, _ = file_memory_journal.write_journal(conn, _date.today())
        text = path2.read_text()
        self.assertNotIn("Daily journal", text.split("TIMELINE")[-1])
        self.assertEqual(path1, path2)

    def test_bar_cleanup_actions_are_top_level_only(self) -> None:
        # Approving "clean my desktop" must never flatten files out of
        # subfolders: plan and execute both pin --no-recursive.
        source = (PROJECT_DIR / "bar" / "FileMemoryBar.swift").read_text()
        self.assertEqual(
            source.count('"--no-recursive"'), 2,
            "both the plan call and the execute call must be top-level only",
        )

    def test_journal_survives_no_local_model(self) -> None:
        conn = ensure_db()
        self._seed_day(conn)
        with mock.patch("file_memory_providers.complete_text", return_value=(None, None)):
            path, journal_id = file_memory_journal.write_journal(conn, _date.today())
        self.assertTrue(path.exists())
        self.assertIsNotNone(journal_id)

    def test_live_day_summary_is_readable_and_structured(self) -> None:
        conn = ensure_db()
        self._seed_day(conn)
        rollup = {
            "total_seconds": 5400,
            "apps": [("Xcode", 3600), ("Preview", 1800)],
            "projects": [("acme", 5400)],
            "files": [],
        }
        worktrees = [{
            "name": "file_memory", "changes": 2, "modified": 2,
            "created": 0, "deleted": 0,
            "files": ["bar/FileMemoryBar.swift", "file_memory_journal.py"],
        }]
        with mock.patch("file_memory_tracker.collect_time", return_value=rollup), \
                mock.patch("file_memory_git.collect_git_activity", return_value=[]), \
                mock.patch("file_memory_git.collect_worktree_activity", return_value=worktrees):
            payload = file_memory_journal.build_day_summary(conn, _date.today())
        self.assertEqual(payload["items_captured"], 2)
        self.assertEqual(payload["screenshots"], 1)
        self.assertEqual(payload["active_seconds"], 5400)
        self.assertEqual(payload["active_time"], "1h 30m")
        self.assertIn("Work centered on", payload["narrative"])
        self.assertIn("Work still in motion", payload["narrative"])
        self.assertEqual(len(payload["entries"]), 2)

    def test_scribe_plist_is_periodic_local_and_low_impact(self) -> None:
        parsed = plistlib.loads(plistlib.dumps(file_memory_journal._scribe_plist(180)))
        self.assertEqual(parsed["Label"], file_memory_journal.SCRIBE_AGENT_LABEL)
        self.assertTrue(parsed["RunAtLoad"])
        self.assertEqual(parsed["StartInterval"], 180)
        self.assertTrue(parsed["LowPriorityIO"])
        argv = parsed["ProgramArguments"]
        self.assertIn("day-summary", argv)
        self.assertIn("--write", argv)
        self.assertNotIn("--ai", argv)

    def test_live_summary_cli_commands_are_wired(self) -> None:
        from file_memory_cli import build_parser

        summary = build_parser().parse_args(["day-summary", "--date", "2026-08-04", "--json"])
        self.assertEqual(summary.date, "2026-08-04")
        self.assertTrue(summary.json)
        scribe = build_parser().parse_args(["scribe", "install", "--interval", "180"])
        self.assertEqual(scribe.action, "install")
        self.assertEqual(scribe.interval, 180)


class TestGitCollector(BaseDirTestCase):
    def _make_repo(self) -> Path:
        import subprocess as sp

        repo = self.tmp / "proj"
        repo.mkdir()
        env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t",
                   GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t")
        sp.run(["git", "init", "-q"], cwd=repo, env=env, check=True)
        (repo / "a.txt").write_text("one")
        sp.run(["git", "add", "-A"], cwd=repo, env=env, check=True)
        sp.run(["git", "commit", "-qm", "add a.txt"], cwd=repo, env=env, check=True)
        (repo / "a.txt").write_text("two")
        (repo / "b.txt").write_text("new")
        sp.run(["git", "add", "-A"], cwd=repo, env=env, check=True)
        sp.run(["git", "commit", "-qm", "modify a, add b"], cwd=repo, env=env, check=True)
        return repo

    def test_collects_today_commits_and_file_counts(self) -> None:
        import file_memory_git

        repo = self._make_repo()
        file_memory_git.add_repo(str(repo))
        activity = file_memory_git.collect_git_activity(_date.today())
        self.assertEqual(len(activity), 1)
        entry = activity[0]
        self.assertEqual(len(entry["commits"]), 2)
        self.assertEqual(entry["commits"][0]["subject"], "add a.txt")  # chronological
        self.assertEqual(entry["created"], 2)   # a.txt + b.txt both born today
        self.assertEqual(entry["deleted"], 0)

    def test_collects_uncommitted_work_for_live_scribe(self) -> None:
        import file_memory_git

        repo = self._make_repo()
        file_memory_git.add_repo(str(repo))
        (repo / "a.txt").write_text("work in progress")
        (repo / "draft.swift").write_text("new")
        activity = file_memory_git.collect_worktree_activity()
        self.assertEqual(len(activity), 1)
        self.assertEqual(activity[0]["changes"], 2)
        self.assertIn("a.txt", activity[0]["files"])
        self.assertIn("draft.swift", activity[0]["files"])

    def test_capsule_includes_built_section_and_totals(self) -> None:
        import file_memory_git

        repo = self._make_repo()
        file_memory_git.add_repo(str(repo))
        conn = ensure_db()
        remember_file(conn, self.make_file("x.png"), "shot", "w", "p", "", 3, "", "")
        with mock.patch("file_memory_providers.complete_text", return_value=(None, None)):
            path, _id = file_memory_journal.write_journal(conn, _date.today())
        text = path.read_text()
        self.assertIn("BUILT (git)", text)
        self.assertIn("modify a, add b", text)
        self.assertIn("Commits: 2", text)
        self.assertIn("commit: add a.txt", text)  # merged into TIMELINE

    def test_add_repo_rejects_non_repo(self) -> None:
        import file_memory_git

        with self.assertRaises(ValueError):
            file_memory_git.add_repo(str(self.tmp))

    def test_repo_registry_flags_wired(self) -> None:
        from file_memory_cli import build_parser

        args = build_parser().parse_args(["journal", "--add-repo", "/tmp/x"])
        self.assertEqual(args.add_repo, "/tmp/x")
        self.assertTrue(build_parser().parse_args(["journal", "--list-repos"]).list_repos)

    def test_project_inventory_matches_query_and_describes_layout(self) -> None:
        import file_memory_git

        root = self.tmp / "projects"
        repo = root / "kist-alpha"
        (repo / "Sources").mkdir(parents=True)
        (repo / "README.md").write_text(
            "# Kist Alpha\n\nA focused agent shell for testing project inventory answers.\n"
        )
        (repo / "Sources" / "main.swift").write_text("print(\"hello\")")
        (repo / "Package.swift").write_text("// package")
        (root / "unrelated-notes").mkdir()

        projects = file_memory_git.discover_matching_projects(
            "show me every kist project", roots=[root]
        )
        self.assertEqual([project["name"] for project in projects], ["kist-alpha"])
        self.assertIn("agent shell", projects[0]["synopsis"])
        self.assertIn("Sources", projects[0]["folders"])
        self.assertIn("Package.swift", projects[0]["files"])
        self.assertEqual(projects[0]["git_state"], "not a git repository")

    def test_read_only_project_research_returns_answer_and_clickable_sources(self) -> None:
        import file_memory_research

        root = self.tmp / "projects"
        repo = root / "kist-loop"
        docs = repo / "docs"
        docs.mkdir(parents=True)
        (repo / "README.md").write_text(
            "# Kist Loop\n\nA local orchestration loop for researched, verified work.\n"
        )
        (docs / "ARCHITECTURE.md").write_text(
            "# Architecture\n\nResearch feeds planning, specialist builds, and independent review.\n"
        )
        with mock.patch.object(
            file_memory_research,
            "chat_complete",
            return_value=(
                f"# Project Research\nkist-loop coordinates researched and verified work.\n"
                f"Exact location: {repo}",
                "local",
            ),
        ):
            result = file_memory_research.research_query(
                "what is the kist-loop system", roots=[root]
            )

        self.assertIn("coordinates", result["summary"])
        paths = {source["file_path"] for source in result["sources"]}
        self.assertIn(str(repo / "README.md"), paths)
        self.assertTrue(any(entry["file_path"] in paths for entry in result["entries"]))
        self.assertFalse((self.tmp / "base" / "conversations").exists())

    def test_research_command_is_wired_for_scoped_file_followups(self) -> None:
        from file_memory_cli import build_parser

        args = build_parser().parse_args([
            "research", "explain this file", "--path", "/tmp/example.md", "--json",
        ])
        self.assertEqual(args.query, "explain this file")
        self.assertEqual(args.path, "/tmp/example.md")
        self.assertTrue(args.json)
        scan = build_parser().parse_args(["research", "kist loop", "--scan-only"])
        self.assertTrue(scan.scan_only)


class TestChat(BaseDirTestCase):
    def test_one_shot_chat_grounds_persists_and_learns(self) -> None:
        conn = ensure_db()
        remember_file(
            conn, self.make_file("d2.txt"), "Diablo 2 render notes", "wine debugging",
            "perslis", "", 4, "gaming", "",
        )
        replies = iter([
            ("You were debugging Diablo 2 rendering under Wine.", "local"),
            ('["User is working on running Diablo 2 on macOS"]', "local"),
        ])
        with mock.patch.object(
            file_memory_chat, "chat_complete", side_effect=lambda *a, **k: next(replies)
        ), mock.patch("sys.stdout", io.StringIO()) as stdout:
            file_memory_chat.cmd_chat(argparse.Namespace(message=["what", "about", "diablo"]))

        conv = file_memory_chat._conversation_path(_date.today())
        self.assertTrue(conv.exists())
        text = conv.read_text()
        self.assertIn("what about diablo", text)
        self.assertIn("debugging Diablo 2", text)
        # Conversation remembered into the catalog.
        row = conn.execute(
            "SELECT COUNT(*) AS c FROM entries WHERE file_path=?", (str(conv),)
        ).fetchone()
        self.assertEqual(row["c"], 1)
        # Learned fact became a context node.
        node = conn.execute(
            "SELECT COUNT(*) AS c FROM memory_nodes WHERE node_type='context' AND label LIKE '%Diablo 2%'"
        ).fetchone()
        self.assertEqual(node["c"], 1)
        self.assertIn("learned about you", stdout.getvalue())

    def test_chat_degrades_when_model_unavailable(self) -> None:
        ensure_db()
        with mock.patch.object(file_memory_chat, "chat_complete", return_value=(None, None)), \
                mock.patch("sys.stdout", io.StringIO()) as stdout:
            file_memory_chat.cmd_chat(argparse.Namespace(message=["hello"]))
        self.assertIn("local model unavailable", stdout.getvalue())

    def test_memory_context_injected_into_model_messages(self) -> None:
        conn = ensure_db()
        remember_file(conn, self.make_file("x.txt"), "tax documents 2026", "filing",
                      "", "", 3, "taxes", "")
        captured: list = []

        def fake_chat(messages, **kwargs):
            captured.append([m["content"] for m in messages])
            return ("ok", "local")

        with mock.patch.object(file_memory_chat, "chat_complete", side_effect=fake_chat):
            messages = [{"role": "system", "content": "s"}]
            file_memory_chat.chat_turn(conn, messages, "taxes")
        self.assertTrue(any("tax documents 2026" in c for c in captured[0]))

    def test_project_question_has_grounded_fallback_without_model(self) -> None:
        conn = ensure_db()
        project = {
            "name": "kist-alpha", "path": "/tmp/kist-alpha",
            "source_path": "/tmp/kist-alpha/README.md",
            "synopsis": "Agent shell prototype", "branch": "main",
            "latest": "2026-08-10|Ship search", "tracked_file_count": 12,
            "git_state": "git repository",
            "folders": ["Sources", "Tests"], "folder_count": 2,
            "files": ["README.md", "Package.swift"], "top_level_file_count": 2,
        }
        with mock.patch("file_memory_git.discover_matching_projects", return_value=[project]), \
                mock.patch.object(file_memory_chat, "chat_complete", return_value=(None, None)):
            reply, sources = file_memory_chat.chat_turn(
                conn, [{"role": "system", "content": "s"}],
                "what were the kist projects",
            )
        self.assertIsNotNone(reply)
        self.assertIn("kist-alpha", reply)
        self.assertIn("Sources", reply)
        self.assertEqual(sources[0]["kind"], "project")

    def test_global_swift_search_routes_questions_to_file_results(self) -> None:
        source = (PROJECT_DIR / "bar" / "FileMemoryBar.swift").read_text()
        self.assertIn("runResearch(retrievalQuery)", source)
        self.assertIn('["research", query, "--json", "--limit", "40"]', source)
        self.assertIn('token.hasSuffix("find")', source)
        self.assertIn("tokens.count >= 8 && !looksLikePath", source)
        self.assertIn("Ask AI About This", source)
        self.assertIn("Ask a follow-up about these grounded files…", source)
        self.assertIn("researchFollowupSubmitted", source)
        self.assertIn("showMode(.files)", source)
        self.assertNotIn("composer.stringValue = query", source)
        self.assertIn("generation == self.daysReloadGeneration", source)


# ---------------------------------------------------------------------------
# Universal provider layer — any model, any lab, any country
# ---------------------------------------------------------------------------

import file_memory_providers as providers  # noqa: E402


class TestUniversalProviders(BaseDirTestCase):
    def test_registry_covers_all_promised_labs(self) -> None:
        # Per-name pin: the universality promise is these exact providers.
        promised = ["local", "claude", "openai", "gemini", "grok",
                    "deepseek", "qwen", "kimi", "glm", "anthropic", "custom"]
        for name in promised:
            with self.subTest(provider=name):
                self.assertIn(name, providers.PROVIDER_ORDER)

    def test_openai_compat_entries_are_complete(self) -> None:
        for name, spec in providers.OPENAI_COMPAT.items():
            with self.subTest(provider=name):
                self.assertTrue("url" in spec or "url_env" in spec)
                self.assertIn("key_env", spec)
                self.assertIn("model", spec)
                self.assertIn("vision", spec)

    def test_explicit_provider_is_honored_alone(self) -> None:
        self.assertEqual(providers.resolve_chain("grok"), ["grok"])
        self.assertEqual(providers.resolve_chain("kimi"), ["kimi"])

    def test_vision_need_drops_text_only_providers(self) -> None:
        env = dict(_NO_PROVIDER_ENV, DEEPSEEK_API_KEY="x", DASHSCOPE_API_KEY="y")
        with mock.patch.dict(os.environ, env), \
                mock.patch.object(providers, "_has_cli", return_value=False), \
                mock.patch("file_memory_ai._ollama_list_models", return_value=[]):
            no_vision = providers.resolve_chain(needs_vision=False)
            with_vision = providers.resolve_chain(needs_vision=True)
        self.assertEqual(no_vision, ["deepseek", "qwen"])
        self.assertEqual(with_vision, ["qwen"], "text-only deepseek must be skipped for images")

    def test_saved_default_leads_the_chain(self) -> None:
        from file_memory_config import save_config_value

        save_config_value("ai_provider", "qwen")
        env = dict(_NO_PROVIDER_ENV, DEEPSEEK_API_KEY="x", DASHSCOPE_API_KEY="y")
        with mock.patch.dict(os.environ, env), \
                mock.patch.object(providers, "_has_cli", return_value=False), \
                mock.patch("file_memory_ai._ollama_list_models", return_value=[]):
            chain = providers.resolve_chain()
        self.assertEqual(chain[0], "qwen")

    def test_models_use_persists_config(self) -> None:
        from file_memory_config import load_config

        with mock.patch("sys.stdout", io.StringIO()):
            providers.cmd_models(argparse.Namespace(action="use", provider="grok", model="grok-4"))
        config = load_config()
        self.assertEqual(config["ai_provider"], "grok")
        self.assertEqual(config["ai_model"], "grok-4")

    def test_models_use_rejects_unknown_provider(self) -> None:
        with self.assertRaises(ValueError):
            providers.cmd_models(argparse.Namespace(action="use", provider="skynet", model=None))

    def test_image_payload_uses_data_url(self) -> None:
        messages = providers._openai_messages_with_image("look", "QUJD", "image/png")
        image_part = messages[0]["content"][1]
        self.assertEqual(image_part["image_url"]["url"], "data:image/png;base64,QUJD")

    def test_models_status_renders_without_network_surprises(self) -> None:
        with mock.patch("file_memory_ai._ollama_list_models", return_value=[]), \
                mock.patch.object(providers, "_has_cli", return_value=False), \
                mock.patch.dict(os.environ, _NO_PROVIDER_ENV), \
                mock.patch("sys.stdout", io.StringIO()) as stdout:
            providers.cmd_models(argparse.Namespace(action="status", provider=None, model=None))
        out = stdout.getvalue()
        for name in providers.PROVIDER_ORDER:
            self.assertIn(name, out)
        self.assertIn("no vision", out)  # deepseek honesty marker

    def test_explicit_model_binds_to_chain_head_only(self) -> None:
        # Review finding: an explicit model must never poison fallback
        # providers with a foreign model name.
        calls = {}

        def fake_generate(model, prompt, images):
            calls["local_model"] = model
            return None  # local fails; chain moves on

        def fake_gemini(parts, model=None):
            calls["gemini_model"] = model
            return json.dumps({"summary": "ok"})

        env = dict(_NO_PROVIDER_ENV, GEMINI_API_KEY="k")
        with mock.patch("file_memory_ai._call_ollama_generate", side_effect=fake_generate), \
                mock.patch("file_memory_ai._ollama_list_models",
                           return_value=[{"name": "qwen3-vl:4b", "details": {"families": ["qwen3vl"]}}]), \
                mock.patch("file_memory_ai._call_gemini", side_effect=fake_gemini), \
                mock.patch.object(providers, "_has_cli", return_value=False), \
                mock.patch.dict(os.environ, env), \
                mock.patch.object(providers, "_ready_cache", (0.0, set())):
            text, used = providers.complete_text("p", provider="auto", model="my-ollama-model")
        self.assertEqual(calls["local_model"], "my-ollama-model")
        self.assertIsNone(calls["gemini_model"], "fallback must NOT receive the local model name")
        self.assertEqual(used, "gemini")

    def test_saved_ai_model_is_actually_used(self) -> None:
        # Review finding: `models use grok grok-4` saved ai_model but nothing
        # read it back.
        from file_memory_config import save_config_value

        save_config_value("ai_provider", "gemini")
        save_config_value("ai_model", "gemini-ultra-test")
        seen = {}

        def fake_gemini(parts, model=None):
            seen["model"] = model
            return json.dumps({"summary": "ok"})

        with mock.patch("file_memory_ai._call_gemini", side_effect=fake_gemini):
            providers.complete_text("p", provider="gemini")
        self.assertEqual(seen["model"], "gemini-ultra-test")

    def test_unavailable_configured_default_warns(self) -> None:
        from file_memory_config import save_config_value

        save_config_value("ai_provider", "kimi")  # no key in env
        stderr = io.StringIO()
        with mock.patch.object(providers, "_has_cli", return_value=False), \
                mock.patch("file_memory_ai._ollama_list_models", return_value=[]), \
                mock.patch.dict(os.environ, _NO_PROVIDER_ENV), \
                mock.patch.object(providers, "_ready_cache", (0.0, set())), \
                mock.patch.object(providers, "_warned_skipped_default", False), \
                mock.patch("sys.stderr", stderr):
            providers.resolve_chain()
        self.assertIn("configured provider 'kimi' is unavailable", stderr.getvalue())

    def test_compat_complete_skips_image_for_text_only_provider(self) -> None:
        with mock.patch.dict(os.environ, {"DEEPSEEK_API_KEY": "x"}), \
                mock.patch.object(providers, "_openai_compat_call") as call:
            result = providers._compat_complete("deepseek", "p", "IMGB64", "image/png", None)
        self.assertIsNone(result)
        call.assert_not_called()


# ---------------------------------------------------------------------------
# Activity tracker — sessions, doc linking, hours, capsule TIME
# ---------------------------------------------------------------------------

import file_memory_tracker as tracker  # noqa: E402
import file_memory_activity as activity  # noqa: E402
from datetime import datetime as _dt, timedelta as _td  # noqa: E402


class TestActivityTracker(BaseDirTestCase):
    def test_coalescer_builds_sessions_and_respects_idle(self) -> None:
        c = tracker.Coalescer(interval=15, idle_limit=150)
        t0 = _dt(2026, 8, 4, 10, 0, 0)
        # 3 samples in Word, then idle, then 2 samples in Xcode
        for i in range(3):
            c.feed(tracker.Sample(t0 + _td(seconds=15 * i), "Word", "case.docx — Word", 0))
        c.feed(tracker.Sample(t0 + _td(seconds=45), "Word", "case.docx — Word", 999))  # idle
        for i in range(2):
            c.feed(tracker.Sample(t0 + _td(seconds=60 + 15 * i), "Xcode", "main.swift", 0))
        c.flush()
        sessions = c.drain()
        self.assertEqual(len(sessions), 2)
        self.assertEqual(sessions[0]["app"], "Word")
        self.assertEqual(sessions[0]["seconds"], 45)
        self.assertEqual(sessions[1]["app"], "Xcode")
        self.assertEqual(sessions[1]["seconds"], 30)

    def test_title_change_splits_sessions(self) -> None:
        c = tracker.Coalescer(interval=15)
        t0 = _dt(2026, 8, 4, 10, 0, 0)
        c.feed(tracker.Sample(t0, "Word", "brief-A.docx", 0))
        c.feed(tracker.Sample(t0 + _td(seconds=15), "Word", "brief-B.docx", 0))
        c.flush()
        self.assertEqual(len(c.drain()), 2)

    def test_doc_matching_links_title_to_remembered_file(self) -> None:
        conn = ensure_db()
        path = self.make_file("smith-v-jones-brief.pdf").resolve()
        remember_file(conn, path, "case brief", "w", "smith-case", "", 4, "", "")
        matched = tracker.match_doc_path(conn, "smith-v-jones-brief.pdf — Preview")
        self.assertEqual(matched, str(path))
        self.assertIsNone(tracker.match_doc_path(conn, "Untitled — TextEdit"))

    def test_store_and_rollup_hours_per_project(self) -> None:
        conn = ensure_db()
        path = self.make_file("smith-v-jones-brief.pdf").resolve()
        remember_file(conn, path, "case brief", "w", "smith-case", "", 4, "", "")
        t0 = _dt.now().replace(hour=9, minute=0, second=0, microsecond=0)
        tracker.store_sessions(conn, [
            {"app": "Preview", "title": "smith-v-jones-brief.pdf — Preview",
             "started": t0, "ended": t0 + _td(hours=2), "seconds": 7200},
            {"app": "Safari", "title": None,
             "started": t0 + _td(hours=2), "ended": t0 + _td(hours=2, minutes=30),
             "seconds": 1800},
        ])
        rollup = tracker.collect_time(conn, _date.today())
        self.assertEqual(rollup["total_seconds"], 9000)
        self.assertEqual(rollup["projects"][0], (str("smith-case"), 7200))
        self.assertEqual(rollup["files"][0][1], 7200)
        self.assertEqual(dict(rollup["apps"])["Safari"], 1800)

    def test_blip_sessions_are_preserved(self) -> None:
        conn = ensure_db()
        t0 = _dt.now()
        stored = tracker.store_sessions(conn, [
            {"app": "Finder", "title": None, "started": t0, "ended": t0, "seconds": 5},
        ])
        self.assertEqual(stored, 1)
        self.assertEqual(
            conn.execute("SELECT seconds FROM activity_sessions").fetchone()[0], 5
        )

    def test_capsule_gains_time_section(self) -> None:
        conn = ensure_db()
        path = self.make_file("smith-v-jones-brief.pdf").resolve()
        remember_file(conn, path, "case brief", "w", "smith-case", "", 4, "", "")
        t0 = _dt.now().replace(hour=9, minute=0, second=0, microsecond=0)
        tracker.store_sessions(conn, [
            {"app": "Preview", "title": "smith-v-jones-brief.pdf — Preview",
             "started": t0, "ended": t0 + _td(hours=1), "seconds": 3600},
        ])
        with mock.patch("file_memory_providers.complete_text", return_value=(None, None)):
            journal_path, _ = file_memory_journal.write_journal(conn, _date.today())
        text = journal_path.read_text()
        self.assertIn("TIME (tracked)", text)
        self.assertIn("1h 00m", text)
        self.assertIn("smith-case", text)

    def test_evidence_rollup_reports_unknown_gap_without_calling_it_idle(self) -> None:
        conn = ensure_db()
        t0 = _dt(2026, 8, 10, 9, 0, 0)
        for seconds in (0, 5, 10, 70, 75):
            activity.record_event(
                conn, "snapshot", source=activity.NATIVE_SOURCE,
                instance_id="native-1", occurred_at=t0 + _td(seconds=seconds),
                app="Xcode", bundle_id="com.apple.dt.Xcode", idle_seconds=0,
            )
        activity.record_heartbeat(
            conn, source=activity.NATIVE_SOURCE, instance_id="native-1",
            started_at=t0, observed_at=t0 + _td(seconds=75), status="running",
            permissions={"accessibility": True},
        )
        rollup = activity.activity_rollup(
            conn, t0.date(), now=t0 + _td(seconds=75), ingest=False
        )
        self.assertEqual(rollup["observed_seconds"], 15)
        self.assertEqual(rollup["engaged_seconds"], 15)
        self.assertEqual(rollup["session_seconds"], 75)
        self.assertEqual(rollup["unknown_seconds"], 60)
        self.assertEqual(rollup["coverage_percent"], 20.0)
        self.assertEqual(rollup["collector_status"], "healthy")

    def test_evidence_interval_is_split_at_midnight(self) -> None:
        conn = ensure_db()
        t0 = _dt(2026, 8, 10, 23, 59, 55)
        for seconds in (0, 5):
            activity.record_event(
                conn, "snapshot", source=activity.NATIVE_SOURCE,
                instance_id="native-1", occurred_at=t0 + _td(seconds=seconds),
                app="Terminal", idle_seconds=0,
            )
        prior = activity.activity_rollup(conn, t0.date(), now=t0 + _td(seconds=5), ingest=False)
        self.assertEqual(prior["engaged_seconds"], 5)
        self.assertEqual(prior["session_seconds"], 5)

    def test_overlapping_collectors_do_not_double_count(self) -> None:
        conn = ensure_db()
        t0 = _dt(2026, 8, 10, 12, 0, 0)
        for source in (activity.PYTHON_SOURCE, activity.NATIVE_SOURCE):
            for seconds in (0, 5, 10):
                activity.record_event(
                    conn, "snapshot", source=source, instance_id=source,
                    occurred_at=t0 + _td(seconds=seconds), app="List", idle_seconds=0,
                )
        rollup = activity.activity_rollup(conn, t0.date(), now=t0 + _td(seconds=10), ingest=False)
        self.assertEqual(rollup["observed_seconds"], 10)
        self.assertEqual(rollup["engaged_seconds"], 10)

    def test_monotonic_time_survives_wall_clock_change(self) -> None:
        conn = ensure_db()
        day = _date(2026, 8, 10)
        activity.record_event(
            conn, "snapshot", source=activity.NATIVE_SOURCE, instance_id="clock",
            occurred_at=_dt(2026, 8, 10, 10, 0, 0), monotonic_seconds=100,
            app="Terminal", idle_seconds=0,
        )
        activity.record_event(
            conn, "snapshot", source=activity.NATIVE_SOURCE, instance_id="clock",
            occurred_at=_dt(2026, 8, 10, 9, 59, 0), monotonic_seconds=105,
            app="Terminal", idle_seconds=0,
        )
        rollup = activity.activity_rollup(
            conn, day, now=_dt(2026, 8, 10, 10, 0, 5), ingest=False
        )
        self.assertEqual(rollup["observed_seconds"], 5)

    def test_cross_midnight_work_session_uses_evidence_but_not_engaged_time(self) -> None:
        conn = ensure_db()
        activity.record_event(
            conn, "inferred_activity", source="list-reconstruction",
            occurred_at=_dt(2026, 8, 9, 23, 0, 0), app="Git",
            inferred=True, confidence=0.9,
        )
        for seconds in (0, 5):
            activity.record_event(
                conn, "snapshot", source=activity.NATIVE_SOURCE, instance_id="native",
                occurred_at=_dt(2026, 8, 10, 1, 0, seconds),
                monotonic_seconds=100 + seconds, app="Xcode", idle_seconds=0,
            )
        rollup = activity.activity_rollup(
            conn, _date(2026, 8, 10), now=_dt(2026, 8, 10, 1, 0, 5), ingest=False
        )
        self.assertEqual(rollup["engaged_seconds"], 5)
        self.assertEqual(rollup["work_session_started_at"], "2026-08-09T23:00:00")
        self.assertEqual(rollup["work_session_seconds"], 7205)
        activity.record_session_boundary(
            conn, "end", at="2026-08-10T01:00:05"
        )
        ended = activity.current_work_session(
            conn, now=_dt(2026, 8, 10, 1, 0, 5)
        )
        self.assertEqual(ended["seconds"], 0)

    def test_spool_ingestion_is_idempotent_and_waits_for_complete_line(self) -> None:
        import json as _json

        conn = ensure_db()
        spool = self.tmp / "base" / activity.SPOOL_RELATIVE_PATH
        spool.parent.mkdir(parents=True, exist_ok=True)
        event = {
            "event_uuid": "fixed-event", "source": activity.NATIVE_SOURCE,
            "event_type": "snapshot", "occurred_at": "2026-08-10T10:00:00",
            "app": "List", "idle_seconds": 0,
        }
        encoded = _json.dumps(event)
        spool.write_text(encoded, encoding="utf-8")
        self.assertEqual(activity.ingest_spool(conn)["imported"], 0)
        with open(spool, "a", encoding="utf-8") as handle:
            handle.write("\n")
        self.assertEqual(activity.ingest_spool(conn)["imported"], 1)
        self.assertEqual(activity.ingest_spool(conn)["imported"], 0)

    def test_shell_integration_is_installable_and_removable(self) -> None:
        rc = self.tmp / ".zshrc"
        rc.write_text("export TESTING=1\n", encoding="utf-8")
        generated = activity.install_shell_integration(rc_path=rc)
        self.assertTrue(generated.exists())
        self.assertIn(activity.SHELL_BLOCK_BEGIN, rc.read_text(encoding="utf-8"))
        self.assertTrue(activity.uninstall_shell_integration(rc_path=rc))
        self.assertNotIn(activity.SHELL_BLOCK_BEGIN, rc.read_text(encoding="utf-8"))

    def test_tracker_plist_shape(self) -> None:
        import plistlib as _plistlib

        plist = tracker._tracker_plist()
        parsed = _plistlib.loads(_plistlib.dumps(plist))
        self.assertEqual(parsed["Label"], tracker.TRACKER_AGENT_LABEL)
        self.assertTrue(parsed["KeepAlive"])
        self.assertIn("track", parsed["ProgramArguments"])

    def test_activity_cli_command_text_does_not_overwrite_subcommand(self) -> None:
        from file_memory_cli import build_parser

        args = build_parser().parse_args([
            "activity", "command-start", "--id", "one", "--cwd", "/tmp",
            "--command", "swift test",
        ])
        self.assertEqual(args.command, "activity")
        self.assertEqual(args.command_text, "swift test")


class TestSemanticFilesystemLayer(BaseDirTestCase):
    def test_topics_people_and_explanation_share_one_graph(self) -> None:
        from file_memory_semantic import explain_file, semantic_facets

        conn = ensure_db()
        project = self.tmp / "project"
        project.mkdir()
        first = project / "brief.md"
        second = project / "plan.md"
        first.write_text("launch notes", encoding="utf-8")
        second.write_text("implementation", encoding="utf-8")
        remember_file(
            conn, first, "Windows compatibility brief", "project planning",
            "List Runtime", "", 4, "Windows,person:Ada,desktop", "",
        )
        remember_file(
            conn, second, "Windows implementation plan", "project planning",
            "List Runtime", "", 4, "Windows", "",
        )
        topics = semantic_facets(conn, "topics")["facets"]
        people = semantic_facets(conn, "people")["facets"]
        self.assertIn("Windows", {item["label"] for item in topics})
        self.assertNotIn("desktop", {item["label"].lower() for item in topics})
        self.assertIn("Ada", {item["label"] for item in people})
        explanation = explain_file(conn, str(first))
        self.assertEqual(explanation["project"], "List Runtime")
        self.assertEqual(explanation["people"], ["Ada"])
        self.assertTrue(any(item["path"] == str(second)
                            for item in explanation["related"]))
        self.assertTrue(explanation["evidence"])

    def test_directory_move_migrates_every_catalog_path(self) -> None:
        from file_memory_storage import migrate_path_tree

        conn = ensure_db()
        old = self.tmp / "old-project"
        old.mkdir()
        nested = old / "Sources"
        nested.mkdir()
        remembered = nested / "main.swift"
        remembered.write_text("print(1)", encoding="utf-8")
        remember_file(conn, remembered, "source", "test", "Mover", "", 3, "swift", "")
        new = self.tmp / "renamed-project"
        old.rename(new)
        migrate_path_tree(conn, old, new)
        expected = str(new / "Sources" / "main.swift")
        self.assertIsNotNone(conn.execute(
            "SELECT id FROM entries WHERE file_path=?", (expected,)
        ).fetchone())
        self.assertIsNotNone(conn.execute(
            "SELECT id FROM memory_nodes WHERE file_path=? AND status='active'", (expected,)
        ).fetchone())

    def test_grounded_chat_sources_become_durable_relations(self) -> None:
        from file_memory_chat import _remember_conversation

        conn = ensure_db()
        source = self.make_file("evidence.md", "important")
        remember_file(conn, source, "project evidence", "test", "Project A", "", 4, "", "")
        conversation = self.make_file("conversation.md", "you: explain it")
        entry_id = _remember_conversation(
            conn, conversation, "explain it",
            [{"file_path": str(source), "name": source.name, "summary": "evidence"}],
        )
        self.assertIsNotNone(entry_id)
        relation = conn.execute(
            "SELECT id FROM memory_relations WHERE relation='discussed_in' AND status='active'"
        ).fetchone()
        self.assertIsNotNone(relation)

    def test_retag_removes_stale_person_relationship(self) -> None:
        from file_memory_cli import cmd_tag
        from file_memory_semantic import semantic_facets

        conn = ensure_db()
        path = self.make_file("people.md", "notes")
        remember_file(conn, path, "notes", "test", "Project", "", 3, "person:Ada", "")
        self.assertIn("Ada", {item["label"] for item in semantic_facets(conn, "people")["facets"]})
        cmd_tag(argparse.Namespace(path=str(path), tags="person:Grace", finder_tags=False))
        people = {item["label"] for item in semantic_facets(conn, "people")["facets"]}
        self.assertIn("Grace", people)
        self.assertNotIn("Ada", people)

    def test_native_ui_exposes_semantic_and_safe_file_actions(self) -> None:
        source = (PROJECT_DIR / "bar" / "FileMemoryBar.swift").read_text()
        for marker in [
            "Why Is This Here?", "Quick Look", "Rename…", "Move To…",
            "Duplicate", "New Folder…", "Move to Trash…",
            "Undo Last File Action", 'loadFacets("topics"', 'loadFacets("people"',
            "Activity & Privacy Inspector", 'caption: "Observed"',
        ]:
            with self.subTest(marker=marker):
                self.assertIn(marker, source)

    def test_native_ui_uses_the_native_perslis_physical_bridge(self) -> None:
        source = (PROJECT_DIR / "bar" / "FileMemoryBar.swift").read_text()
        build = (PROJECT_DIR / "bar" / "build-filememory-bar.sh").read_text()
        for marker in [
            "View Screen", "Check Link", "COBOL Terminal", "PerslisBridgeViewer",
            "PerslisEstate", "PerslisTerminal", "vnc_port",
            "Authenticated bridge · observe-only · signed evidence",
        ]:
            with self.subTest(marker=marker):
                self.assertIn(marker, source + build)
        self.assertNotIn("Kist Work Agent", source)
        self.assertNotIn("WKWebView", source)
        self.assertNotIn("http://127.0.0.1:8765/", source)
        self.assertIn("NSAllowsLocalNetworking", build)
        self.assertNotIn("NSAllowsArbitraryLoadsInWebContent", build)

    def test_native_ui_has_fail_closed_perslis_network_control_plane(self) -> None:
        source = (PROJECT_DIR / "bar" / "FileMemoryBar.swift").read_text()
        for marker in [
            'navItem("Network", symbol: "network", target: .network)',
            "Perslis Physical Legacy Lab",
            "OBSERVE-ONLY DEFAULT",
            "Machine Registry  →  Policy Gate  →  Evidence Log  →  System Map",
            ".perslis/physical-lab/machines.json",
            "authorized_to_operate",
            "baseline drive image required before modification",
            "No network traffic occurs until Check Link or View Screen is explicitly chosen",
            "There is no subnet scan and no machine write",
            "DATA EXCHANGE & ROUTING", "TABLES & SHEETS", "GRAPH & ROUTES",
            "JSON  ·  CSV  ·  SQL  ·  Excel XML", ".perslis/physical-lab/exports",
        ]:
            with self.subTest(marker=marker):
                self.assertIn(marker, source)

# ---------------------------------------------------------------------------
# Terminal-conversation collector — Claude Code transcripts feed the journal
# ---------------------------------------------------------------------------
class TestTerminalCollector(BaseDirTestCase):
    """The journal's blind spot: work done in terminal (Claude Code) sessions.

    Fixtures are synthetic JSONL transcripts in a throwaway projects dir; no
    real ~/.claude or local model is ever touched.
    """

    def setUp(self) -> None:
        super().setUp()
        import file_memory_activity as activity

        self.activity = activity
        activity.save_activity_settings({"conversation_capture": "summarized"})
        self.projects = self.tmp / "claude" / "projects" / "-Users-tester-proj"
        self.projects.mkdir(parents=True, exist_ok=True)
        # Point the collector at the fixture dir so the journal path stays hermetic.
        self._prev_projects_env = os.environ.get("FILE_MEMORY_CLAUDE_PROJECTS")
        os.environ["FILE_MEMORY_CLAUDE_PROJECTS"] = str(self.projects.parent)

    def tearDown(self) -> None:
        if self._prev_projects_env is None:
            os.environ.pop("FILE_MEMORY_CLAUDE_PROJECTS", None)
        else:
            os.environ["FILE_MEMORY_CLAUDE_PROJECTS"] = self._prev_projects_env
        super().tearDown()

    def _write_session(self, name: str, records: list) -> Path:
        path = self.projects.parent / "-Users-tester-proj" / f"{name}.jsonl"
        path.write_text(
            "\n".join(json.dumps(r) for r in records) + "\n", encoding="utf-8"
        )
        return path

    def _human(self, sid, ts, text, **extra):
        rec = {"type": "user", "sessionId": sid, "timestamp": ts, "cwd": "/Users/tester/proj",
               "gitBranch": "main", "message": {"role": "user", "content": text}}
        rec.update(extra)
        return rec

    def _assistant(self, sid, ts, blocks):
        return {"type": "assistant", "sessionId": sid, "timestamp": ts,
                "cwd": "/Users/tester/proj", "gitBranch": "main",
                "message": {"role": "assistant", "content": blocks}}

    def _sessions(self, day):
        import file_memory_terminal as t
        return t.collect_day_sessions(day, projects_dir=self.projects.parent)

    def test_parses_human_intents_and_filters_noise(self) -> None:
        import datetime as dt
        day = dt.date(2026, 8, 15)
        base = "2026-08-15T15:00:00.000Z"
        self._write_session("s1", [
            self._human("s1", base, "add terminal capture to the journal"),
            self._assistant("s1", "2026-08-15T15:00:05.000Z",
                            [{"type": "tool_use", "name": "Bash", "input": {}}]),
            # A tool_result user turn is NOT a human intent.
            self._human("s1", "2026-08-15T15:00:06.000Z",
                        [{"type": "tool_result", "content": "ok"}]),
            # An injected system prompt is NOT a human intent.
            self._human("s1", "2026-08-15T15:00:07.000Z", "[system]\nyou are a helper"),
            # A sidechain sub-agent turn is NOT a human intent.
            self._human("s1", "2026-08-15T15:00:08.000Z", "internal", isSidechain=True),
            self._human("s1", "2026-08-15T15:00:09.000Z", "now run the tests"),
        ])
        sessions = self._sessions(day)
        self.assertEqual(len(sessions), 1)
        agg = sessions[0]
        self.assertEqual(agg["human_messages"], 2)
        self.assertEqual(agg["tool_uses"], 1)
        self.assertEqual(agg["intents"],
                         ["add terminal capture to the journal", "now run the tests"])
        self.assertEqual(agg["project_path"], "/Users/tester/proj")

    def test_harness_blobs_are_not_human_intent(self) -> None:
        import datetime as dt
        day = dt.date(2026, 8, 15)
        # A pasted task-notification / reminder must not become the session intent.
        self._write_session("noise", [
            self._human("noise", "2026-08-15T10:00:00.000Z",
                        "<task-notification>\n<task-id>abc</task-id> done"),
            self._assistant("noise", "2026-08-15T10:00:01.000Z", [{"type": "text", "text": "ok"}]),
            self._human("noise", "2026-08-15T10:00:02.000Z", "fix the drag and drop panel"),
        ])
        sessions = self._sessions(day)
        self.assertEqual(len(sessions), 1)
        self.assertEqual(sessions[0]["intents"], ["fix the drag and drop panel"])

    def test_session_without_human_prompt_is_dropped(self) -> None:
        import datetime as dt
        day = dt.date(2026, 8, 15)
        # Headless researcher call: only a system prompt + assistant reply.
        self._write_session("headless", [
            self._human("h1", "2026-08-15T10:00:00.000Z", "[system]\nresearch this"),
            self._assistant("h1", "2026-08-15T10:00:01.000Z", [{"type": "text", "text": "done"}]),
        ])
        self.assertEqual(self._sessions(day), [])

    def test_records_idempotent_upsert(self) -> None:
        import datetime as dt
        import file_memory_terminal as t
        day = dt.date(2026, 8, 15)
        self._write_session("s2", [
            self._human("s2", "2026-08-15T12:00:00.000Z", "build the collector"),
            self._assistant("s2", "2026-08-15T12:00:01.000Z", [{"type": "text", "text": "ok"}]),
        ])
        conn = ensure_db()
        r1 = t.record_terminal_markers(conn, day, summarize=False,
                                       projects_dir=self.projects.parent)
        r2 = t.record_terminal_markers(conn, day, summarize=False,
                                       projects_dir=self.projects.parent)
        self.assertEqual(r1["recorded"], 1)
        self.assertEqual(r2["recorded"], 1)
        rows = conn.execute(
            "SELECT COUNT(*) FROM activity_events WHERE source='list-terminal'"
        ).fetchone()[0]
        self.assertEqual(rows, 1)  # upsert, not a duplicate

    def test_off_mode_records_nothing(self) -> None:
        import datetime as dt
        import file_memory_terminal as t
        self.activity.save_activity_settings({"conversation_capture": "off"})
        day = dt.date(2026, 8, 15)
        self._write_session("s3", [
            self._human("s3", "2026-08-15T12:00:00.000Z", "should not be captured"),
            self._assistant("s3", "2026-08-15T12:00:01.000Z", [{"type": "text", "text": "ok"}]),
        ])
        conn = ensure_db()
        report = t.record_terminal_markers(conn, day, projects_dir=self.projects.parent)
        self.assertEqual(report["mode"], "off")
        rows = conn.execute(
            "SELECT COUNT(*) FROM activity_events WHERE source='list-terminal'"
        ).fetchone()[0]
        self.assertEqual(rows, 0)

    def test_counts_mode_stores_no_intent_text(self) -> None:
        import datetime as dt
        import file_memory_terminal as t
        self.activity.save_activity_settings({"conversation_capture": "counts"})
        day = dt.date(2026, 8, 15)
        secret = "my api key is sk-supersecret-should-never-persist"
        self._write_session("s4", [
            self._human("s4", "2026-08-15T12:00:00.000Z", secret),
            self._assistant("s4", "2026-08-15T12:00:01.000Z", [{"type": "text", "text": "ok"}]),
        ])
        conn = ensure_db()
        t.record_terminal_markers(conn, day, projects_dir=self.projects.parent)
        payload = conn.execute(
            "SELECT payload FROM activity_events WHERE source='list-terminal'"
        ).fetchone()[0]
        self.assertNotIn("supersecret", payload)
        data = json.loads(payload)
        self.assertEqual(data["summary"], "")
        self.assertEqual(data["summary_source"], "counts")
        self.assertEqual(data["human_messages"], 1)

    def test_summarized_falls_back_to_redacted_without_model(self) -> None:
        import datetime as dt
        import file_memory_terminal as t
        day = dt.date(2026, 8, 15)
        self._write_session("s5", [
            self._human("s5", "2026-08-15T12:00:00.000Z", "wire the journal narrative"),
            self._assistant("s5", "2026-08-15T12:00:01.000Z", [{"type": "text", "text": "ok"}]),
        ])
        conn = ensure_db()
        # summarize=False never calls the model → redacted fallback, flagged pending.
        report = t.record_terminal_markers(conn, day, summarize=False,
                                           projects_dir=self.projects.parent)
        self.assertEqual(report["pending"], 1)
        data = json.loads(conn.execute(
            "SELECT payload FROM activity_events WHERE source='list-terminal'"
        ).fetchone()[0])
        self.assertEqual(data["summary_source"], "redacted-fallback")
        self.assertEqual(data["summary"], "wire the journal narrative")

    def test_summarized_uses_and_upgrades_model_summary(self) -> None:
        import datetime as dt
        import file_memory_terminal as t
        day = dt.date(2026, 8, 15)
        self._write_session("s6", [
            self._human("s6", "2026-08-15T12:00:00.000Z", "raw noisy pasted prompt text"),
            self._assistant("s6", "2026-08-15T12:00:01.000Z", [{"type": "text", "text": "ok"}]),
        ])
        conn = ensure_db()
        calls = []
        original = t._model_summary
        t._model_summary = lambda agg: (calls.append(agg["session_id"]) or "Clean neutral summary.")
        try:
            report = t.record_terminal_markers(conn, day, summarize=True,
                                               projects_dir=self.projects.parent)
            self.assertEqual(report["pending"], 0)
            self.assertEqual(calls, ["s6"])
            data = json.loads(conn.execute(
                "SELECT payload FROM activity_events WHERE source='list-terminal'"
            ).fetchone()[0])
            self.assertEqual(data["summary"], "Clean neutral summary.")
            self.assertEqual(data["summary_source"], "local-model")
            # Second fast pass reuses the cached summary — no model call.
            report2 = t.record_terminal_markers(conn, day, summarize=False,
                                                projects_dir=self.projects.parent)
            self.assertEqual(report2["pending"], 0)
            self.assertEqual(calls, ["s6"])  # not called again
        finally:
            t._model_summary = original

    def test_long_session_split_per_day(self) -> None:
        import datetime as dt
        import file_memory_terminal as t
        # One session with turns on two different local days.
        self._write_session("span", [
            self._human("span", "2026-08-15T20:00:00.000Z", "day one work"),
            self._assistant("span", "2026-08-15T20:00:01.000Z", [{"type": "text", "text": "ok"}]),
            self._human("span", "2026-08-16T09:00:00.000Z", "day two work"),
            self._assistant("span", "2026-08-16T09:00:01.000Z", [{"type": "text", "text": "ok"}]),
        ])
        d1 = self._sessions(dt.date(2026, 8, 15))
        d2 = self._sessions(dt.date(2026, 8, 16))
        self.assertEqual(len(d1), 1)
        self.assertEqual(len(d2), 1)
        self.assertEqual(d1[0]["intents"], ["day one work"])
        self.assertEqual(d2[0]["intents"], ["day two work"])
        # Distinct anchors per day, no collision.
        conn = ensure_db()
        t.record_terminal_markers(conn, dt.date(2026, 8, 15), summarize=False,
                                  projects_dir=self.projects.parent)
        t.record_terminal_markers(conn, dt.date(2026, 8, 16), summarize=False,
                                  projects_dir=self.projects.parent)
        rows = conn.execute(
            "SELECT COUNT(*) FROM activity_events WHERE source='list-terminal'"
        ).fetchone()[0]
        self.assertEqual(rows, 2)

    def test_journal_surfaces_terminal_sessions(self) -> None:
        import datetime as dt
        import file_memory_terminal as t
        from file_memory_journal import build_day_summary
        day = dt.date(2026, 8, 15)
        self._write_session("s7", [
            self._human("s7", "2026-08-15T12:00:00.000Z", "capture terminal work in the journal"),
            self._assistant("s7", "2026-08-15T12:00:01.000Z",
                            [{"type": "tool_use", "name": "Edit", "input": {}}]),
        ])
        conn = ensure_db()
        # The journal build has no projects_dir hook, so record explicitly first,
        # then confirm build_day_summary reflects the recorded anchors.
        t.record_terminal_markers(conn, day, summarize=False,
                                  projects_dir=self.projects.parent)
        summary = build_day_summary(conn, day)
        self.assertGreaterEqual(summary["terminal_session_count"], 1)
        self.assertIn("terminal session", summary["narrative"].lower())

    def test_capsule_judgment_sees_terminal_work(self) -> None:
        # The day's JUDGMENT (theme/status/decisions) must weigh terminal work,
        # not just captures and commits — that was the whole point.
        import file_memory_journal as journal
        import file_memory_providers as providers
        import datetime as dt
        captured = {}
        original = providers.complete_text
        providers.complete_text = lambda prompt, **kw: (captured.setdefault("prompt", prompt), ('{"theme":"t"}', "local"))[1]
        try:
            journal._capsule_ai(
                dt.date(2026, 8, 15), rows=[], learned=[], git_activity=[],
                terminal_sessions=[{"time": "14:00", "project": "list",
                                    "summary": "wired terminal capture into the journal"}],
            )
        finally:
            providers.complete_text = original
        self.assertIn("TERMINAL SESSIONS TODAY", captured["prompt"])
        self.assertIn("wired terminal capture into the journal", captured["prompt"])

    def test_markdown_renders_terminal_section(self) -> None:
        import file_memory_journal as journal
        import datetime as dt
        md = journal.compose_markdown(
            dt.date(2026, 8, 15), rows=[], capsule={}, learned=[], conversations=0,
            git_activity=[], terminal_sessions=[
                {"time": "09:30", "project": "list", "tool_uses": 12,
                 "summary": "investigated the AI model regression"}],
        )
        self.assertIn("TERMINAL", md)
        self.assertIn("investigated the AI model regression", md)
        self.assertIn("12 tool actions", md)
        # A pure-terminal day must NOT collapse to the empty-day message.
        self.assertNotIn("No files were created", md)

    def test_pure_terminal_day_still_judged(self) -> None:
        # No captures, no commits — only terminal work. write_journal must still
        # produce a capsule (gate fix) and a non-empty page.
        import file_memory_journal as journal
        import datetime as dt
        day = dt.date(2026, 8, 15)
        self._write_session("only", [
            self._human("only", "2026-08-15T11:00:00.000Z", "spent the whole day in the terminal"),
            self._assistant("only", "2026-08-15T11:00:01.000Z", [{"type": "text", "text": "ok"}]),
        ])
        calls = {}
        original = journal._capsule_ai
        def _fake_capsule(*a, **k):
            calls["hit"] = True
            return {"theme": "Terminal day"}
        journal._capsule_ai = _fake_capsule
        try:
            path, _entry = journal.write_journal(ensure_db(), day, use_ai=True)
        finally:
            journal._capsule_ai = original
        self.assertTrue(calls.get("hit"), "capsule judgment skipped on a pure-terminal day")
        text = path.read_text()
        self.assertIn("TERMINAL", text)
        self.assertNotIn("No files were created", text)

    def test_summary_cache_prune(self) -> None:
        import file_memory_terminal as t
        old = (__import__("datetime").datetime.now()
               - __import__("datetime").timedelta(days=200)).isoformat()
        fresh = __import__("datetime").datetime.now().isoformat()
        t._save_cache({
            "old-sid": {"content_hash": "a", "summary": "x", "updated": old},
            "new-sid": {"content_hash": "b", "summary": "y", "updated": fresh},
        })
        removed = t.prune_summary_cache(retention_days=90)
        self.assertEqual(removed, 1)
        cache = t._load_cache()
        self.assertIn("new-sid", cache)
        self.assertNotIn("old-sid", cache)

    def test_scheduler_plist_shape(self) -> None:
        import file_memory_terminal as t
        plist = t._terminal_agent_plist(interval=3600, days=2)
        self.assertEqual(plist["Label"], "com.list.terminal-scan")
        # Periodic (StartInterval), not a resident daemon (no KeepAlive).
        self.assertEqual(plist["StartInterval"], 3600)
        self.assertNotIn("KeepAlive", plist)
        args = plist["ProgramArguments"]
        self.assertIn("terminal-scan", args)
        self.assertIn("activity", args)
        self.assertEqual(args[0], "/usr/bin/python3")
        self.assertTrue(args[1].endswith("file_memory.py"))


if __name__ == "__main__":
    unittest.main()
