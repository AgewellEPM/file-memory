import argparse
import contextlib
import io
import json
import types
import unittest
from unittest.mock import Mock, patch

import file_memory_cli
# ``ensure_db`` moved with the handlers into the commands leaf when
# file_memory_cli was split; patch the name the handler actually resolves.
import file_memory_cli_commands


class TerminalObservationsCLIContractTests(unittest.TestCase):
    project = "/fixture/project"
    enrollment = "11111111-2222-4333-8444-555555555555"

    def backend(self, result=None, error=None):
        module = types.ModuleType("file_memory_terminal_observations")
        for name in ("register_terminal", "heartbeat_terminal", "revoke_terminal", "terminal_observation_status"):
            setattr(module, name, Mock(return_value=result, side_effect=error))
        return module

    def invoke(self, arguments, backend):
        output = io.StringIO()
        with patch.dict("sys.modules", {"file_memory_terminal_observations": backend}), \
                patch("sys.argv", ["file_memory.py", "terminal-observation"] + arguments), \
                patch.object(file_memory_cli, "_configure_base_dir_if_missing") as configure, \
                patch.object(file_memory_cli_commands, "ensure_db") as database, \
                contextlib.redirect_stdout(output):
            try:
                file_memory_cli.main()
            finally:
                configure.assert_not_called()
                database.assert_not_called()
        return output.getvalue()

    def registration(self, provider="shell"):
        return ["register", "--project", self.project, "--provider", provider,
                "--session-id", self.enrollment, "--privacy", "metadata"]

    def test_registration_forces_verified_parent_and_explicit_metadata(self):
        result = {"schema_version": 1, "state": "enrolled", "summary": "Metadata enrolled"}
        for provider in ("shell", "claude-code", "kist"):
            with self.subTest(provider=provider):
                backend = self.backend(result=result)
                output = self.invoke(self.registration(provider) + ["--json"], backend)
                backend.register_terminal.assert_called_once_with(
                    self.project, provider=provider, session_id=self.enrollment,
                    privacy="metadata", ttl_seconds=900, producer="parent")
                backend.heartbeat_terminal.assert_not_called()
                backend.terminal_observation_status.assert_not_called()
                backend.revoke_terminal.assert_not_called()
                self.assertEqual(json.loads(output), result)
                self.assertEqual(len(output.splitlines()), 1)

    def test_explicit_ttl_reaches_backend_without_cli_inventing_authority(self):
        backend = self.backend(result={"state": "enrolled"})
        self.invoke(self.registration() + ["--ttl-seconds", "120", "--json"], backend)
        self.assertEqual(backend.register_terminal.call_args.kwargs["ttl_seconds"], 120)
        self.assertEqual(backend.register_terminal.call_args.kwargs["producer"], "parent")

    def test_until_exit_explicitly_selects_output_lifetime_without_a_fixed_ttl(self):
        backend = self.backend(result={"state": "pending_heartbeat", "expires_at": None,
            "lifetime_mode": "until_exit", "lifetime": {"schema_version": 1, "mode": "producer_session"}})
        arguments = self.registration()
        arguments[arguments.index("--privacy") + 1] = "redacted-output"
        output = self.invoke(arguments + ["--until-exit", "--json"], backend)
        backend.register_terminal.assert_called_once_with(
            self.project, provider="shell", session_id=self.enrollment, privacy="redacted-output",
            producer="parent", until_exit=True, ttl_seconds=None)
        self.assertEqual(json.loads(output)["lifetime_mode"], "until_exit")
        backend.heartbeat_terminal.assert_not_called()

    def test_until_exit_refuses_metadata_before_backend_enrollment(self):
        backend = self.backend(result={"state": "unexpected"})
        with self.assertRaisesRegex(SystemExit, "requires explicit --privacy redacted-output"):
            self.invoke(self.registration() + ["--until-exit", "--json"], backend)
        backend.register_terminal.assert_not_called()

    def test_lifetime_modes_are_mutually_exclusive_and_cannot_upgrade_existing_grants(self):
        output = self.registration()
        output[output.index("--privacy") + 1] = "redacted-output"
        self.assert_parser_refuses([
            output + ["--until-exit", "--ttl-seconds", "120"],
            output + ["--ttl-seconds", "900", "--until-exit"],
            ["heartbeat", "--enrollment-id", self.enrollment, "--until-exit"],
            ["revoke", "--enrollment-id", self.enrollment, "--until-exit"],
            ["status", "--project", self.project, "--until-exit"],
            ["publish", "--enrollment-id", self.enrollment, "--until-exit"],
        ])

    def test_heartbeat_cannot_change_the_producer_or_session(self):
        result = {"state": "observed", "enrollment_id": self.enrollment}
        backend = self.backend(result=result)
        self.assertEqual(json.loads(self.invoke(
            ["heartbeat", "--enrollment-id", self.enrollment, "--json"], backend)), result)
        backend.heartbeat_terminal.assert_called_once_with(self.enrollment, producer="parent")
        backend.register_terminal.assert_not_called()
        backend.terminal_observation_status.assert_not_called()
        backend.revoke_terminal.assert_not_called()

    def test_status_only_reads_requested_project(self):
        result = {"schema_version": 1, "state": "no_enrollments", "terminals": []}
        backend = self.backend(result=result)
        self.assertEqual(json.loads(self.invoke(
            ["status", "--project", self.project, "--json"], backend)), result)
        backend.terminal_observation_status.assert_called_once_with(self.project)
        backend.register_terminal.assert_not_called()
        backend.heartbeat_terminal.assert_not_called()
        backend.revoke_terminal.assert_not_called()

    def test_revoke_only_targets_enrollment_id(self):
        result = {"state": "revoked", "enrollment_id": self.enrollment}
        backend = self.backend(result=result)
        self.assertEqual(json.loads(self.invoke(
            ["revoke", "--enrollment-id", self.enrollment, "--json"], backend)), result)
        backend.revoke_terminal.assert_called_once_with(self.enrollment)
        backend.register_terminal.assert_not_called()
        backend.heartbeat_terminal.assert_not_called()
        backend.terminal_observation_status.assert_not_called()

    def test_text_output_uses_backend_summary_without_expanding_observed_metadata(self):
        backend = self.backend(result={"state": "observed", "summary": "Metadata observation only",
                                       "private_fixture_field": "not-for-text-output"})
        output = self.invoke(["status", "--project", self.project], backend)
        self.assertEqual(output, "Metadata observation only\n")

    def test_text_output_falls_back_to_observation_state(self):
        backend = self.backend(result={"state": "revoked"})
        output = self.invoke(["revoke", "--enrollment-id", self.enrollment], backend)
        self.assertEqual(output, "Terminal observation: revoked\n")

    def test_backend_validation_is_a_clean_cli_error_without_json_success(self):
        for arguments in (self.registration() + ["--json"],
                          ["heartbeat", "--enrollment-id", self.enrollment, "--json"],
                          ["status", "--project", self.project, "--json"],
                          ["revoke", "--enrollment-id", self.enrollment, "--json"]):
            with self.subTest(arguments=arguments):
                backend = self.backend(error=ValueError("fixture validation refusal"))
                with self.assertRaisesRegex(SystemExit, "fixture validation refusal"):
                    self.invoke(arguments, backend)

    def test_required_action_and_explicit_registration_fields(self):
        required = ("--project", "--provider", "--session-id", "--privacy")
        invalid = [[], ["status"], ["heartbeat"], ["revoke"], ["start"]]
        for flag in required:
            arguments = self.registration()
            index = arguments.index(flag)
            del arguments[index:index + 2]
            invalid.append(arguments)
        self.assert_parser_refuses(invalid)

    def test_arbitrary_process_content_and_storage_options_are_unavailable(self):
        invalid = []
        for flag, value in (("--pid", "123"), ("--producer", "self"), ("--executable", "/fixture/bin"),
                            ("--path", "/fixture/transcript"), ("--transcript", "fixture"),
                            ("--home", "/fixture/home"), ("--privacy", "transcript")):
            arguments = self.registration()
            if flag == "--privacy":
                arguments[arguments.index(flag) + 1] = value
            else:
                arguments.extend([flag, value])
            invalid.append(arguments)
        invalid.extend([
            ["heartbeat", "--enrollment-id", self.enrollment, "--provider", "shell"],
            ["heartbeat", "--enrollment-id", self.enrollment, "--session-id", self.enrollment],
            ["status", "--project", self.project, "--capture"],
            ["revoke", "--enrollment-id", self.enrollment, "--pid", "123"],
            self.registration("unrecognized-provider"),
            self.registration() + ["--ttl-seconds", "not-an-integer"],
        ])
        self.assert_parser_refuses(invalid)

    def assert_parser_refuses(self, cases):
        for arguments in cases:
            with self.subTest(arguments=arguments), contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises((SystemExit, argparse.ArgumentError)):
                    file_memory_cli.build_parser().parse_args(["terminal-observation"] + arguments)
