#!/usr/bin/env python3
"""MCP server speaks real MCP: newline framing, contained errors, pure stdout."""

from __future__ import annotations

import argparse
import io
import json
import os
import subprocess
import sys
import unittest
from datetime import datetime
from unittest import mock
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_DIR))

from _helpers import BaseDirTestCase  # noqa: E402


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

if __name__ == "__main__":
    unittest.main()
