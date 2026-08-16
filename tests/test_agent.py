#!/usr/bin/env python3
"""LaunchAgent installer: plist generation; no live launchd calls."""

from __future__ import annotations

import argparse
import plistlib
import sys
import unittest
from unittest import mock
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_DIR))

from _helpers import BaseDirTestCase  # noqa: E402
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

if __name__ == "__main__":
    unittest.main()
