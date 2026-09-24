import contextlib
import io
import json
import unittest
from unittest.mock import patch

import file_memory_cli
# ``ensure_db`` moved with the handlers into the commands leaf when
# file_memory_cli was split; the facade still re-exports it, but patching the
# name the handler actually resolves means patching it here.
import file_memory_cli_commands


class AutopilotCLIContractTests(unittest.TestCase):
    def test_status_does_not_initialize_catalog_or_configure_storage(self):
        snapshot = {"schema_version": 1, "project_root": "/test/project", "summary": "Observing"}
        output = io.StringIO()
        with patch("sys.argv", ["file_memory.py", "autopilot", "status", "--project", "/test/project", "--json"]), \
                patch("file_memory_autopilot.autopilot_status", return_value=snapshot) as status, \
                patch.object(file_memory_cli, "_configure_base_dir_if_missing") as configure, \
                patch.object(file_memory_cli_commands, "ensure_db") as database, \
                contextlib.redirect_stdout(output):
            file_memory_cli.main()
        status.assert_called_once_with("/test/project")
        configure.assert_not_called()
        database.assert_not_called()
        self.assertEqual(json.loads(output.getvalue()), snapshot)

    def test_status_has_no_execution_action_and_requires_project(self):
        for arguments in (["autopilot", "start", "--project", "/test/project"],
                          ["autopilot", "status"]):
            with self.subTest(arguments=arguments), contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises((SystemExit, __import__("argparse").ArgumentError)):
                    file_memory_cli.build_parser().parse_args(arguments)

    def test_global_worker_status_bypasses_project_and_catalog(self):
        snapshot = {"schema_version": 1, "kind": "list-worker-observation", "state": "idle",
                    "summary": "Idle — recovery review required.", "attention_required": True,
                    "recovery_review": {"schema_version": 1, "state": "runtime_reported",
                        "unresolved_actions": 1, "omitted_actions": 0, "accepted": False,
                        "actions": [{"action_id": "fixture", "marker_state": "consumed"}],
                        "limitations": ["This review does not clear outcomes."], "next_steps": ["Inspect evidence."]}}
        output = io.StringIO()
        with patch("sys.argv", ["file_memory.py", "autopilot", "worker-status", "--json"]), \
                patch("file_memory_worker_observation.worker_observation_status", return_value=snapshot) as status, \
                patch("file_memory_autopilot.autopilot_status", side_effect=AssertionError("No project request")), \
                patch.object(file_memory_cli, "_configure_base_dir_if_missing") as configure, \
                patch.object(file_memory_cli_commands, "ensure_db") as database, contextlib.redirect_stdout(output):
            file_memory_cli.main()
        status.assert_called_once_with()
        configure.assert_not_called()
        database.assert_not_called()
        self.assertEqual(json.loads(output.getvalue()), snapshot)

    def test_global_worker_text_keeps_recovery_visible(self):
        snapshot = {"summary": "Idle — recovery review required.", "sources": [], "current_work": [],
                    "next_actions": [], "blockers": ["One unresolved outcome requires review."]}
        output = io.StringIO()
        with patch("sys.argv", ["file_memory.py", "autopilot", "worker-status"]), \
                patch("file_memory_worker_observation.worker_observation_status", return_value=snapshot), \
                contextlib.redirect_stdout(output):
            file_memory_cli.main()
        self.assertIn("Idle — recovery review required.", output.getvalue())
        self.assertIn("Needs attention: One unresolved outcome", output.getvalue())
        self.assertNotIn("Project:", output.getvalue())

    def test_global_worker_route_accepts_no_project_or_action_options(self):
        for options in (["--project", "/unavailable/project"], ["--start"], ["--ai"], ["--reconcile"]):
            with self.subTest(options=options), contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises((SystemExit, __import__("argparse").ArgumentError)):
                    file_memory_cli.build_parser().parse_args(["autopilot", "worker-status"] + options)
