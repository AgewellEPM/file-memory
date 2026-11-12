"""Opt-in terminal producer metadata, never terminal text or input authority.

The producer is this process or its kernel-observed direct parent. Caller labels
do not establish a provider's session ownership, task activity or completion.
The private registry is a cooperative same-user observation boundary, not an
attestation against another process able to alter this user's private files.
"""
from __future__ import annotations

from contextlib import contextmanager
import ctypes
from datetime import datetime, timedelta, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import sys
import time
import unicodedata
import uuid


MAX_ENROLLMENTS = 32
MAX_REGISTRY_BYTES = 1024 * 1024
MAX_EXECUTABLE_BYTES = 512 * 1024 * 1024
MAX_TTL_SECONDS = 3600
HEARTBEAT_FRESH_SECONDS = 30
PROVIDERS = frozenset({"shell", "claude-code", "kist"})
_REGISTRY = ".list/autopilot/terminal-observations-v1"
_INDEX = "enrollments.json"
_MONOTONIC_CLOCK = "darwin_mach_continuous_v1"
_DECIMAL = re.compile(r"^(?:0|[1-9][0-9]{0,19})$")
_HEX = re.compile(r"^[a-f0-9]{64}$")
_SESSION = re.compile(r"^[A-Za-z0-9_-]{1,96}$")
_FILE_KEYS = {"device", "inode", "size", "mtime_ns", "ctime_ns", "sha256"}
_PROCESS_KEYS = {"process_id", "user_id", "process_start_unix_microseconds", "executable_path", "executable_identity"}
_RECORD_KEYS = {"enrollment_id", "provider", "session_id", "project_root", "project_identity", "privacy",
                "process", "boot_id", "monotonic_clock", "registered_at", "registered_monotonic_ns", "ttl_seconds", "expires_at",
                "heartbeat_at", "heartbeat_monotonic_ns", "heartbeat_sequence", "revoked"}


def _session_lifetime(row):
    """Only call with a host-created or fully validated enrollment row."""
    return "lifetime" in row


def _iso(value):
    return value.astimezone(timezone.utc).isoformat(timespec="microseconds")


def _instant(value=None):
    value = value if value is not None else datetime.now(timezone.utc)
    if not isinstance(value, datetime) or value.tzinfo is None:
        raise ValueError("Observation time must include a timezone")
    return value.astimezone(timezone.utc)


def _date(value):
    if not isinstance(value, str) or len(value) != 32:
        raise ValueError("Invalid enrollment timestamp")
    result = datetime.fromisoformat(value)
    if result.tzinfo is None or _iso(result) != value:
        raise ValueError("Invalid enrollment timestamp")
    return result


def _uuid(value):
    return isinstance(value, str) and len(value) == 36 and str(uuid.UUID(value)) == value


def _uint(value, *, positive=False):
    return (isinstance(value, str) and _DECIMAL.fullmatch(value) is not None
            and int(value) <= 18446744073709551615 and (not positive or int(value) > 0))


def _path(value):
    raw = os.fspath(value)
    if (not isinstance(raw, str) or not raw.startswith("/") or len(raw.encode("utf-8")) > 4096
            or any(unicodedata.category(char) in {"Cc", "Cf"} for char in raw)
            or any(part in {".", ".."} for part in raw.split("/")) or str(Path(raw)) != raw):
        raise ValueError("An exact absolute path without links or control characters is required")
    return Path(raw)


def _home(value):
    result = _path(value if value is not None else Path.home())
    if result == Path("/"):
        raise ValueError("An existing user home is required")
    return result


def _owner():
    if os.getuid() != os.geteuid():
        raise ValueError("Privileged producer identities are not supported")
    return os.geteuid()


def _open_directory(path):
    """Walk exact components with no-follow descriptors, never resolve links."""
    path = _path(path)
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    descriptor = os.open("/", flags)
    try:
        for part in path.parts[1:]:
            child = os.open(part, flags, dir_fd=descriptor)
            os.close(descriptor)
            descriptor = child
        return descriptor
    except BaseException:
        os.close(descriptor)
        raise


def _directory_identity(path):
    descriptor = _open_directory(path)
    try:
        info = os.fstat(descriptor)
        return {"device": str(info.st_dev), "inode": str(info.st_ino)}
    finally:
        os.close(descriptor)


