"""An explicitly launched, observed PTY; never discovers or tails terminals.

The input stream is relayed only. Child output may itself echo input, so this is
output observation, not a promise that arbitrary programs never repeat a secret.
Only complete bounded output lines enter LIST's advisory stream. The original
terminal bytes are relayed unchanged, including lines omitted from observation.
"""
from __future__ import annotations

import codecs
import ctypes
from dataclasses import dataclass
from datetime import datetime, timezone
import errno
import fcntl
import os
from pathlib import Path
import pty
import queue
import re
import select
import selectors
import signal
import struct
import sys
import termios
import threading
import time
import tty
import unicodedata


@dataclass(frozen=True)
class TerminalRunResult:
    exit_code: int
    observation_enabled: bool  # Local publication disabled; remote closure is separate.
    published_events: int
    dropped_events: int
    cleanup_verified: bool
    reason: str
    publisher_stopped: bool = False
    enrollment_revoked: bool = False


class _Backend:
    def register(self, project, **kwargs):
        from file_memory_terminal_observations import register_terminal
        return register_terminal(project, **kwargs)

    def publish(self, identity, event, **kwargs):
        from file_memory_terminal_activity import publish_terminal_activity
        return publish_terminal_activity(identity, event, **kwargs)

    def heartbeat(self, identity, **kwargs):
        from file_memory_terminal_observations import heartbeat_terminal
        return heartbeat_terminal(identity, **kwargs)

    def revoke(self, identity, **kwargs):
        from file_memory_terminal_observations import revoke_terminal
        return revoke_terminal(identity, **kwargs)


class _OutputLines:
    """Streaming control removal and secret suppression before a lossy queue.

    A complete line is redacted before queuing; a key marker cannot be lost in
    a dropped/oversized line and expose later key material. Unterminated escape
    sequences and incomplete final lines are omitted, never guessed complete.
    """
    _begin = re.compile(r"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY-----$")
    _end = re.compile(r"-----END (?:[A-Z0-9]+ )*PRIVATE KEY-----$")

    def __init__(self, emit, gap, maximum=4096):
        self.emit, self.gap, self.maximum = emit, gap, maximum
        self.decoder = codecs.getincrementaldecoder("utf-8")("replace")
        self.line = []
        self.byte_count = 0
        self.overflow = False
        self.key_open = False
        self.secret_line = False
        self.tail = ""
        self.escape = None
        self.string_bell = False

    def feed(self, data):
        for char in self.decoder.decode(data):
            if self.escape is not None:
                if self.escape == "start":
                    self.escape = "csi" if char == "[" else "osc" if char in "]P^_X" else None
                    self.string_bell = char == "]"
                elif self.escape == "csi":
                    if "@" <= char <= "~":
                        self.escape = None
                elif self.escape == "osc":
                    if char == "\x9c" or (char == "\x07" and self.string_bell):
                        self.escape = None
                    elif char == "\x1b":
                        self.escape = "osc_end"
                elif self.escape == "osc_end":
                    self.escape = None if char == "\\" else "osc"
                continue
            if char == "\x1b":
                self.escape = "start"
                continue
            if char == "\x9b":
                self.escape = "csi"
                continue
            if char in "\x90\x98\x9d\x9e\x9f":
                self.escape = "osc"
                self.string_bell = char == "\x9d"
                continue
            if char == "\n":
                self._complete()
                continue
            if unicodedata.category(char) in {"Cc", "Cf"}:
                continue
            self.tail = (self.tail + char)[-256:]
            if self._begin.search(self.tail):
                self.key_open = True
                self.secret_line = True
            if self._end.search(self.tail):
                self.key_open = False
                self.secret_line = True
            self.byte_count += len(char.encode("utf-8"))
            if self.byte_count <= self.maximum:
                self.line.append(char)
            else:
                self.overflow = True

    def _complete(self):
        if self.overflow:
            self.gap("oversized output line")
        elif self.line:
            # Redact complete messages, never individual token/read fragments.
            from file_memory_video import redact_secrets
            text = "[REDACTED SECRET]" if self.secret_line else str(redact_secrets("".join(self.line)))
            if len(text.encode("utf-8")) <= self.maximum:
                self.emit("output", text)
            else:
                self.gap("oversized redacted output line")
        self.line = []
        self.byte_count = 0
        self.overflow = False
        self.tail = ""
        self.secret_line = self.key_open

    def finish(self):
        if self.line or self.overflow or self.escape is not None or self.decoder.getstate()[0]:
            self.gap("incomplete output line")
        self.line = []
        self.decoder.reset()


