#!/usr/bin/env python3
"""Fail-closed policy checks for the sandboxed Mac App Store backend."""

from __future__ import annotations

import argparse
import io
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

PROJECT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_DIR))

import file_memory_activity as activity  # noqa: E402
import file_memory_cli  # noqa: E402
import file_memory_doctor as doctor  # noqa: E402
import file_memory_providers as providers  # noqa: E402


class TestAppStorePolicy(unittest.TestCase):
    def test_provider_listing_and_resolution_are_local_only(self) -> None:
        with mock.patch.dict(os.environ, {"LIST_APP_STORE": "1"}), \
                mock.patch("file_memory_ai._ollama_list_models", return_value=[]), \
                mock.patch.object(providers, "_ready_cache", (0.0, set())):
            self.assertEqual([row["name"] for row in providers.provider_status()], ["local"])
            self.assertEqual(providers.resolve_chain("grok"), [])

    def test_cli_blocks_background_installers_and_cloud_defaults(self) -> None:
        cases = [
            ["file_memory.py", "agent", "status"],
            ["file_memory.py", "activity", "install-shell"],
            ["file_memory.py", "models", "use", "grok"],
        ]
        for argv in cases:
            with self.subTest(argv=argv), \
                    mock.patch.dict(os.environ, {"LIST_APP_STORE": "1"}), \
                    mock.patch.object(sys, "argv", argv), \
                    self.assertRaises(SystemExit):
                file_memory_cli.main()

    def test_activity_status_does_not_spawn_launchctl(self) -> None:
        with mock.patch.dict(os.environ, {"LIST_APP_STORE": "1"}), \
                mock.patch.object(activity.subprocess, "run") as run:
            status = activity.collector_launch_status()
        run.assert_not_called()
        self.assertEqual(status["state"], "managed_by_app")

    def test_doctor_skips_developer_machine_probes(self) -> None:
        with mock.patch.dict(os.environ, {"LIST_APP_STORE": "1"}), \
                mock.patch.object(doctor, "_check_runtime"), \
                mock.patch.object(doctor, "_check_storage"), \
                mock.patch.object(doctor, "_check_ai"), \
                mock.patch.object(doctor, "_check_folder_access") as folders, \
                mock.patch.object(doctor, "_check_spotlight") as spotlight, \
                mock.patch.object(doctor, "_check_agent") as agent, \
                mock.patch.object(doctor, "_check_tracker") as tracker, \
                mock.patch.object(doctor, "_check_bar") as bar, \
                mock.patch("sys.stdout", io.StringIO()) as stdout:
            doctor.cmd_doctor(argparse.Namespace())
        for probe in (folders, spotlight, agent, tracker, bar):
            probe.assert_not_called()
        self.assertIn("App Store sandbox active", stdout.getvalue())


if __name__ == "__main__":
    unittest.main()