def _file_identity(info):
    return {"device": str(info.st_dev), "inode": str(info.st_ino), "size": str(info.st_size),
            "mtime_ns": str(info.st_mtime_ns), "ctime_ns": str(info.st_ctime_ns)}


def _kernel_process(pid):
    """Read only libproc metadata. No process arguments or terminal data are read."""
    if sys.platform != "darwin" or type(pid) is not int or not 1 <= pid <= 2147483647:
        return None
    class BSDInfo(ctypes.Structure):
        _fields_ = [(name, ctypes.c_uint32) for name in (
            "flags", "status", "xstatus", "pid", "ppid", "uid", "gid", "ruid", "rgid", "svuid", "svgid", "reserved"
        )] + [("comm", ctypes.c_char * 16), ("name", ctypes.c_char * 32)] + [
            (name, ctypes.c_uint32) for name in ("nfiles", "pgid", "pjobc", "tdev", "tpgid")
        ] + [("nice", ctypes.c_int32), ("start_seconds", ctypes.c_uint64), ("start_microseconds", ctypes.c_uint64)]
    try:
        lib = ctypes.CDLL("/usr/lib/libproc.dylib", use_errno=True)
        lib.proc_pidinfo.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_uint64, ctypes.c_void_p, ctypes.c_int]
        lib.proc_pidinfo.restype = ctypes.c_int
        lib.proc_pidpath.argtypes = [ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32]
        lib.proc_pidpath.restype = ctypes.c_int
        info = BSDInfo()
        if lib.proc_pidinfo(pid, 3, 0, ctypes.byref(info), ctypes.sizeof(info)) != ctypes.sizeof(info):
            return None
        # SZOMB=5: a zombie still has a PID and birth time but cannot produce work.
        if (info.pid != pid or info.status == 5 or info.uid != _owner() or info.ruid != info.uid
                or info.svuid != info.uid or info.start_seconds == 0 or info.start_microseconds >= 1000000):
            return None
        path = ctypes.create_string_buffer(4096)
        if lib.proc_pidpath(pid, path, len(path)) <= 0:
            return None
        return {"process_id": pid, "parent_process_id": info.ppid, "user_id": info.uid,
                "process_start_unix_microseconds": str(info.start_seconds * 1000000 + info.start_microseconds),
                "executable_path": str(_path(path.value.decode("utf-8", errors="strict")))}
    except (OSError, ValueError, AttributeError, UnicodeError):
        return None


def _boot_id():
    if sys.platform != "darwin":
        return None
    try:
        lib = ctypes.CDLL(None, use_errno=True)
        lib.sysctlbyname.argtypes = [ctypes.c_char_p, ctypes.c_void_p, ctypes.POINTER(ctypes.c_size_t),
                                    ctypes.c_void_p, ctypes.c_size_t]
        lib.sysctlbyname.restype = ctypes.c_int
        buffer = ctypes.create_string_buffer(128)
        size = ctypes.c_size_t(len(buffer))
        if lib.sysctlbyname(b"kern.bootsessionuuid", buffer, ctypes.byref(size), None, 0) != 0:
            return None
        value = buffer.value.decode("ascii").lower()
        return value if _uuid(value) else None
    except (OSError, ValueError, AttributeError, UnicodeError):
        return None


def _host_monotonic_ns():
    """One boot-relative clock across producers, including macOS Python 3.9.

    Older Python monotonic clocks can have a different origin in each process.
    Continuous Mach time is shared and also advances while the computer sleeps.
    No process-relative fallback is safe for a persisted producer heartbeat.
    """
    if sys.platform != "darwin":
        return None
    class TimebaseInfo(ctypes.Structure):
        _fields_ = [("numer", ctypes.c_uint32), ("denom", ctypes.c_uint32)]
    try:
        lib = ctypes.CDLL("/usr/lib/libSystem.B.dylib", use_errno=True)
        lib.mach_timebase_info.argtypes = [ctypes.POINTER(TimebaseInfo)]
        lib.mach_timebase_info.restype = ctypes.c_int
        lib.mach_continuous_time.argtypes = []
        lib.mach_continuous_time.restype = ctypes.c_uint64
        base = TimebaseInfo()
        if lib.mach_timebase_info(ctypes.byref(base)) != 0 or base.numer == 0 or base.denom == 0:
            return None
        ticks = lib.mach_continuous_time()
        if type(ticks) is not int or not 0 <= ticks <= 18446744073709551615:
            return None
        # Python integers keep the multiplication exact before division, even
        # when tick counts exceed the precision of a floating-point number.
        result = ticks * base.numer // base.denom
        return result if result <= 18446744073709551615 else None
    except (OSError, ValueError, AttributeError, OverflowError):
        return None