def _session_acknowledgement(value):
    lifetime = value.get("lifetime")
    return (isinstance(lifetime, dict) and set(lifetime) == {"schema_version", "mode"}
            and type(lifetime["schema_version"]) is int and lifetime["schema_version"] == 1
            and lifetime["mode"] == "producer_session" and value.get("lifetime_mode") == "until_exit"
            and "expires_at" in value and value["expires_at"] is None)


class _Publisher:
    """One bounded queue, one publisher, no retries or automatic reenrollment."""
    def __init__(self, backend, registration, *, home, ttl_seconds, until_exit=False, interval=5.0, capacity=64):
        self.backend, self.registration = backend, registration
        self.home, self.ttl = home, ttl_seconds
        self.identity = registration["enrollment_id"]
        self.stream = registration["stream_id"]
        self.sequence = registration["next_sequence"]
        self.until_exit = until_exit
        if until_exit and (ttl_seconds is not None or not _session_acknowledgement(registration)):
            raise ValueError("The original producer-session lifetime was not acknowledged")
        self.interval = interval if until_exit else min(interval, max(0.1, ttl_seconds / 4.0))
        self.queue = queue.Queue(maxsize=capacity)
        self.lock = threading.Lock()
        self.closing = threading.Event()
        self.disabled = threading.Event()
        self.published = 0
        self.dropped = 0
        self.pending_gaps = 0
        self.reason = ""
        self.revocation_verified = False
        self.expiry = None if until_exit else time.monotonic() + ttl_seconds
        self.thread = threading.Thread(target=self._run, name="list-terminal-publisher", daemon=True)

    def start(self):
        self.thread.start()

    def offer(self, kind, text):
        if self.disabled.is_set() or self.closing.is_set():
            return
        try:
            self.queue.put_nowait((kind, text))
        except queue.Full:
            self.gap("publication queue full")

    def gap(self, _reason):
        with self.lock:
            self.dropped += 1
            self.pending_gaps += 1

    def _publish(self, kind, text):
        if self.disabled.is_set() or (self.expiry is not None and time.monotonic() >= self.expiry):
            raise ValueError("The original bounded capture grant has ended")
        event = {"schema_version": 1, "stream_id": self.stream, "sequence": self.sequence,
                 "observed_at": datetime.now(timezone.utc).isoformat(), "kind": kind, "text": text}
        value = self.backend.publish(self.identity, event, producer="self", home=self.home)
        if (value.get("stored") is not True or value.get("accepted") is not False
                or value.get("stream_id") != self.stream or value.get("sequence") != self.sequence
                or value.get("next_sequence") != self.sequence + 1):
            raise ValueError("Publication acknowledgement did not match the exact stream cursor")
        self.sequence += 1
        self.published += 1

    def _run(self):
        next_beat = time.monotonic()
        try:
            while not self.disabled.is_set() and (not self.closing.is_set() or not self.queue.empty()):
                now = time.monotonic()
                if self.expiry is not None and now >= self.expiry:
                    self.reason = "LIST observation reached its original expiry; this terminal can continue manually."
                    self.disabled.set()
                    break
                if now >= next_beat:
                    value = self.backend.heartbeat(self.identity, producer="self", home=self.home)
                    if (value.get("enrollment_id") != self.identity or value.get("stream_id") != self.stream
                            or value.get("privacy") != "redacted-output" or value.get("live") is not True
                            or (self.until_exit and not _session_acknowledgement(value))):
                        raise ValueError("Heartbeat did not confirm the enrolled producer")
                    next_beat = time.monotonic() + self.interval
                with self.lock:
                    gaps, self.pending_gaps = self.pending_gaps, 0
                if gaps:
                    self._publish("status", "Observation gap: %d complete or incomplete output message(s) omitted." % gaps)
                try:
                    kind, text = self.queue.get(timeout=min(0.1, max(0.01, next_beat - time.monotonic())))
                except queue.Empty:
                    continue
                self._publish(kind, text)
            with self.lock:
                gaps, self.pending_gaps = self.pending_gaps, 0
            if gaps and not self.disabled.is_set():
                self._publish("status", "Observation gap: %d output message(s) omitted." % gaps)
        except Exception:
            # Do not print backend errors: they may contain supplied output.
            self.reason = "LIST observation disabled: grant, identity, clock, storage or publication became unavailable."
            self.disabled.set()
        finally:
            self.revoke()

    def revoke(self):
        try:
            value = self.backend.revoke(self.identity, home=self.home)
            self.revocation_verified = (isinstance(value, dict) and type(value.get("schema_version")) is int
                and value["schema_version"] == 1 and value.get("enrollment_id") == self.identity
                and value.get("stream_id") == self.stream and value.get("state") == "revoked"
                and value.get("privacy") == "redacted-output" and value.get("live") is False
                and (not self.until_exit or _session_acknowledgement(value)))
        except Exception:
            self.revocation_verified = False
        return self.revocation_verified

    def close(self, timeout=2.0):
        self.closing.set()
        self.thread.join(timeout)
        if self.thread.is_alive():
            self.disabled.set()
            self.reason = "LIST publisher did not finish within its shutdown bound; further publication is disabled."
        return not self.thread.is_alive()


