import contextlib
import io
import json
import tempfile
import types
import unittest
from unittest.mock import Mock, patch

import file_memory_cli as cli
# ``ensure_db`` moved with the handlers into the commands leaf when
# file_memory_cli was split; patch the name the handler actually resolves.
import file_memory_cli_commands


class TerminalActivityCLITests(unittest.TestCase):
    enrollment = "11111111-2222-4333-8444-555555555555"
    event = {"schema_version": 1, "stream_id": "11111111-2222-4333-8444-666666666666",
             "sequence": 1, "observed_at": "2026-09-09T12:00:00Z", "kind": "output",
             "text": "Fixture output"}

    def invoke(self, data, *, error=None):
        activity = types.ModuleType("file_memory_terminal_activity")
        activity.publish_terminal_activity = Mock(return_value={"state": "published", "accepted": False},
                                                   side_effect=error)
        output = io.StringIO()
        with tempfile.TemporaryFile() as stdin:
            stdin.write(data)
            stdin.seek(0)
            with patch.dict("sys.modules", {"file_memory_terminal_activity": activity}), \
                    patch("sys.argv", ["file_memory.py", "terminal-observation", "publish",
                                       "--enrollment-id", self.enrollment, "--json"]), \
                    patch.object(cli.sys, "stdin", stdin), \
                    patch.object(cli, "_configure_base_dir_if_missing") as configure, \
                    patch.object(file_memory_cli_commands, "ensure_db") as database, contextlib.redirect_stdout(output):
                try:
                    cli.main()
                finally:
                    configure.assert_not_called()
                    database.assert_not_called()
        return activity.publish_terminal_activity, output.getvalue()

    def test_publication_is_stdin_only_and_always_verifies_parent(self):
        publish, output = self.invoke(json.dumps(self.event).encode())
        publish.assert_called_once_with(self.enrollment, self.event, producer="parent")
        self.assertEqual(json.loads(output), {"state": "published", "accepted": False})
        self.assertNotIn("Fixture output", output)

    def test_rejects_oversize_invalid_utf8_duplicate_fields_and_non_object(self):
        cases = [b" " * 32769, b'{"text":"\xff"}', b'{"sequence":1,"sequence":2}',
                 b'{} {}', b'[]', b'{"value":NaN}', b'{"value":Infinity}',
                 b'[' * 1500 + b']' * 1500]
        for data in cases:
            with self.subTest(length=len(data)), self.assertRaises(SystemExit):
                self.invoke(data)

    def test_exact_byte_bound_is_accepted_as_json_not_character_count(self):
        data = json.dumps(self.event).encode()
        publish, _ = self.invoke(data + b" " * (32768 - len(data)))
        publish.assert_called_once()
        with self.assertRaises(SystemExit):
            self.invoke(json.dumps(dict(self.event, text="\u00e9" * 18000), ensure_ascii=False).encode())

    def test_no_unredacted_payload_in_parse_error(self):
        with self.assertRaises(SystemExit) as error:
            self.invoke(b'{"secret_fixture":"do-not-print-this", broken}')
        self.assertNotIn("do-not-print-this", str(error.exception))

    def test_backend_refusal_becomes_failure_not_success_json(self):
        with self.assertRaisesRegex(SystemExit, "fixture publication refused"):
            self.invoke(json.dumps(self.event).encode(), error=ValueError("fixture publication refused"))

    def test_stdin_deadline_refuses_without_waiting_indefinitely(self):
        with tempfile.TemporaryFile() as stdin, patch.object(cli.sys, "stdin", stdin), \
                patch("select.select", return_value=([], [], [])), \
                self.assertRaisesRegex(ValueError, "five seconds"):
            cli._read_terminal_publication()

    def test_publication_has_no_pid_producer_text_or_path_override(self):
        for option in ("--pid", "--producer", "--text", "--path", "--home", "--project"):
            with self.subTest(option=option), contextlib.redirect_stderr(io.StringIO()), \
                    self.assertRaises(SystemExit):
                cli.build_parser().parse_args(["terminal-observation", "publish", "--enrollment-id",
                                               self.enrollment, option, "fixture"])

    def test_run_forwards_argv_exactly_and_keeps_pty_stdout_clean(self):
        runner = types.ModuleType("file_memory_terminal_runner")
        runner.run_terminal = Mock(return_value=types.SimpleNamespace(exit_code=7, reason="fixture ended"))
        arguments = ["run", "--project", "/fixture/project", "--provider", "kist", "--session-id", "fixture",
                     "--privacy", "redacted-output", "--ttl-seconds", "120", "--", "/fixture/kist",
                     "a space", "$(literal)", "--flag"]
        with patch.dict("sys.modules", {"file_memory_terminal_runner": runner}), \
                patch("sys.argv", ["file_memory.py", "terminal-observation"] + arguments), \
                patch.object(cli, "_configure_base_dir_if_missing") as configure, \
                patch.object(file_memory_cli_commands, "ensure_db") as database, \
                contextlib.redirect_stdout(io.StringIO()) as stdout, \
                contextlib.redirect_stderr(io.StringIO()) as stderr, self.assertRaises(SystemExit) as result:
            cli.main()
        self.assertEqual(result.exception.code, 7)
        runner.run_terminal.assert_called_once_with(
            ["/fixture/kist", "a space", "$(literal)", "--flag"], project_root="/fixture/project",
            provider="kist", session_id="fixture", privacy="redacted-output", ttl_seconds=120)
        configure.assert_not_called()
        database.assert_not_called()
        self.assertEqual(stdout.getvalue(), "")
        self.assertIn("fixture ended", stderr.getvalue())

    def test_run_requires_delimiter_and_command_before_any_child_launch(self):
        runner = types.ModuleType("file_memory_terminal_runner")
        runner.run_terminal = Mock()
        base = ["terminal-observation", "run", "--project", "/fixture/project", "--provider", "shell",
                "--session-id", "fixture", "--privacy", "redacted-output"]
        for suffix in ([], ["--"], ["/fixture/command"]):
            args = cli.build_parser().parse_args(base + suffix)
            with patch.dict("sys.modules", {"file_memory_terminal_runner": runner}), \
                    self.assertRaisesRegex(ValueError, "Use --"):
                args.func(args)
        runner.run_terminal.assert_not_called()

    def test_run_until_exit_is_explicit_and_default_fixed_lifetime_is_unchanged(self):
        base = ["terminal-observation", "run", "--project", "/fixture/project", "--provider", "shell",
                "--session-id", "fixture", "--privacy", "redacted-output"]
        for options, expected in (([], {"ttl_seconds": 900}),
                                  (["--until-exit"], {"ttl_seconds": None, "until_exit": True})):
            with self.subTest(options=options):
                runner = types.ModuleType("file_memory_terminal_runner")
                runner.run_terminal = Mock(return_value=types.SimpleNamespace(exit_code=0, reason="fixture ended"))
                args = cli.build_parser().parse_args(base + options + ["--", "/fixture/command", "literal argument"])
                with patch.dict("sys.modules", {"file_memory_terminal_runner": runner}), \
                        contextlib.redirect_stdout(io.StringIO()) as stdout, \
                        contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as result:
                    args.func(args)
                self.assertEqual(result.exception.code, 0)
                self.assertEqual(stdout.getvalue(), "")
                runner.run_terminal.assert_called_once_with(
                    ["/fixture/command", "literal argument"], project_root="/fixture/project",
                    provider="shell", session_id="fixture", privacy="redacted-output", **expected)

    def test_run_lifetime_flags_conflict_before_any_child_launch(self):
        base = ["terminal-observation", "run", "--project", "/fixture/project", "--provider", "shell",
                "--session-id", "fixture", "--privacy", "redacted-output"]
        runner = types.ModuleType("file_memory_terminal_runner")
        runner.run_terminal = Mock()
        for options in (["--until-exit", "--ttl-seconds", "120"], ["--ttl-seconds", "900", "--until-exit"]):
            with self.subTest(options=options), patch.dict("sys.modules", {"file_memory_terminal_runner": runner}), \
                    contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                cli.build_parser().parse_args(base + options + ["--", "/fixture/command"])
        runner.run_terminal.assert_not_called()

    def test_lifetime_like_child_argument_is_forwarded_without_changing_capture_mode(self):
        arguments = ["terminal-observation", "run", "--project", "/fixture/project", "--provider", "shell",
                     "--session-id", "fixture", "--privacy", "redacted-output", "--", "/fixture/command", "--until-exit"]
        runner = types.ModuleType("file_memory_terminal_runner")
        runner.run_terminal = Mock(return_value=types.SimpleNamespace(exit_code=0, reason="fixture ended"))
        with patch.dict("sys.modules", {"file_memory_terminal_runner": runner}), \
                contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            args = cli.build_parser().parse_args(arguments)
            args.func(args)
        runner.run_terminal.assert_called_once_with(["/fixture/command", "--until-exit"], project_root="/fixture/project",
            provider="shell", session_id="fixture", privacy="redacted-output", ttl_seconds=900)


if __name__ == "__main__":
    unittest.main()