def _executable(path, *, digest):
    path = _path(path)
    parent = _open_directory(path.parent)
    descriptor = None
    try:
        descriptor = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
        before = os.fstat(descriptor)
        if (not stat.S_ISREG(before.st_mode) or not before.st_mode & 0o111 or before.st_mode & 0o022
                or before.st_uid not in {0, _owner()} or not 0 < before.st_size <= MAX_EXECUTABLE_BYTES):
            raise ValueError("Producer executable identity is unavailable")
        identity = _file_identity(before)
        if digest:
            hasher = hashlib.sha256()
            remaining = before.st_size
            deadline = time.monotonic() + 3.0
            while remaining:
                if time.monotonic() > deadline:
                    raise ValueError("Producer executable identity exceeded the bounded read deadline")
                chunk = os.read(descriptor, min(1024 * 1024, remaining))
                if not chunk:
                    raise ValueError("Producer executable changed during observation")
                hasher.update(chunk)
                remaining -= len(chunk)
            identity["sha256"] = hasher.hexdigest()
        after = os.fstat(descriptor)
        named = os.stat(path.name, dir_fd=parent, follow_symlinks=False)
        if _file_identity(before) != _file_identity(after) or _file_identity(after) != _file_identity(named):
            raise ValueError("Producer executable changed during observation")
        # Also bind the currently named directory, not an orphaned open ancestor.
        current = _directory_identity(path.parent)
        parent_info = os.fstat(parent)
        if current != {"device": str(parent_info.st_dev), "inode": str(parent_info.st_ino)}:
            raise ValueError("Producer executable directory changed during observation")
        return identity
    finally:
        if descriptor is not None:
            os.close(descriptor)
        os.close(parent)


def _observed_process(pid, *, digest=False):
    first = _kernel_process(pid)
    if first is None or first.get("user_id") != _owner():
        raise ValueError("Producer process identity is unavailable")
    image = _executable(first["executable_path"], digest=digest)
    second = _kernel_process(pid)
    if first != second:
        raise ValueError("Producer process identity changed during observation")
    return {key: value for key, value in first.items() if key != "parent_process_id"}, image


def _caller(producer):
    if producer not in {"self", "parent"}:
        raise ValueError("Producer must be this process or its verified direct parent")
    current = _kernel_process(os.getpid())
    if current is None or current.get("user_id") != _owner():
        raise ValueError("Calling process identity is unavailable")
    if producer == "self":
        return current["process_id"], current
    parent_pid = current.get("parent_process_id")
    if type(parent_pid) is not int or parent_pid <= 1 or parent_pid != os.getppid():
        raise ValueError("Direct parent process identity is unavailable")
    return parent_pid, current


def _revalidate_caller(producer, caller, process):
    pid, current = _caller(producer)
    if current != caller or pid != process["process_id"]:
        raise ValueError("Calling process identity changed before publication")
    observed, image = _observed_process(pid)
    if observed != {key: value for key, value in process.items() if key != "executable_identity"}:
        raise ValueError("Producer process identity changed before publication")
    if image != {key: value for key, value in process["executable_identity"].items() if key != "sha256"}:
        raise ValueError("Producer executable changed before publication")


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate registry fields are invalid")
        result[key] = value
    return result


