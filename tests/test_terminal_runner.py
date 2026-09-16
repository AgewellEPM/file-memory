"""Disposable, model-free PTY fixtures; all publication is an injected fake."""
import fcntl
import json
import os
from pathlib import Path
import signal
import sys
import tempfile
import termios
import threading
import time
import unittest
from unittest.mock import patch
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import file_memory_terminal_runner as runner


class FakeBackend:
    def __init__(self):
        self.identity, self.stream = str(uuid.uuid4()), str(uuid.uuid4())
        self.events = []
        self.beats = 0
        self.revoked = 0
        self.registrations = 0
        self.fail = False
        self.fail_revoke = False
        self.on_event = None

    def register(self, project, **kwargs):
        self.registrations += 1
        self.project, self.arguments = project, kwargs
        self.registration = {"enrollment_id": self.identity, "stream_id": self.stream, "next_sequence": 1,
                             "privacy": "redacted-output"}
        if kwargs.get("until_exit"):
            self.registration.update(lifetime={"schema_version": 1, "mode": "producer_session"},
                                     lifetime_mode="until_exit", expires_at=None)
        return dict(self.registration)

    def heartbeat(self, identity, **kwargs):
        if self.fail:
            raise ValueError("fixture revocation")
        self.beats += 1
        return dict(self.registration, live=True)

    def publish(self, identity, event, **kwargs):
        if self.fail:
            raise ValueError("fixture revocation")
        if identity != self.identity or event["stream_id"] != self.stream:
            raise AssertionError("Wrong fixture producer")
        if event["sequence"] != len(self.events) + 1:
            raise AssertionError("Non-advancing fixture stream")
        self.events.append(dict(event))
        if self.on_event:
            self.on_event(event)
        return {"stored": True, "accepted": False, "stream_id": self.stream,
                "sequence": event["sequence"], "next_sequence": event["sequence"] + 1}

    def revoke(self, identity, **kwargs):
        self.revoked += 1
        if self.fail_revoke:
            raise ValueError("fixture revoke unavailable")
        return dict(self.registration, schema_version=1, state="revoked", live=False)


class OutputFramingTests(unittest.TestCase):
    def setUp(self):
        self.events, self.gaps = [], []
        self.lines = runner._OutputLines(lambda kind, text: self.events.append((kind, text)), self.gaps.append)

    def test_token_fragments_form_one_line_before_secret_redaction(self):
        for part in (b"api_", b"key=", b"sk-fixture-secret-1234567890", b"\r\n"):
            self.lines.feed(part)
        self.assertEqual(len(self.events), 1)
        self.assertNotIn("sk-fixture-secret-1234567890", self.events[0][1])
        self.assertFalse(self.gaps)

    def test_private_key_state_survives_oversized_and_dropped_lines(self):
        self.lines.feed(b"x" * 5000 + b"-----BEGIN PRIVATE KEY-----\n")
        self.lines.feed(b"PRIVATE-BODY\n")
        self.lines.feed(b"-----END PRIVATE KEY-----\npublic\n")
        self.assertEqual(self.gaps, ["oversized output line"])
        self.assertNotIn("PRIVATE-BODY", json.dumps(self.events))
        self.assertEqual(self.events[-1], ("output", "public"))

    def test_controls_cannot_split_a_secret_label_and_osc_is_not_published(self):
        self.lines.feed(b"\x1b]0;HIDDEN TITLE\x07api_\x1b[31mkey=fixture-secret-value\n")
        self.assertNotIn("HIDDEN TITLE", json.dumps(self.events))
        self.assertNotIn("fixture-secret-value", json.dumps(self.events))
        self.assertNotIn("\\u001b", json.dumps(self.events))

    def test_incomplete_and_oversized_output_are_dropped_not_truncated(self):
        self.lines.feed(b"a" * 4097 + b"\n")
        self.lines.feed(b"unfinished\xe2")
        self.lines.finish()
        self.assertFalse(self.events)
        self.assertEqual(self.gaps, ["oversized output line", "incomplete output line"])

    def test_control_string_payloads_never_become_observed_text(self):
        self.lines.feed(b"\x1bPDCS-SECRET\x07STILL-SECRET\x1b\\visible\n")
        self.lines.feed("\x9dOSC-SECRET\x9cpublic\n".encode("utf-8"))
        self.assertEqual(self.events, [("output", "visible"), ("output", "public")])

    def test_utf8_limit_counts_bytes_and_preserves_complete_unicode(self):
        self.lines.feed(("\u2603" * 1365 + "\n").encode("utf-8"))
        self.lines.feed(("\u2603" * 1366 + "\n").encode("utf-8"))
        self.assertEqual(len(self.events), 1)
        self.assertEqual(len(self.events[0][1].encode("utf-8")), 4095)
        self.assertEqual(len(self.gaps), 1)