class _BSDInfo(ctypes.Structure):
    _fields_ = [(name, ctypes.c_uint32) for name in
                ("flags", "status", "xstatus", "pid", "ppid", "uid", "gid", "ruid", "rgid", "svuid", "svgid", "rfu")]
    _fields_ += [("comm", ctypes.c_char * 16), ("name", ctypes.c_char * 32)]
    _fields_ += [(name, ctypes.c_uint32) for name in ("nfiles", "pgid", "pjobc", "e_tdev", "e_tpgid")]
    _fields_ += [("nice", ctypes.c_int32), ("start_sec", ctypes.c_uint64), ("start_usec", ctypes.c_uint64)]


class _OwnedChild:
    """Retain the forked leader until group cleanup, preventing PID/PGID reuse.

    This checks the owned child and its original process group only. A child
    which deliberately creates another session is outside this cleanup scope;
    this PTY wrapper is not a process sandbox or hard containment authority.
    """
    def __init__(self, pid):
        self.pid = pid
        self.libc = ctypes.CDLL(None, use_errno=True)
        self.libc.waitid.argtypes = [ctypes.c_int, ctypes.c_uint, ctypes.c_void_p, ctypes.c_int]
        self.libc.waitid.restype = ctypes.c_int
        if sys.platform != "darwin":
            raise ValueError("Observed terminal runner currently requires macOS")
        self.libproc = ctypes.CDLL("/usr/lib/libproc.dylib", use_errno=True)
        self.libproc.proc_listpids.argtypes = [ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p, ctypes.c_int]
        self.libproc.proc_listpids.restype = ctypes.c_int
        self.libproc.proc_pidinfo.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_uint64, ctypes.c_void_p, ctypes.c_int]
        self.libproc.proc_pidinfo.restype = ctypes.c_int
        if ctypes.sizeof(_BSDInfo) != 136:
            raise ValueError("Unsupported Darwin process metadata ABI")

    def terminal(self):
        info = ctypes.create_string_buffer(128)
        result = self.libc.waitid(1, self.pid, ctypes.byref(info), 0x4 | 0x1 | 0x20)
        if result:
            error = ctypes.get_errno()
            if error == errno.EINTR:
                return False
            raise OSError(error, "Could not retain child ownership")
        return ctypes.c_int.from_buffer(info, 12).value == self.pid

    def members(self):
        values = (ctypes.c_int32 * 4096)()
        ctypes.set_errno(0)
        size = self.libproc.proc_listpids(2, self.pid, values, ctypes.sizeof(values))
        if ctypes.get_errno() or size < 0 or size >= ctypes.sizeof(values) or size % 4:
            raise OSError("Owned group observation unavailable or truncated")
        return {pid for pid in values[:size // 4] if pid > 0}

    def inactive(self):
        members = self.members()
        for pid in members:
            if pid == self.pid:
                continue  # Only called after terminal() retained the leader.
            value = _BSDInfo()
            size = self.libproc.proc_pidinfo(pid, 3, 0, ctypes.byref(value), ctypes.sizeof(value))
            if size != ctypes.sizeof(value):
                raise OSError("Owned group member could not be inspected")
            if value.status != 5:
                return False
        return self.members() == members

    def send(self, sig):
        if self.terminal() and self.inactive():
            return  # Darwin can return EPERM for an already-zombie-only group.
        try:
            os.killpg(self.pid, sig)
        except ProcessLookupError:
            # Before pty.fork's child has called setsid the group may not exist.
            # The unreaped direct-child PID still cannot be reused.
            try:
                os.kill(self.pid, sig)
            except ProcessLookupError:
                pass

    def cleanup(self, grace=1.0):
        for sig in (signal.SIGTERM, signal.SIGKILL):
            if self.terminal() and self.inactive():
                break
            self.send(sig)
            deadline = time.monotonic() + grace
            while time.monotonic() < deadline:
                if self.terminal() and self.inactive():
                    break
                time.sleep(0.02)
        verified = self.terminal() and self.inactive()
        if self.terminal():
            _, status = os.waitpid(self.pid, 0)
            code = os.WEXITSTATUS(status) if os.WIFEXITED(status) else 128 + os.WTERMSIG(status)
            return code, verified
        return 1, False


def _write_all(fd, data, interrupted=None, timeout=5.0):
    deadline = time.monotonic() + timeout
    while data:
        if interrupted or time.monotonic() >= deadline:
            raise OSError("Terminal relay interrupted or backpressure exceeded its bound")
        try:
            count = os.write(fd, data)
        except InterruptedError:
            continue
        except BlockingIOError:
            select.select([], [fd], [], 0.05)
            continue
        if count <= 0:
            raise OSError("Terminal output relay made no progress")
        data = data[count:]


def run_terminal(command, *, project_root, provider, session_id, privacy,
                 ttl_seconds=None, until_exit=False, home=None, input_fd=0, output_fd=1):
    """Run argv in a real PTY, observing only this explicitly opted-in session.

    No shell is inserted. Raw input is never recorded. Programs may echo their
    input in output. Closing/revoking observation does not grant or revoke any
    command permissions. Return cleanup_verified concerns the direct child and
    its original process group, never escaped children or hard containment.
    """
    return _run_terminal(command, project_root=project_root, provider=provider, session_id=session_id,
                         privacy=privacy, ttl_seconds=ttl_seconds, until_exit=until_exit, home=home,
                         input_fd=input_fd, output_fd=output_fd, backend=_Backend())


def _run_terminal(command, *, project_root, provider, session_id, privacy, ttl_seconds=None, until_exit=False,
                  home=None, input_fd=0, output_fd=1, backend=None, heartbeat_interval=5.0):
    if type(until_exit) is not bool or (until_exit and ttl_seconds is not None):
        raise ValueError("Choose a fixed lifetime or until-exit observation, not both")
    if not until_exit and ttl_seconds is None:
        ttl_seconds = 900
    if (sys.platform != "darwin" or threading.current_thread() is not threading.main_thread()
            or privacy != "redacted-output"
            or (not until_exit and (type(ttl_seconds) is not int or not 1 <= ttl_seconds <= 3600))
            or not isinstance(command, (list, tuple)) or not command
            or any(not isinstance(arg, str) or "\0" in arg for arg in command) or not command[0]):
        raise ValueError("An explicit macOS redacted-output session and nonempty command argv are required")
    project = Path(project_root).resolve(strict=True)
    if not project.is_dir():
        raise ValueError("An existing project directory is required")
    backend = backend or _Backend()
    registration_arguments = dict(provider=provider, session_id=session_id, privacy=privacy,
                                  ttl_seconds=ttl_seconds, producer="self", home=home)
    if until_exit:
        registration_arguments["until_exit"] = True
    registration = backend.register(project, **registration_arguments)
    if (not isinstance(registration, dict) or registration.get("privacy") != "redacted-output"
            or registration.get("next_sequence") != 1 or not registration.get("stream_id")
            or not registration.get("enrollment_id")
            or (until_exit and not _session_acknowledgement(registration))
            or (not until_exit and "lifetime" in registration)):
        if isinstance(registration, dict) and isinstance(registration.get("enrollment_id"), str):
            try:
                backend.revoke(registration["enrollment_id"], home=home)
            except Exception:
                pass
        raise ValueError("A fresh explicit output stream was not enrolled")
    publisher = _Publisher(backend, registration, home=home, ttl_seconds=ttl_seconds, until_exit=until_exit,
                           interval=heartbeat_interval)
    child = None
    master = None
    original_terminal = None
    original_output_flags = None
    saved_handlers = {}
    interrupted = []
    resize_pending = [True]
    selector = selectors.DefaultSelector()
    observed = _OutputLines(publisher.offer, publisher.gap)
    cleanup_verified = False
    exit_code = 1
    failure = ""
    publisher_started = False
    disabled_notice = False

    def signal_received(number, _frame):
        if number == signal.SIGWINCH:
            resize_pending[0] = True
        else:
            interrupted.append(number)

    def resize():
        if master is not None and os.isatty(input_fd):
            try:
                size = fcntl.ioctl(input_fd, termios.TIOCGWINSZ, struct.pack("HHHH", 0, 0, 0, 0))
                fcntl.ioctl(master, termios.TIOCSWINSZ, size)
            except OSError:
                pass

    try:
        # Fork before starting our publication thread. Only async-signal-safe
        # descriptor/cwd/exec operations are needed in the child branch.
        child = _OwnedChild(None)  # Validate/load the observation ABI before any fork.
        pid, master = pty.fork()
        if pid == 0:
            try:
                os.chdir(str(project))
                os.execvp(command[0], list(command))
            except BaseException:
                os.write(2, b"Observed terminal command could not be started.\r\n")
                os._exit(127)
        child.pid = pid
        for number in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP, signal.SIGQUIT, signal.SIGWINCH):
            saved_handlers[number] = signal.getsignal(number)
            signal.signal(number, signal_received)
        if os.isatty(input_fd):
            original_terminal = termios.tcgetattr(input_fd)
            tty.setraw(input_fd, when=termios.TCSANOW)
        fcntl.fcntl(master, fcntl.F_SETFL, fcntl.fcntl(master, fcntl.F_GETFL) | os.O_NONBLOCK)
        original_output_flags = fcntl.fcntl(output_fd, fcntl.F_GETFL)
        fcntl.fcntl(output_fd, fcntl.F_SETFL, original_output_flags | os.O_NONBLOCK)
        resize()
        selector.register(master, selectors.EVENT_READ, "output")
        selector.register(input_fd, selectors.EVENT_READ, "input")
        publisher.start()
        publisher_started = True
        publisher.offer("status", "Explicit terminal output observation started; output is untrusted advisory data.")
        ended_at = None
        while True:
            if publisher.disabled.is_set() and not disabled_notice:
                disabled_notice = True
                _write_all(output_fd, b"\r\n[LIST output observation stopped; terminal remains available for manual use.]\r\n",
                           interrupted=interrupted)
            if interrupted:
                failure = "Terminal session interrupted by signal %d." % interrupted[0]
                break
            if resize_pending[0]:
                resize_pending[0] = False
                resize()
            if child.terminal() and ended_at is None:
                ended_at = time.monotonic()
            if ended_at is not None and time.monotonic() - ended_at > 0.3:
                break  # Bound output draining when a descendant holds the PTY open.
            for key, _events in selector.select(0.05):
                if key.data == "input":
                    data = os.read(input_fd, 16384)
                    if data:
                        _write_all(master, data, interrupted=interrupted)  # Never offered to observation.
                    else:
                        selector.unregister(input_fd)
                        # A PTY has no write half-close. Deliver canonical EOF.
                        _write_all(master, b"\x04", interrupted=interrupted)
                else:
                    try:
                        data = os.read(master, 16384)
                    except BlockingIOError:
                        continue
                    except OSError as error:
                        if error.errno != errno.EIO:
                            raise
                        data = b""
                    if data:
                        _write_all(output_fd, data, interrupted=interrupted)
                        if not publisher.disabled.is_set():
                            observed.feed(data)
                    else:
                        selector.unregister(master)
                        if ended_at is None:
                            ended_at = time.monotonic()
            if not selector.get_map() and ended_at is not None:
                break
    except Exception:
        failure = "Terminal relay became unavailable; the owned child was stopped."
    finally:
        if original_terminal is not None:
            try:
                termios.tcsetattr(input_fd, termios.TCSANOW, original_terminal)
            except OSError:
                failure = "Terminal settings could not be restored."
        if child is not None and child.pid is not None:
            try:
                exit_code, cleanup_verified = child.cleanup()
            except Exception:
                cleanup_verified = False
                failure = "Owned child/process-group cleanup could not be verified."
        selector.close()
        if master is not None:
            os.close(master)
        observed.finish()
        if publisher_started:
            publisher.offer("status", "Terminal session ended; owned child/process-group cleanup %s."
                            % ("observed" if cleanup_verified else "unconfirmed"))
            publisher.close()
        else:
            publisher.revoke()
        for number, handler in saved_handlers.items():
            signal.signal(number, handler)
        if original_output_flags is not None:
            try:
                fcntl.fcntl(output_fd, fcntl.F_SETFL, original_output_flags)
            except OSError:
                failure = "Terminal output descriptor settings could not be restored."
    if interrupted:
        exit_code = 128 + interrupted[0]
    elif exit_code == 0 and (failure or not cleanup_verified):
        exit_code = 1
    publisher_stopped = not publisher.thread.is_alive()
    reason = failure or publisher.reason or "LIST output publisher stopped."
    reason += (" Enrollment revocation confirmed." if publisher.revocation_verified else
               " Enrollment revocation is unconfirmed; stopping the publisher does not prove remote closure.")
    return TerminalRunResult(exit_code, False, publisher.published,
                             publisher.dropped, cleanup_verified, reason, publisher_stopped, publisher.revocation_verified)