def _valid_record(row):
    if not isinstance(row, dict):
        raise ValueError("Malformed terminal enrollment")
    session = _session_lifetime(row)
    expected_keys = ((_RECORD_KEYS - {"ttl_seconds", "expires_at"}) | {"lifetime", "activity"}) if session else (
        _RECORD_KEYS | {"activity"} if row.get("privacy") == "redacted-output" else _RECORD_KEYS)
    if set(row) != expected_keys:
        raise ValueError("Malformed terminal enrollment")
    if session:
        lifetime = row["lifetime"]
        if (row["privacy"] != "redacted-output" or not isinstance(lifetime, dict)
                or set(lifetime) != {"schema_version", "mode"}
                or type(lifetime["schema_version"]) is not int or lifetime["schema_version"] != 1
                or lifetime["mode"] != "producer_session"):
            raise ValueError("Malformed producer session lifetime")
    elif type(row["ttl_seconds"]) is not int or not 1 <= row["ttl_seconds"] <= MAX_TTL_SECONDS:
        raise ValueError("Malformed terminal enrollment lifetime")
    if (not _uuid(row["enrollment_id"]) or row["provider"] not in PROVIDERS
            or not isinstance(row["session_id"], str) or not _SESSION.fullmatch(row["session_id"])
            or row["privacy"] not in {"metadata", "redacted-output"} or not _uuid(row["boot_id"])
            or row["monotonic_clock"] != _MONOTONIC_CLOCK
            or type(row["heartbeat_sequence"]) is not int or not 0 <= row["heartbeat_sequence"] <= 2147483647
            or type(row["revoked"]) is not bool or not _uint(row["registered_monotonic_ns"])):
        raise ValueError("Malformed terminal enrollment")
    _path(row["project_root"])
    project = row["project_identity"]
    if (not isinstance(project, dict) or set(project) != {"device", "inode"}
            or any(not _uint(value) for value in project.values())):
        raise ValueError("Malformed enrolled project identity")
    registered = _date(row["registered_at"])
    if not session and _date(row["expires_at"]) != registered + timedelta(seconds=row["ttl_seconds"]):
        raise ValueError("Malformed enrollment expiry")
    process = row["process"]
    if (not isinstance(process, dict) or set(process) != _PROCESS_KEYS
            or type(process["process_id"]) is not int or not 1 <= process["process_id"] <= 2147483647
            or type(process["user_id"]) is not int or process["user_id"] != _owner()
            or not _uint(process["process_start_unix_microseconds"], positive=True)):
        raise ValueError("Malformed enrolled process identity")
    if int(process["process_start_unix_microseconds"]) > int(registered.timestamp() * 1000000):
        raise ValueError("Producer birth must precede enrollment")
    _path(process["executable_path"])
    image = process["executable_identity"]
    if (not isinstance(image, dict) or set(image) != _FILE_KEYS
            or any(not _uint(image[key]) for key in _FILE_KEYS - {"sha256"})
            or not isinstance(image["sha256"], str) or not _HEX.fullmatch(image["sha256"])
            or not 0 < int(image["size"]) <= MAX_EXECUTABLE_BYTES):
        raise ValueError("Malformed producer executable identity")
    if row["heartbeat_sequence"] == 0:
        if row["heartbeat_at"] is not None or row["heartbeat_monotonic_ns"] is not None:
            raise ValueError("An enrollment is not a producer heartbeat")
    else:
        if (not _uint(row["heartbeat_monotonic_ns"])
                or int(row["heartbeat_monotonic_ns"]) < int(row["registered_monotonic_ns"])
                or _date(row["heartbeat_at"]) < registered):
            raise ValueError("Malformed producer heartbeat")
        if not session and (int(row["heartbeat_monotonic_ns"]) >=
                            int(row["registered_monotonic_ns"]) + row["ttl_seconds"] * 1000000000
                            or _date(row["heartbeat_at"]) >= _date(row["expires_at"])):
            raise ValueError("Malformed producer heartbeat")
    if row["privacy"] == "redacted-output":
        from file_memory_terminal_activity import validate_activity_ring
        validate_activity_ring(row)