class PublisherTests(unittest.TestCase):
    def make(self, *, until_exit=False, **kwargs):
        backend = FakeBackend()
        registration = backend.register(Path("/fixture"), until_exit=until_exit)
        publisher = runner._Publisher(backend, registration, home="/unused-fixture-home", until_exit=until_exit,
                                      ttl_seconds=None if until_exit else 900,
                                      interval=0.03, **kwargs)
        return backend, publisher

    def test_bounded_queue_explicit_gap_and_exact_advancing_sequence(self):
        backend, publisher = self.make(capacity=2)
        for index in range(10):
            publisher.offer("output", "line %d" % index)
        publisher.start()
        self.assertTrue(publisher.close())
        self.assertEqual(publisher.dropped, 8)
        self.assertEqual([x["sequence"] for x in backend.events], [1, 2, 3])
        self.assertIn("8", backend.events[0]["text"])
        self.assertEqual(backend.revoked, 1)
        self.assertTrue(publisher.revocation_verified)

    def test_until_exit_publisher_has_no_absolute_timer_or_renewal(self):
        backend, publisher = self.make(until_exit=True)
        self.assertIsNone(publisher.expiry)
        with patch.object(runner.time, "monotonic", return_value=72 * 3600):
            publisher._publish("output", "same explicitly enrolled session")
        publisher.start()
        self.assertTrue(publisher.close())
        self.assertEqual(backend.registrations, 1)
        self.assertEqual(backend.revoked, 1)
        self.assertTrue(publisher.revocation_verified)

    def test_stopped_publisher_does_not_claim_failed_or_wrong_grant_revocation(self):
        for failure in ("exception", "wrong_id", "missing_receipt"):
            with self.subTest(failure=failure):
                backend, publisher = self.make(until_exit=True)
                if failure == "exception":
                    backend.fail_revoke = True
                elif failure == "wrong_id":
                    backend.revoke = lambda *args, **kwargs: dict(backend.registration, schema_version=1,
                        enrollment_id=str(uuid.uuid4()), state="revoked", live=False)
                else:
                    backend.revoke = lambda *args, **kwargs: None
                publisher.start()
                self.assertTrue(publisher.close())
                self.assertFalse(publisher.revocation_verified)

    def test_unfinished_publisher_reports_no_verified_closure(self):
        backend, publisher = self.make(until_exit=True)
        entered, release = threading.Event(), threading.Event()
        original = backend.heartbeat

        def blocked(*args, **kwargs):
            entered.set()
            release.wait(1)
            return original(*args, **kwargs)

        backend.heartbeat = blocked
        publisher.start()
        try:
            self.assertTrue(entered.wait(1))
            self.assertFalse(publisher.close(timeout=0.01))
            self.assertFalse(publisher.revocation_verified)
            self.assertTrue(publisher.disabled.is_set())
            self.assertNotIn("closure confirmed", publisher.reason)
        finally:
            release.set()
            self.assertTrue(publisher.close())

    def test_failed_heartbeat_and_storage_cannot_claim_session_closure(self):
        backend, publisher = self.make(until_exit=True)
        backend.fail = True
        backend.fail_revoke = True
        publisher.start()
        self.assertTrue(publisher.disabled.wait(1))
        self.assertTrue(publisher.close())
        self.assertFalse(publisher.revocation_verified)
        self.assertEqual(backend.registrations, 1)
        self.assertFalse(backend.events)

    def test_idle_heartbeat_continues_and_revocation_never_reenrolls(self):
        backend, publisher = self.make()
        publisher.start()
        deadline = time.monotonic() + 1
        while backend.beats < 2 and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertGreaterEqual(backend.beats, 2)
        backend.fail = True
        self.assertTrue(publisher.disabled.wait(1))
        publisher.offer("output", "must not publish")
        publisher.close()
        self.assertEqual(backend.registrations, 1)
        self.assertFalse(backend.events)
        self.assertEqual(backend.revoked, 1)

    def test_original_expiry_disables_capture_without_new_registration(self):
        backend, publisher = self.make()
        publisher.expiry = time.monotonic() + 0.07
        publisher.start()
        self.assertTrue(publisher.disabled.wait(1))
        publisher.close()
        self.assertEqual(backend.registrations, 1)
        self.assertEqual(backend.revoked, 1)
        self.assertIn("expiry", publisher.reason)

    def test_wrong_acknowledgement_stops_without_retry(self):
        backend, publisher = self.make()
        original = backend.publish

        def wrong(*args, **kwargs):
            value = original(*args, **kwargs)
            value["next_sequence"] += 1
            return value

        backend.publish = wrong
        publisher.offer("output", "first")
        publisher.offer("output", "second")
        publisher.start()
        self.assertTrue(publisher.disabled.wait(1))
        publisher.close()
        self.assertEqual(len(backend.events), 1)
        self.assertEqual(backend.registrations, 1)