class _Store:
    def __init__(self, home, *, create):
        self.path = home / _REGISTRY
        self.fd = None
        self.lock = None
        current = _open_directory(home)
        try:
            if os.fstat(current).st_uid != _owner():
                raise ValueError("User home ownership does not match")
            for index, part in enumerate(Path(_REGISTRY).parts):
                if create:
                    try:
                        os.mkdir(part, 0o700, dir_fd=current)
                        os.fsync(current)
                    except FileExistsError:
                        pass
                child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=current)
                os.close(current)
                current = child
                info = os.fstat(current)
                if (info.st_uid != _owner() or info.st_mode & 0o022
                        or (index == len(Path(_REGISTRY).parts) - 1 and stat.S_IMODE(info.st_mode) != 0o700)):
                    raise ValueError("Terminal registry must be private and owned by this user")
            self.fd = current
            current = None
        finally:
            if current is not None:
                os.close(current)

    def close(self):
        if self.lock is not None:
            os.close(self.lock)
            self.lock = None
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None

    def validate(self):
        current = _directory_identity(self.path)
        info = os.fstat(self.fd)
        if current != {"device": str(info.st_dev), "inode": str(info.st_ino)}:
            raise ValueError("Terminal registry identity changed")

    def _private_file(self, descriptor):
        info = os.fstat(descriptor)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != _owner() or info.st_nlink != 1
                or stat.S_IMODE(info.st_mode) != 0o600):
            raise ValueError("Terminal registry file is not private")
        return info

    def acquire(self):
        self.lock = os.open(".lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600, dir_fd=self.fd)
        info = self._private_file(self.lock)
        try:
            fcntl.flock(self.lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise ValueError("Terminal registry is busy; no update was recorded")
        named = os.stat(".lock", dir_fd=self.fd, follow_symlinks=False)
        if (info.st_dev, info.st_ino) != (named.st_dev, named.st_ino):
            raise ValueError("Terminal registry lock changed")
        self.validate()

    def read(self):
        self.validate()
        try:
            descriptor = os.open(_INDEX, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=self.fd)
        except FileNotFoundError:
            return []
        try:
            before = self._private_file(descriptor)
            if not 0 < before.st_size <= MAX_REGISTRY_BYTES:
                raise ValueError("Terminal registry exceeds its bounded size")
            chunks = []
            remaining = before.st_size
            while remaining:
                data = os.read(descriptor, min(remaining, 16384))
                if not data:
                    raise ValueError("Terminal registry changed during reading")
                chunks.append(data)
                remaining -= len(data)
            if _file_identity(before) != _file_identity(os.fstat(descriptor)):
                raise ValueError("Terminal registry changed during reading")
            value = json.loads(b"".join(chunks).decode("utf-8"), object_pairs_hook=_unique,
                               parse_constant=lambda _value: (_ for _ in ()).throw(ValueError("Invalid registry number")))
            if (not isinstance(value, dict) or set(value) != {"schema_version", "enrollments"}
                    or type(value["schema_version"]) is not int or value["schema_version"] != 1
                    or not isinstance(value["enrollments"], list) or len(value["enrollments"]) > MAX_ENROLLMENTS):
                raise ValueError("Malformed terminal registry")
            seen = set()
            for row in value["enrollments"]:
                _valid_record(row)
                if row["enrollment_id"] in seen:
                    raise ValueError("Duplicate terminal enrollment")
                seen.add(row["enrollment_id"])
            self.validate()
            return value["enrollments"]
        finally:
            os.close(descriptor)

    def write(self, rows):
        self.validate()
        for row in rows:
            _valid_record(row)
        raw = json.dumps({"schema_version": 1, "enrollments": rows}, ensure_ascii=True,
                         separators=(",", ":"), allow_nan=False).encode("utf-8") + b"\n"
        if len(rows) > MAX_ENROLLMENTS or len(raw) > MAX_REGISTRY_BYTES:
            raise ValueError("Terminal registry capacity has been reached")
        name = ".pending-" + str(uuid.uuid4())
        descriptor = None
        try:
            descriptor = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=self.fd)
            self._private_file(descriptor)
            view = memoryview(raw)
            while view:
                written = os.write(descriptor, view)
                if written <= 0:
                    raise ValueError("Terminal registry update could not be written")
                view = view[written:]
            os.fsync(descriptor)
            self.validate()
            os.replace(name, _INDEX, src_dir_fd=self.fd, dst_dir_fd=self.fd)
            os.fsync(self.fd)
            self.validate()
        finally:
            if descriptor is not None:
                os.close(descriptor)
            try:
                os.unlink(name, dir_fd=self.fd)
            except FileNotFoundError:
                pass


@contextmanager
def _store(home, *, mutation=False):
    storage = None
    try:
        storage = _Store(home, create=mutation)
        if mutation:
            storage.acquire()
        yield storage
    except (OSError, UnicodeError, TypeError, KeyError, OverflowError, RecursionError) as error:
        # Paths, raw claims and OS error strings may contain private data.
        raise ValueError("Terminal observation metadata is unavailable; no live status is established") from error
    finally:
        if storage is not None:
            storage.close()


def _clock(now):
    instant = _instant(now)
    boot = _boot_id()
    mono = _host_monotonic_ns()
    if boot is None or not _uuid(boot) or type(mono) is not int or mono < 0:
        raise ValueError("Host boot and monotonic clock identity are unavailable")
    return instant, boot, mono


def _state(row, instant, boot, mono, *, identity=True):
    if row["revoked"]:
        return "revoked"
    if row["boot_id"] != boot:
        return "boot_changed"
    registered = _date(row["registered_at"])
    registered_mono = int(row["registered_monotonic_ns"])
    if instant < registered or mono < registered_mono:
        return "clock_invalid"
    if not _session_lifetime(row) and (instant >= _date(row["expires_at"])
                                     or mono >= registered_mono + row["ttl_seconds"] * 1000000000):
        return "expired"
    if identity:
        try:
            if _directory_identity(Path(row["project_root"])) != row["project_identity"]:
                return "project_changed"
            process, image = _observed_process(row["process"]["process_id"])
            if process != {key: value for key, value in row["process"].items() if key != "executable_identity"}:
                return "process_changed"
            if image != {key: value for key, value in row["process"]["executable_identity"].items() if key != "sha256"}:
                return "executable_changed"
        except (ValueError, OSError, KeyError, TypeError):
            return "identity_unavailable"
    if row["heartbeat_sequence"] == 0:
        return "pending_heartbeat"
    beat = _date(row["heartbeat_at"])
    beat_mono = int(row["heartbeat_monotonic_ns"])
    if beat > instant or beat_mono > mono:
        return "clock_invalid"
    if ((instant - beat).total_seconds() > HEARTBEAT_FRESH_SECONDS
            or mono - beat_mono > HEARTBEAT_FRESH_SECONDS * 1000000000):
        return "stale"
    return "live_metadata"


def _projection(row, state, instant):
    value = {"enrollment_id": row["enrollment_id"], "state": state,
             "provider": row["provider"], "session_id": row["session_id"], "project_root": row["project_root"],
             "declaration_authority": "caller_declared", "privacy": row["privacy"], "process": row["process"],
             "registered_at": row["registered_at"], "expires_at": row.get("expires_at"),
             "heartbeat_at": row["heartbeat_at"], "heartbeat_sequence": row["heartbeat_sequence"],
             "authority": "advisory", "executable": False, "worker_owned": False, "task_running": False,
             "verified_completion": False, "transcript_read": False, "live": state == "live_metadata",
             "detail": "Enrolled producer is alive with a fresh heartbeat. Task activity and terminal contents are unobserved."
             if state == "live_metadata" else "Producer liveness is unconfirmed. Unobserved coverage does not establish inactivity."}
    if row["heartbeat_at"] is not None and _date(row["heartbeat_at"]) <= instant:
        value["heartbeat_age_seconds"] = int((instant - _date(row["heartbeat_at"])).total_seconds())
    if row["privacy"] == "redacted-output":
        value.update(stream_id=row["activity"]["stream_id"], next_sequence=row["activity"]["last_sequence"] + 1,
                     published_events=row["activity"]["last_sequence"])
    if _session_lifetime(row):
        value.update(lifetime=dict(row["lifetime"]), lifetime_mode="until_exit")
        value["detail"] = ("Output observation lasts until this enrolled producer exits or is revoked. Reported output is untrusted."
                           if state == "live_metadata" else
                           "Session output is unavailable without a fresh verified producer heartbeat. Coverage is unknown.")
    return value


def register_terminal(project_root, *, provider, session_id, privacy, ttl_seconds=None, until_exit=False,
                      producer="self", home=None, now=None):
    """Enroll this producer (or the CLI's direct parent); never accepts a PID."""
    if type(until_exit) is not bool or (until_exit and (privacy != "redacted-output" or ttl_seconds is not None)):
        raise ValueError("Until-exit observation requires explicit redacted output without a fixed TTL")
    if not until_exit and ttl_seconds is None:
        ttl_seconds = 900
    if (not isinstance(provider, str) or provider not in PROVIDERS or not isinstance(session_id, str)
            or not _SESSION.fullmatch(session_id) or not isinstance(privacy, str) or privacy not in {"metadata", "redacted-output"}
            or (not until_exit and (type(ttl_seconds) is not int or not 1 <= ttl_seconds <= MAX_TTL_SECONDS))):
        raise ValueError("Explicit provider, bounded session ID, supported privacy and expiry are required")
    base, project = _home(home), _path(project_root)
    if project in {Path("/"), base}:
        raise ValueError("An exact project directory is required")
    instant, boot, mono = _clock(now)
    try:
        project_identity = _directory_identity(project)
        pid, caller = _caller(producer)
        process, image = _observed_process(pid, digest=True)
        process["executable_identity"] = image
        if int(process["process_start_unix_microseconds"]) > int(instant.timestamp() * 1000000):
            raise ValueError("Producer birth time is in the future")
        row = {"enrollment_id": str(uuid.uuid4()), "provider": provider, "session_id": session_id,
               "project_root": str(project), "project_identity": project_identity, "privacy": privacy,
               "process": process, "boot_id": boot, "monotonic_clock": _MONOTONIC_CLOCK,
               "registered_at": _iso(instant),
               "registered_monotonic_ns": str(mono), "heartbeat_at": None,
               "heartbeat_monotonic_ns": None, "heartbeat_sequence": 0, "revoked": False}
        if until_exit:
            row["lifetime"] = {"schema_version": 1, "mode": "producer_session"}
        else:
            row.update(ttl_seconds=ttl_seconds, expires_at=_iso(instant + timedelta(seconds=ttl_seconds)))
        if privacy == "redacted-output":
            from file_memory_terminal_activity import new_activity_ring
            row["activity"] = new_activity_ring()
        with _store(base, mutation=True) as storage:
            rows = storage.read()
            for existing in rows:
                if (not existing["revoked"] and _state(existing, instant, boot, mono, identity=False)
                        not in {"expired", "boot_changed"} and existing["process"] == process
                        and existing["project_root"] == str(project) and existing["provider"] == provider
                        and existing["session_id"] == session_id):
                    raise ValueError("This producer session is already enrolled; use its heartbeat or revoke it")
            if len(rows) >= MAX_ENROLLMENTS:
                rows = [item for item in rows if _state(item, instant, boot, mono, identity=False)
                        not in {"expired", "revoked", "boot_changed"}]
            if len(rows) >= MAX_ENROLLMENTS:
                raise ValueError("Terminal registry capacity has been reached")
            _revalidate_caller(producer, caller, process)
            if _directory_identity(project) != project_identity:
                raise ValueError("Project identity changed before enrollment")
            storage.write(rows + [row])
    except OSError as error:
        raise ValueError("Producer enrollment could not be recorded") from error
    value = _projection(row, "pending_heartbeat", instant)
    value.update(schema_version=1, summary="Producer enrolled for metadata only; a separate heartbeat is required."
                 if privacy == "metadata" else "Producer enrolled for bounded redacted output; nothing is captured automatically.")
    if until_exit:
        value["summary"] = "Output observation enrolled until this producer exits or is revoked; a fresh heartbeat is required."
    return value


def heartbeat_terminal(enrollment_id, *, producer="self", home=None, now=None):
    """Record a fresh signal only from the same actual producer/caller relationship."""
    try:
        if not _uuid(enrollment_id):
            raise ValueError("Invalid enrollment identifier")
    except (ValueError, AttributeError):
        raise ValueError("Invalid enrollment identifier")
    instant, boot, mono = _clock(now)
    base = _home(home)
    # A heartbeat cannot initialize a previously absent registry.
    with _store(base) as storage:
        storage.acquire()
        rows = storage.read()
        row = next((item for item in rows if item["enrollment_id"] == enrollment_id), None)
        if row is None:
            raise ValueError("Enrollment is unavailable; no heartbeat was recorded")
        state = _state(row, instant, boot, mono)
        if state not in {"pending_heartbeat", "stale", "live_metadata"}:
            raise ValueError("Enrollment identity or expiry is no longer valid")
        pid, caller = _caller(producer)
        if pid != row["process"]["process_id"]:
            raise ValueError("Only the enrolled producer may publish a heartbeat")
        _revalidate_caller(producer, caller, row["process"])
        if row["heartbeat_sequence"] > 0 and (mono <= int(row["heartbeat_monotonic_ns"])
                or instant <= _date(row["heartbeat_at"])):
            raise ValueError("Heartbeat clock must advance; replay was refused")
        if row["heartbeat_sequence"] >= 2147483647:
            raise ValueError("Heartbeat sequence capacity has been reached")
        if _directory_identity(Path(row["project_root"])) != row["project_identity"]:
            raise ValueError("Project identity changed before heartbeat publication")
        row.update(heartbeat_at=_iso(instant), heartbeat_monotonic_ns=str(mono),
                   heartbeat_sequence=row["heartbeat_sequence"] + 1)
        storage.write(rows)
    value = _projection(row, "live_metadata", instant)
    value.update(schema_version=1, summary="Producer heartbeat recorded. Task activity remains unobserved.")
    return value


def revoke_terminal(enrollment_id, *, home=None, now=None):
    """Explicit local operator revocation is irreversible for this enrollment ID."""
    try:
        if not _uuid(enrollment_id):
            raise ValueError("Invalid enrollment identifier")
    except (ValueError, AttributeError):
        raise ValueError("Invalid enrollment identifier")
    instant = _instant(now)
    with _store(_home(home)) as storage:
        storage.acquire()
        rows = storage.read()
        row = next((item for item in rows if item["enrollment_id"] == enrollment_id), None)
        if row is None:
            raise ValueError("Enrollment is unavailable")
        if not row["revoked"]:
            row["revoked"] = True
            storage.write(rows)
    value = _projection(row, "revoked", instant)
    value.update(schema_version=1, summary="Producer enrollment revoked. No terminal process was stopped or controlled.")
    return value


def terminal_observation_status(project_root, *, home=None, now=None):
    """Read bounded enrolled metadata only. Absence never triggers discovery."""
    instant = _instant(now)
    result = {"schema_version": 1, "generated_at": _iso(instant), "state": "not_enrolled", "sessions": [],
              "authority": "advisory", "executable": False, "transcript_read": False,
              "coverage": {"enrollment_limit": MAX_ENROLLMENTS, "heartbeat_fresh_seconds": HEARTBEAT_FRESH_SECONDS,
                           "unknown_coverage_is_inactivity": False, "automatic_discovery": False},
              "summary": "No terminal producers are enrolled for this project. Terminal coverage is unknown."}
    try:
        base, project = _home(home), _path(project_root)
        result["project_root"] = str(project)
        if project in {Path("/"), base}:
            raise ValueError("An exact project directory is required")
        _directory_identity(project)
        # Missing state is normal and read-only; do not create even a lock file.
        try:
            storage = _Store(base, create=False)
        except FileNotFoundError:
            return result
        try:
            rows = storage.read()
        finally:
            storage.close()
        rows = [row for row in rows if row["project_root"] == str(project)]
        if not rows:
            return result
        _, boot, mono = _clock(instant)
        for row in rows:
            result["sessions"].append(_projection(row, _state(row, instant, boot, mono), instant))
        live = sum(row["live"] for row in result["sessions"])
        result["state"] = "live_metadata" if live else "unconfirmed"
        result["summary"] = "{} enrolled producer(s); {} with verified identity and a fresh heartbeat. Task activity is unobserved.".format(len(rows), live)
        session_rows = [row for row in result["sessions"] if row.get("lifetime_mode") == "until_exit"
                        and row["state"] in {"pending_heartbeat", "stale", "live_metadata"}]
        if session_rows:
            result["summary"] += " {} output session(s) enrolled until exit or revocation; {} supplying fresh context.".format(
                len(session_rows), sum(row["live"] for row in session_rows))
    except (OSError, ValueError, TypeError, KeyError, UnicodeError, OverflowError, RecursionError):
        result.update(state="unavailable", sessions=[], summary="Terminal enrollment metadata is unavailable. Terminal coverage is unknown.")
    return result