class RelayFailureTests(unittest.TestCase):
    def test_nonblocking_output_backpressure_has_a_deadline(self):
        read_fd, write_fd = os.pipe()
        try:
            fcntl.fcntl(write_fd, fcntl.F_SETFL, os.O_NONBLOCK)
            while True:
                try:
                    os.write(write_fd, b"x" * 4096)
                except BlockingIOError:
                    break
            started = time.monotonic()
            with self.assertRaises(OSError):
                runner._write_all(write_fd, b"tail", timeout=0.08)
            self.assertLess(time.monotonic() - started, 0.5)
        finally:
            os.close(read_fd)
            os.close(write_fd)

    def test_pending_signal_prevents_blocked_relay_write(self):
        with patch.object(runner.os, "write", side_effect=AssertionError("must not write")):
            with self.assertRaises(OSError):
                runner._write_all(1, b"unwritten", interrupted=[signal.SIGTERM])


@unittest.skipUnless(sys.platform == "darwin", "Darwin PTY ownership runtime")
class TerminalRuntimeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="list-terminal-fixture-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.home, self.project = self.root / "home", self.root / "project"
        self.home.mkdir()
        self.project.mkdir()
        self.backend = FakeBackend()
        self.source_home = os.environ.get("HOME")

    def execute(self, source, *, tty_input=False, ttl=None, until_exit=False):
        # These literal Python fixtures do not import a model, provider or app.
        fixture = self.project / "fixed_fixture.py"
        fixture.write_text(source)
        if tty_input:
            upstream_master, input_fd = os.openpty()
            write_fd = upstream_master
            before = termios.tcgetattr(input_fd)
        else:
            input_fd, write_fd = os.pipe()
            before = None
        output = tempfile.TemporaryFile(dir=self.root)
        self.input_write = write_fd
        old_handlers = {sig: signal.getsignal(sig) for sig in
                        (signal.SIGINT, signal.SIGTERM, signal.SIGHUP, signal.SIGQUIT, signal.SIGWINCH)}
        try:
            result = runner._run_terminal([sys.executable, str(fixture)], project_root=self.project,
                                          provider="shell", session_id="fixture-session",
                                          privacy="redacted-output", home=self.home, ttl_seconds=ttl, until_exit=until_exit,
                                          input_fd=input_fd, output_fd=output.fileno(), backend=self.backend,
                                          heartbeat_interval=0.04)
            if before is not None:
                self.assertEqual(termios.tcgetattr(input_fd), before)
            for sig, handler in old_handlers.items():
                self.assertEqual(signal.getsignal(sig), handler)
            output.seek(0)
            data = output.read()
        finally:
            os.close(input_fd)
            os.close(write_fd)
            output.close()
        self.assertEqual(os.environ.get("HOME"), self.source_home)
        self.assertEqual(self.backend.arguments["home"], self.home)
        self.assertEqual(self.backend.arguments["producer"], "self")
        self.assertEqual(self.backend.registrations, 1)
        return result, data

    def test_real_pty_preserves_tty_output_and_exit_code(self):
        result, output = self.execute("import os,sys\nassert all(os.isatty(i) for i in (0,1,2))\n"
                                      "print('PTY-READY', flush=True)\nprint('ERROR-LANE', file=sys.stderr, flush=True)\n"
                                      "sys.exit(7)\n", tty_input=True)
        self.assertEqual(result.exit_code, 7, result)
        self.assertTrue(result.cleanup_verified, result)
        self.assertTrue(result.publisher_stopped, result)
        self.assertTrue(result.enrollment_revoked, result)
        self.assertIn(b"PTY-READY\r\n", output)
        self.assertIn(b"ERROR-LANE\r\n", output)
        self.assertIn("PTY-READY", json.dumps(self.backend.events))

    def test_input_is_forwarded_without_entering_publication_stream(self):
        def on_event(event):
            if event["text"] == "READY-FOR-INPUT":
                os.write(self.input_write, b"fixture-private-input\n")
        self.backend.on_event = on_event
        result, output = self.execute("import os,sys,termios\n"
                                      "mode=termios.tcgetattr(0);mode[3]&=~termios.ECHO;termios.tcsetattr(0,termios.TCSANOW,mode)\n"
                                      "print('READY-FOR-INPUT',flush=True)\n"
                                      "assert sys.stdin.readline()=='fixture-private-input\\n'\n"
                                      "print('INPUT-RECEIVED',flush=True)\n")
        self.assertEqual(result.exit_code, 0, result)
        self.assertTrue(result.cleanup_verified)
        self.assertIn(b"INPUT-RECEIVED", output)
        self.assertNotIn("fixture-private-input", json.dumps(self.backend.events))

    def test_revocation_disables_observation_but_manual_child_finishes(self):
        def on_event(event):
            if event["text"] == "BEFORE-REVOCATION":
                self.backend.fail = True
        self.backend.on_event = on_event
        result, output = self.execute("import time\nprint('BEFORE-REVOCATION',flush=True)\ntime.sleep(.2)\n"
                                      "print('AFTER-REVOCATION',flush=True)\n")
        self.assertEqual(result.exit_code, 0, result)
        self.assertFalse(result.observation_enabled)
        self.assertTrue(result.cleanup_verified)
        self.assertIn(b"AFTER-REVOCATION", output)
        self.assertNotIn("AFTER-REVOCATION", json.dumps(self.backend.events))

    def test_signal_stops_owned_child_and_restores_terminal_and_handlers(self):
        def on_event(event):
            if event["text"] == "READY-FOR-SIGNAL":
                os.kill(os.getpid(), signal.SIGTERM)
        self.backend.on_event = on_event
        result, output = self.execute("import time\nprint('READY-FOR-SIGNAL',flush=True)\ntime.sleep(10)\n",
                                      tty_input=True)
        self.assertEqual(result.exit_code, 128 + signal.SIGTERM, result)
        self.assertTrue(result.cleanup_verified, result)

    def test_original_group_descendant_cannot_hold_wrapper_open(self):
        start = time.monotonic()
        result, output = self.execute("import os,time\nchild=os.fork()\n"
                                      "if child==0:\n time.sleep(10)\n os._exit(0)\n"
                                      "print('GROUP-FIXTURE',flush=True)\nos._exit(0)\n")
        self.assertLess(time.monotonic() - start, 4)
        self.assertTrue(result.cleanup_verified, result)

    def test_capture_expiry_leaves_manual_terminal_available(self):
        result, output = self.execute("import time\nprint('BEFORE-EXPIRY',flush=True)\ntime.sleep(1.2)\n"
                                      "print('AFTER-EXPIRY',flush=True)\n", ttl=1)
        self.assertEqual(result.exit_code, 0, result)
        self.assertFalse(result.observation_enabled)
        self.assertTrue(result.cleanup_verified)
        self.assertIn(b"AFTER-EXPIRY", output)
        self.assertNotIn("AFTER-EXPIRY", json.dumps(self.backend.events))

    def test_until_exit_closes_exact_enrollment_when_owned_child_exits(self):
        result, output = self.execute("print('SESSION-OUTPUT',flush=True)\n", until_exit=True)
        self.assertEqual(result.exit_code, 0, result)
        self.assertTrue(result.cleanup_verified)
        self.assertTrue(result.publisher_stopped)
        self.assertTrue(result.enrollment_revoked)
        self.assertEqual(self.backend.arguments["until_exit"], True)
        self.assertIsNone(self.backend.arguments["ttl_seconds"])
        self.assertEqual(self.backend.registrations, 1)
        self.assertEqual(self.backend.revoked, 1)
        self.assertIn(b"SESSION-OUTPUT", output)

    def test_until_exit_revoke_failure_is_visible_after_child_and_publisher_stop(self):
        self.backend.fail_revoke = True
        result, _ = self.execute("print('SESSION-OUTPUT',flush=True)\n", until_exit=True)
        self.assertTrue(result.cleanup_verified)
        self.assertTrue(result.publisher_stopped)
        self.assertFalse(result.enrollment_revoked)
        self.assertIn("revocation is unconfirmed", result.reason)
        self.assertNotIn("no observation remains", result.reason)

    def test_until_exit_signal_closes_observation_and_owned_process(self):
        def on_event(event):
            if event["text"] == "READY-FOR-SESSION-STOP":
                os.kill(os.getpid(), signal.SIGTERM)
        self.backend.on_event = on_event
        result, _ = self.execute("import time\nprint('READY-FOR-SESSION-STOP',flush=True)\ntime.sleep(10)\n",
                                  until_exit=True, tty_input=True)
        self.assertEqual(result.exit_code, 128 + signal.SIGTERM)
        self.assertTrue(result.cleanup_verified)
        self.assertTrue(result.publisher_stopped)
        self.assertTrue(result.enrollment_revoked)
        self.assertEqual(self.backend.registrations, 1)

    def test_until_exit_failed_start_revokes_without_claiming_process_cleanup(self):
        with patch.object(runner._OwnedChild, "__init__", side_effect=ValueError("fixture unavailable ABI")), \
                patch.object(runner.pty, "fork", side_effect=AssertionError("must not launch")):
            result, _ = self.execute("raise AssertionError('fixture must not execute')\n", until_exit=True)
        self.assertFalse(result.cleanup_verified)
        self.assertTrue(result.publisher_stopped)
        self.assertTrue(result.enrollment_revoked)
        self.assertNotEqual(result.exit_code, 0)
        self.assertEqual(self.backend.revoked, 1)

    def test_until_exit_and_fixed_lifetime_conflict_before_any_enrollment(self):
        with patch.object(runner.pty, "fork", side_effect=AssertionError("must not launch")):
            with self.assertRaises(ValueError):
                runner._run_terminal(["/usr/bin/true"], project_root=self.project, provider="shell",
                                     session_id="fixture", privacy="redacted-output", until_exit=True,
                                     ttl_seconds=900, backend=self.backend)
        self.assertEqual(self.backend.registrations, 0)

    def test_until_exit_requires_matching_session_lifetime_ack_before_child_launch(self):
        original = self.backend.register

        def mismatched(*args, **kwargs):
            value = original(*args, **kwargs)
            value["lifetime"]["schema_version"] = True
            return value

        self.backend.register = mismatched
        with patch.object(runner.pty, "fork", side_effect=AssertionError("must not launch")):
            with self.assertRaises(ValueError):
                runner._run_terminal(["/usr/bin/true"], project_root=self.project, provider="shell",
                                     session_id="fixture", privacy="redacted-output", until_exit=True,
                                     backend=self.backend)
        self.assertEqual(self.backend.revoked, 1)

    def test_missing_explicit_privacy_never_enrolls_or_forks(self):
        with patch.object(runner.pty, "fork", side_effect=AssertionError("must not launch")):
            with self.assertRaises(ValueError):
                runner._run_terminal(["/usr/bin/true"], project_root=self.project, provider="shell",
                                     session_id="fixture", privacy="metadata", backend=self.backend)
        self.assertEqual(self.backend.registrations, 0)

    def test_malformed_registration_closes_exact_grant_without_a_child(self):
        original = self.backend.register

        def malformed(*args, **kwargs):
            value = original(*args, **kwargs)
            value["next_sequence"] = 2
            return value

        self.backend.register = malformed
        with patch.object(runner.pty, "fork", side_effect=AssertionError("must not launch")):
            with self.assertRaises(ValueError):
                runner._run_terminal(["/usr/bin/true"], project_root=self.project, provider="shell",
                                     session_id="fixture", privacy="redacted-output", home=self.home,
                                     backend=self.backend)
        self.assertEqual(self.backend.revoked, 1)

    def test_ownership_setup_failure_does_not_launch_a_child(self):
        with patch.object(runner._OwnedChild, "__init__", side_effect=ValueError("fixture unavailable ABI")), \
                patch.object(runner.pty, "fork", side_effect=AssertionError("must not launch")):
            result, _ = self.execute("raise AssertionError('fixture must not execute')\n")
        self.assertFalse(result.cleanup_verified)
        self.assertNotEqual(result.exit_code, 0)
        self.assertEqual(self.backend.revoked, 1)


if __name__ == "__main__":
    unittest.main()
