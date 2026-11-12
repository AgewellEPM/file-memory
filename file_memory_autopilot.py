"""Bounded, read-only LIST / Kist / Wheelspin status. No models or actions run."""
from __future__ import annotations

import ctypes
import hashlib
import json
import os
import re
import stat
import sys
import unicodedata
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional

from file_memory_video import redact_secrets

DEFAULT_PROJECT = "/Volumes/PRO-G40/kist-loops"
MAX_FILE = 512 * 1024
MAX_WORKER_JOURNAL = 1024 * 1024
MAX_TAIL = 64 * 1024
MAX_ROWS = 64
MAX_MISSIONS = 12
MAX_ITEMS = 12
DIRECTOR_FRESH_SECONDS = 20
ACTION_POLICY_SHA256 = "8cecae76de7d8285cfb3fddc1370fb1158558405b8ed22499fac076532728e58"
CLAIM_RECOVERY_POLICY_SHA256 = "4ca0a09931aa8e537f148481a9938d78852db5c81305d57b847d1145ca454af0"
_IDENTIFIER = re.compile(r"^[A-Za-z0-9_-]{1,100}$")
_ANSI = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07]*(?:\x07|\x1b\\))")


def _text(value: Any, limit: int = 220) -> str:
    if not isinstance(value, str):
        return ""
    value = _ANSI.sub("", value)
    value = re.sub(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----.*",
                   "[REDACTED SECRET]", value, flags=re.S)
    value = str(redact_secrets(value))
    value = "".join(" " if unicodedata.category(char) in {"Cc", "Cf"} else char for char in value)
    return " ".join(value.split())[:limit]


def _date(value: Any, *, local_legacy: bool = False) -> Optional[datetime]:
    try:
        if isinstance(value, str) and len(value) <= 64 and "T" in value:
            result = datetime.fromisoformat(value.replace("Z", "+00:00"))
            if result.tzinfo is None:
                if not local_legacy:
                    return None
                result = result.astimezone()
            return result.astimezone(timezone.utc)
        if type(value) in (int, float):
            return datetime.fromtimestamp(value, timezone.utc)
    except (ValueError, OverflowError, OSError):
        pass
    return None


def _iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat(timespec="seconds")


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def _json(raw: bytes) -> Any:
    def invalid_constant(_value):
        raise ValueError("invalid JSON number")
    return json.loads(raw, object_pairs_hook=_unique, parse_constant=invalid_constant)


def _directory(path: Path) -> bool:
    """Reject a symlink at any component, including an otherwise in-root link."""
    try:
        if not path.is_absolute() or ".." in path.parts:
            return False
        for component in [path] + list(path.parents):
            if not stat.S_ISDIR(component.lstat().st_mode):
                return False
        return True
    except OSError:
        return False


def _bytes(path: Path, *, tail: bool = False, maximum_bytes: int = MAX_FILE) -> tuple[Optional[bytes], str]:
    if not path.is_absolute() or ".." in path.parts:
        return None, "unavailable"
    descriptor = None
    parent = None
    try:
        # Walk through descriptors: a renamed/symlinked parent cannot redirect a read
        # after validation, and a genuinely absent configuration remains "missing".
        directory_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
        parent = os.open(path.anchor, directory_flags)
        for component in path.parts[1:-1]:
            child = os.open(component, directory_flags, dir_fd=parent)
            os.close(parent)
            parent = child
        descriptor = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
        before = os.fstat(descriptor)
        if (not stat.S_ISREG(before.st_mode) or before.st_uid != os.getuid()
                or before.st_nlink != 1 or before.st_mode & 0o022):
            return None, "unavailable"
        ceiling = 64 * 1024 * 1024 if tail else maximum_bytes
        if before.st_size > ceiling:
            return None, "unavailable"
        length = min(before.st_size, MAX_TAIL) if tail else before.st_size
        start = before.st_size - length
        os.lseek(descriptor, start, os.SEEK_SET)
        chunks = []
        remaining = length
        while remaining:
            chunk = os.read(descriptor, min(remaining, 16384))
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
        after = os.fstat(descriptor)
        named = os.stat(path.name, dir_fd=parent, follow_symlinks=False)
        identity = lambda info: (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns)
        if remaining or identity(before) != identity(after) or identity(after) != identity(named):
            return None, "unavailable"
        data = b"".join(chunks)
        if start:
            data = data.partition(b"\n")[2]  # discard the cut first row
        return data, "bounded" if start else "available"
    except FileNotFoundError:
        return None, "missing"
    except OSError:
        return None, "unavailable"
    finally:
        if descriptor is not None:
            os.close(descriptor)
        if parent is not None:
            os.close(parent)


def _object(path: Path, *, maximum_bytes: int = MAX_FILE) -> tuple[Optional[dict], str]:
    raw, state = _bytes(path, maximum_bytes=maximum_bytes)
    try:
        value = _json(raw) if raw is not None else None
        if value is not None and not isinstance(value, dict):
            return None, "unavailable"
        return value, state
    except (ValueError, UnicodeError, RecursionError):
        return None, "unavailable"


def _rows(path: Path) -> tuple[list[dict], str]:
    raw, state = _bytes(path, tail=True)
    if raw is None:
        return [], state
    lines = raw.splitlines()
    if raw and not raw.endswith(b"\n"):
        lines = lines[:-1]
        state = "bounded"
    result = []
    for line in lines[-MAX_ROWS:]:
        try:
            if len(line) > 16384:
                raise ValueError("large row")
            value = _json(line)
            if not isinstance(value, dict):
                raise ValueError("invalid row")
            result.append(value)
        except (ValueError, UnicodeError, RecursionError):
            state = "degraded"
    return result, state


def _children(path: Path, limit: int, *, directories: bool) -> list[Path]:
    if not _directory(path):
        return []
    result = []
    try:
        with os.scandir(path) as entries:
            for ordinal, entry in enumerate(entries):
                if ordinal >= 64:
                    break
                if entry.is_symlink():
                    continue
                if (entry.is_dir(follow_symlinks=False) if directories else entry.is_file(follow_symlinks=False)):
                    # mtime selects the bounded discovery window only. It is never
                    # exposed as an event time or admitted as heartbeat evidence.
                    result.append((entry.stat(follow_symlinks=False).st_mtime_ns, Path(entry.path)))
    except OSError:
        pass
    return [entry[1] for entry in sorted(result, key=lambda entry: (entry[0], entry[1].name), reverse=True)[:limit]]


def _process(pid: Any) -> Optional[dict]:
    """macOS read-only process identity. No subprocess, runtime or GUI is started."""
    if sys.platform != "darwin" or type(pid) is not int or not 1 <= pid <= 2_147_483_647:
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
        path = ctypes.create_string_buffer(4096)
        if info.pid != pid or info.uid != os.getuid() or lib.proc_pidpath(pid, path, len(path)) <= 0:
            return None
        return {"process_id": pid, "executable": os.fsdecode(path.value),
                "process_start_unix_microseconds": str(info.start_seconds * 1_000_000 + info.start_microseconds)}
    except (OSError, AttributeError, ValueError):
        return None


def _item(identity: str, title: Any, detail: Any, source: str, state: str,
          updated: Optional[datetime] = None) -> dict:
    value = {"id": _text(identity, 180), "title": _text(title, 160) or "Saved activity",
             "detail": _text(detail, 320), "source": source, "state": state}
    if updated is not None:
        value["updated_at"] = _iso(updated)
    return value


def _source(identity: str, label: str, state: str, detail: str,
            updated: Optional[datetime] = None) -> dict:
    value = {"id": identity, "label": label, "state": state, "detail": _text(detail, 320)}
    if updated is not None:
        value["updated_at"] = _iso(updated)
    return value


def _probe(probe: Callable, pid: Any) -> Optional[dict]:
    if type(pid) is not int or not 1 <= pid <= 2_147_483_647:
        return None
    try:
        value = probe(pid)
        return value if isinstance(value, dict) else None
    except (OSError, ValueError, RuntimeError):
        return None


def _valid_time(value: Any, now: datetime, *, legacy: bool = False) -> Optional[datetime]:
    observed = _date(value, local_legacy=legacy)
    return observed if observed is not None and observed <= now else None


def _list_memory(project: Path, now: datetime, result: dict, *, home=None) -> None:
    observations, health = _rows(project / ".kist/learning/list-observations-v1.jsonl")
    accepted = []
    for row in observations:
        try:
            body = row.get("body")
            if not isinstance(body, str) or len(body) > 16384:
                continue
            observation = _json(body.encode("utf-8"))
            if not isinstance(observation, dict):
                continue
            at = _valid_time(observation.get("observed_at"), now)
            summary = observation.get("summary")
            source = observation.get("source_uri")
            path = observation.get("source_path")
            if (at is None or (now - at).total_seconds() > 7 * 86400
                    or observation.get("authority") != "advisory" or observation.get("executable") is not False
                    or observation.get("actor_attribution") != "unknown" or not isinstance(summary, str)
                    or not isinstance(source, str) or not source.startswith("list://")
                    or not isinstance(path, str) or not (path == str(project) or path.startswith(str(project) + "/"))
                    or ".." in Path(path).parts or row.get("source") != source
                    or observation.get("content_sha256") != hashlib.sha256(summary.encode()).hexdigest()):
                continue
            accepted.append(_item("list:" + str(row.get("id", "")), summary,
                                  "Saved project observation; actor unknown.", "list", "observed", at))
        except (ValueError, UnicodeError, RecursionError):
            continue
    result["recent_activity"].extend(accepted[-6:])
    latest = max((_date(item["updated_at"]) for item in accepted), default=None)
    result["sources"].append(_source("list-memory", "LIST learning", "observed" if accepted else health,
                                      "{} recent observations in the bounded reading window.".format(len(accepted)), latest))
    from file_memory_suggestion_inbox import add_project_suggestions
    add_project_suggestions(project, now, result, home=home)


def _plan(project: Path, now: datetime, result: dict) -> None:
    plan, health = _object(project / ".kist/plan.json")
    tasks = plan.get("tasks") if plan else None
    if not isinstance(tasks, list) or len(tasks) > 1000:
        result["sources"].append(_source("kist-plan", "Kist project plan", health if plan is None else "unavailable",
                                          "No readable plan for this project."))
        return
    for task in tasks[:64]:
        if not isinstance(task, dict):
            continue
        raw_at = task.get("updatedAt", task.get("startedAt"))
        at = _valid_time(raw_at, now)
        if raw_at is not None and at is None:
            continue
        status = task.get("status")
        if not isinstance(status, str) or status not in {"todo", "inProgress", "done"}:
            continue
        item = _item("kist-plan:" + str(task.get("id", "")), task.get("title"),
                     "Saved task; live execution has not been confirmed. " + _text(task.get("detail")),
                     "kist-plan", "unconfirmed" if status == "inProgress" else "pending", at)
        if status == "done":
            item["state"] = "recorded_done"
            item["detail"] = "Plan marks this done; a verified completion receipt has not been checked here."
            result["recent_activity"].append(item)
        else:
            result["next_actions"].append(item)
    result["sources"].append(_source("kist-plan", "Kist project plan", "observed",
                                      "{} saved tasks. Plan status alone does not establish running work.".format(len(tasks))))


def _runtime(home: Path, now: datetime, probe: Callable, result: dict) -> None:
    heartbeat, health = _object(home / ".kist/runtime/heartbeat.json")
    at = _valid_time(heartbeat.get("at"), now) if heartbeat else None
    if at is None:
        result["sources"].append(_source("kist-runtime", "Kist heartbeat", health if heartbeat is None else "unavailable",
                                          "No valid runtime heartbeat is available."))
        return
    age = max(0, (now - at).total_seconds())
    interval = heartbeat.get("intervalSeconds", 300)
    interval = interval if type(interval) is int and 1 <= interval <= 3600 else 300
    fresh = age <= max(900, interval * 2)
    pid = heartbeat.get("processId")
    process = _probe(probe, pid)
    state = "fresh" if fresh and process else "stale" if not fresh else "unconfirmed"
    if heartbeat.get("state") == "error":
        state = "error"
    detail = "Runtime checked in {} seconds ago. This does not confirm an active task.".format(int(age))
    result["heartbeat"] = {"state": state, "updated_at": _iso(at), "age_seconds": round(age, 1), "detail": detail}
    result["sources"].append(_source("kist-runtime", "Kist heartbeat", state, detail, at))


def _stop_hooks(home: Path, project: Path, now: datetime, result: dict) -> None:
    paths = _children(home / ".list/autopilot/log", 12, directories=False)
    count = 0
    for path in paths:
        if path.suffix != ".jsonl":
            continue
        rows, _health = _rows(path)
        for row in rows[-8:]:
            cwd = row.get("cwd")
            if not isinstance(cwd, str) or not (cwd == str(project) or cwd.startswith(str(project) + "/")) or ".." in Path(cwd).parts:
                continue
            at = _valid_time(row.get("ts"), now, legacy=True)
            if at is None:
                continue
            count += 1
            result["recent_activity"].append(_item("stop:" + str(row.get("session", "")) + ":" + _iso(at),
                                                    "Terminal suggestion saved", row.get("suggestion") or row.get("note"),
                                                    "list-stop-hook", "suggested", at))
    result["sources"].append(_source("list-stop-hooks", "Terminal observations", "observed" if count else "idle",
                                      "{} project suggestions found; suggestions were not sent.".format(count)))


def _uuid_key(value: Any) -> Optional[str]:
    if not isinstance(value, str) or len(value) != 36:
        return None
    try:
        return str(uuid.UUID(value))
    except ValueError:
        return None


def _worker_journal(path: Path, now: datetime) -> tuple[Optional[dict], str]:
    """Read the worker's 1 MiB journal without creating its lock or any sidecar.

    This is a bounded status projection, not the worker's authorization or
    acceptance validator. Cross-record joins prevent saved claims alone from
    being presented as current work.
    """
    journal, health = _object(path, maximum_bytes=MAX_WORKER_JOURNAL)
    if journal is None:
        return None, health
    limits = journal.get("limits")
    if (type(journal.get("schemaVersion")) is not int or journal["schemaVersion"] != 1
            or not isinstance(limits, dict)):
        return None, "unavailable"
    for key, ceiling in (("missionSeconds", 1800), ("claudeTurnsPerMission", 8), ("claudeTurnsPerDay", 24)):
        if type(limits.get(key)) is not int or not 1 <= limits[key] <= ceiling:
            return None, "unavailable"
    if type(limits.get("paidAPIMicroUSDPerDay")) is not int or limits["paidAPIMicroUSDPerDay"] != 0:
        return None, "unavailable"
    for key, ceiling in (("requests", 512), ("claims", 512), ("controls", 64), ("turnReservations", 4096)):
        if not isinstance(journal.get(key), list) or len(journal[key]) > ceiling:
            return None, "unavailable"
    requests, claims = {}, {}
    for kind, destination, states in (("requests", requests, {"queued", "claimed", "cancelled", "expired"}),
                                      ("claims", claims, {"active", "unknown", "executedUnverified", "paused", "stopped", "failed", "reconciled"})):
        for row in journal[kind]:
            identity = _uuid_key(row.get("id")) if isinstance(row, dict) else None
            status = row.get("status" if kind == "requests" else "outcome") if isinstance(row, dict) else None
            if (identity is None or identity in destination or not isinstance(status, str) or status not in states
                    or not isinstance(row.get("missionID"), str) or not _IDENTIFIER.fullmatch(row["missionID"])
                    or not isinstance(row.get("goalDigest"), str) or not re.fullmatch(r"[a-f0-9]{64}", row["goalDigest"])
                    or not isinstance(row.get("packetDirectory"), str) or len(row["packetDirectory"]) > 4096):
                return None, "unavailable"
            at = _valid_time(row.get("createdAt" if kind == "requests" else "claimedAt"), now)
            if at is None:
                return None, "unavailable"
            destination[identity] = row
    reservations = {}
    for row in journal["turnReservations"]:
        identity = _uuid_key(row.get("claimID")) if isinstance(row, dict) else None
        at = _valid_time(row.get("createdAt"), now) if isinstance(row, dict) else None
        if identity not in claims or at is None or row.get("day") != at.date().isoformat():
            return None, "unavailable"
        reservations[identity] = reservations.get(identity, 0) + 1
    for identity, claim in claims.items():
        request = requests.get(_uuid_key(claim.get("requestID")))
        start, deadline = _date(claim.get("claimedAt")), _date(claim.get("deadline"))
        if (request is None or request["status"] != "claimed" or _uuid_key(request.get("claimID")) != identity
                or _uuid_key(claim.get("workerID")) is None
                or any(claim.get(key) != request.get(key) for key in ("missionID", "goalDigest", "packetDirectory"))
                or deadline is None or start is None or not 0 <= (deadline - start).total_seconds() <= 1800
                or type(claim.get("turnsReserved")) is not int or not 0 <= claim["turnsReserved"] <= 8
                or claim["turnsReserved"] != reservations.get(identity, 0)):
            return None, "unavailable"
    if sum(claim["outcome"] == "active" for claim in claims.values()) > 1:
        return None, "unavailable"
    return {"limits": limits, "claims": claims, "requests": requests,
            "claim_recoveries": journal.get("claimRecoveries", [])}, "available"


def _claim_recovery_summary(value: Any, journal: dict, root: Path, now: datetime) -> Optional[dict]:
    """Corroborate the live worker's display counts with bounded journal metadata.

    The worker owns full canonical claim-hash and action-ledger validation. This
    reader does not mint recovery evidence or independently authorize admission.
    A malformed optional projection never subtracts historical uncertainty.
    """
    keys = {"schemaVersion", "policySHA256", "historicalUnknownClaims", "effectiveUnresolvedClaims",
            "verifiedNeverStartedClaims", "accepted", "hardContainment", "externalRollbackWitness"}
    if (not isinstance(value, dict) or set(value) != keys
            or type(value["schemaVersion"]) is not int or value["schemaVersion"] != 1
            or value["policySHA256"] != CLAIM_RECOVERY_POLICY_SHA256
            or any(value[key] is not False for key in ("accepted", "hardContainment", "externalRollbackWitness"))):
        return None
    names = ("historicalUnknownClaims", "effectiveUnresolvedClaims", "verifiedNeverStartedClaims")
    if any(type(value[key]) is not int or not 0 <= value[key] <= 512 for key in names):
        return None
    historical, effective, verified = (value[key] for key in names)
    claims = journal["claims"]
    if (historical != sum(claim["outcome"] in {"unknown", "reconciled"} for claim in claims.values())
            or effective + verified != historical):
        return None
    evidence_rows = journal["claim_recoveries"]
    if not isinstance(evidence_rows, list) or len(evidence_rows) != verified or len(evidence_rows) > 512:
        return None
    try:
        root_stat = root.lstat()
    except OSError:
        return None
    evidence_keys = {"schemaVersion", "recoveryID", "claimID", "originalClaimSHA256", "originSHA256", "policySHA256",
                     "recordedAt", "formerWorker", "modelTurnsReserved", "actionReservations", "runtimeNeverEntered",
                     "requestReplayed", "budgetsRefunded", "accepted", "hardContainment", "externalRollbackWitness"}
    origin_keys = {"schemaVersion", "policySHA256", "workerID", "processID", "processStartUnixMicroseconds",
                   "executablePath", "bootID", "storePath", "storeDevice", "storeInode"}
    seen_claims, seen_recoveries = set(), set()
    def decimal(raw):
        return (isinstance(raw, str) and re.fullmatch(r"[1-9][0-9]{0,19}", raw) is not None
                and int(raw) <= 18446744073709551615)
    for evidence in evidence_rows:
        if not isinstance(evidence, dict) or set(evidence) != evidence_keys:
            return None
        claim_id, recovery_id = _uuid_key(evidence["claimID"]), _uuid_key(evidence["recoveryID"])
        claim = claims.get(claim_id)
        recorded = _valid_time(evidence["recordedAt"], now)
        if (claim_id is None or recovery_id is None or claim_id in seen_claims or recovery_id in seen_recoveries
                or claim is None or claim["outcome"] != "unknown" or claim["turnsReserved"] != 0
                or claim.get("runtimeEnteredAt") is not None
                or type(evidence["schemaVersion"]) is not int or evidence["schemaVersion"] != 1
                or evidence["policySHA256"] != CLAIM_RECOVERY_POLICY_SHA256
                or recorded is None or recorded < _date(claim["claimedAt"])
                or any(type(evidence[key]) is not int or evidence[key] != 0
                       for key in ("modelTurnsReserved", "actionReservations"))
                or evidence["runtimeNeverEntered"] is not True
                or any(evidence[key] is not False for key in
                       ("requestReplayed", "budgetsRefunded", "accepted", "hardContainment", "externalRollbackWitness"))
                or any(not isinstance(evidence[key], str) or not re.fullmatch(r"[a-f0-9]{64}", evidence[key])
                       for key in ("originalClaimSHA256", "originSHA256"))):
            return None
        origin = claim.get("origin")
        if (not isinstance(origin, dict) or set(origin) != origin_keys
                or type(origin["schemaVersion"]) is not int or origin["schemaVersion"] != 1
                or origin["policySHA256"] != CLAIM_RECOVERY_POLICY_SHA256
                or _uuid_key(origin["workerID"]) != _uuid_key(claim["workerID"])
                or type(origin["processID"]) is not int or not 1 < origin["processID"] <= 2147483647
                or not decimal(origin["processStartUnixMicroseconds"]) or _uuid_key(origin["bootID"]) is None
                or not isinstance(origin["executablePath"], str) or not origin["executablePath"].startswith("/")
                or any(0xD800 <= ord(char) <= 0xDFFF for char in origin["executablePath"])
                or len(origin["executablePath"].encode("utf-8")) > 4096
                or origin["storePath"] != str(root) or origin["storeDevice"] != str(root_stat.st_dev)
                or origin["storeInode"] != str(root_stat.st_ino)):
            return None
        former = evidence["formerWorker"]
        if (not isinstance(former, dict) or not {"basis", "observedBootID"} <= former.keys()
                or former.keys() - {"basis", "observedBootID", "observedProcessStartUnixMicroseconds"}
                or not isinstance(former["basis"], str) or former["basis"] not in {"pidAbsent", "pidReused", "priorBootEnded"}
                or _uuid_key(former["observedBootID"]) is None):
            return None
        same_boot = _uuid_key(former["observedBootID"]) == _uuid_key(origin["bootID"])
        birth = former.get("observedProcessStartUnixMicroseconds")
        if former["basis"] == "pidReused":
            if not same_boot or not decimal(birth) or birth == origin["processStartUnixMicroseconds"]:
                return None
        elif birth is not None or same_boot != (former["basis"] == "pidAbsent"):
            return None
        seen_claims.add(claim_id)
        seen_recoveries.add(recovery_id)
    return {"historical_unknown_claims": historical, "effective_unresolved_claims": effective,
            "verified_never_started_claims": verified, "evidence_state": "runtime_reported",
            "policy_sha256": CLAIM_RECOVERY_POLICY_SHA256, "accepted": False,
            "hard_containment": False, "external_rollback_witness": False}


def _worker_mission(home: Path, project: Optional[Path], now: datetime, beat: dict,
                    projection: dict, journal: dict) -> Optional[tuple]:
    """Join active worker, operator request, claim, packet, state and exact goal."""
    identity = _uuid_key(beat.get("active_claim_id"))
    current = projection.get("current")
    claim = journal["claims"].get(identity)
    if (identity is None or claim is None or claim["outcome"] != "active"
            or _uuid_key(claim["workerID"]) != _uuid_key(beat["worker_id"])
            or not isinstance(current, dict) or _uuid_key(current.get("claimID")) != identity
            or current.get("packetDirectory") != claim["packetDirectory"]):
        return None
    packet = home / "Library/Application Support/BuildRoulette/Missions" / claim["missionID"]
    if claim["packetDirectory"] != str(packet) or not _directory(packet):
        return None
    blueprint, _ = _object(packet / "blueprint.json")
    saved, _ = _object(packet / "DIRECTOR_STATE.json")
    state = current.get("state")
    if not isinstance(state, dict) or blueprint is None or saved is None:
        return None
    at = _valid_time(state.get("last_updated_at"), now)
    stages = blueprint.get("stages")
    state_keys = ("mission_id", "goal_digest", "run_id", "status", "current_stage", "current_attempt", "last_updated_at", "completed_stages")
    if (at is None or at < _date(claim["claimedAt"])
            or _uuid_key(state.get("run_id")) is None
            or any(state.get(key) != saved.get(key) for key in state_keys)
            or state.get("mission_id") != claim["missionID"] or blueprint.get("id") != claim["missionID"]
            or state.get("goal_digest") != claim["goalDigest"] or blueprint.get("goalDigest") != claim["goalDigest"]
            or not isinstance(state.get("status"), str) or state["status"] not in {"preflighting", "running", "pausing", "stopping"}
            or type(state.get("current_stage")) is not int or not 0 <= state["current_stage"] <= 1000
            or type(state.get("current_attempt")) is not int or not 0 <= state["current_attempt"] <= 1000
            or not isinstance(stages, list) or not 1 <= len(stages) <= 64):
        return None
    stage_ids = [stage.get("id") for stage in stages if isinstance(stage, dict)]
    if (len(stage_ids) != len(stages) or any(type(value) is not int or not 0 <= value <= 1000 for value in stage_ids)
            or len(set(stage_ids)) != len(stage_ids) or state["current_stage"] not in stage_ids):
        return None
    completed = state.get("completed_stages", [])
    if (not isinstance(completed, list) or len(completed) > len(stage_ids)
            or any(type(value) is not int or value not in stage_ids for value in completed)
            or len(set(completed)) != len(completed)):
        return None
    stage = next(stage for stage in stages if stage["id"] == state["current_stage"])
    workspace = packet / "Workspace"
    return claim, state, stage, workspace, project == workspace and _directory(workspace)


def _action_summary(value: Any) -> Optional[dict]:
    """Validate only the worker's small public projection, never private action bodies.

    These are runtime-reported global counters and metadata. They do not join an
    individual action to the selected project or establish execution/acceptance.
    """
    required = {"schemaVersion", "policySHA256", "actionsPerMission", "actionsPerDay",
                "totalReserved", "unresolvedActions"}
    optional = {prefix + suffix for prefix in ("current", "last")
                for suffix in ("ActionID", "Operation", "Scope", "State", "PolicySHA256")}
    if (not isinstance(value, dict) or not required <= value.keys() or value.keys() - required - optional
            or type(value.get("schemaVersion")) is not int or value["schemaVersion"] != 1
            or value.get("policySHA256") != ACTION_POLICY_SHA256):
        return None
    for key, expected in (("actionsPerMission", 64), ("actionsPerDay", 256)):
        if type(value.get(key)) is not int or value[key] != expected:
            return None
    if (type(value.get("totalReserved")) is not int or not 0 <= value["totalReserved"] <= 4096
            or type(value.get("unresolvedActions")) is not int
            or not 0 <= value["unresolvedActions"] <= value["totalReserved"]):
        return None
    summary = {"state": "runtime_reported", "policy_sha256": ACTION_POLICY_SHA256,
               "actions_per_mission": 64, "actions_per_day": 256,
               "total_reserved": value["totalReserved"], "unresolved_actions": value["unresolvedActions"],
               "hard_containment": False, "acceptance_verified": False}
    # New writers report each record's own policy. Older writers omit this
    # extension entirely. Do not accept a partial new projection or interpret
    # another broker's actions using the legacy configured-Kist policy field.
    record_policies = bool({"currentPolicySHA256", "lastPolicySHA256"} & value.keys())
    for prefix, destination in (("current", "current_action"), ("last", "last_action")):
        keys = {prefix + suffix for suffix in ("ActionID", "Operation", "Scope", "State")}
        present = keys & value.keys()
        policy_key = prefix + "PolicySHA256"
        if policy_key in value and not present:
            return None
        if present:
            identity = _uuid_key(value.get(prefix + "ActionID"))
            state = value.get(prefix + "State")
            states = {"reserved", "dispatched", "unknown"} if prefix == "current" else {
                "reserved", "dispatched", "unknown", "observed", "denied"}
            if (present != keys or identity is None
                    or record_policies and value.get(policy_key) != ACTION_POLICY_SHA256
                    or value.get(prefix + "Operation") not in (
                        "read_file", "list_directory", "replace_file", "make_directory", "check")
                    or value.get(prefix + "Scope") not in ("source", "workspace", "packet")
                    or not isinstance(state, str) or state not in states):
                return None
            summary[destination] = {"id": identity, "operation": value[prefix + "Operation"],
                                    "scope": value[prefix + "Scope"], "state": state}
            if record_policies:
                summary[destination]["policy_sha256"] = value[policy_key]
    if (bool(value["unresolvedActions"]) != ("current_action" in summary)
            or bool(value["totalReserved"]) != ("last_action" in summary)):
        return None
    current, last = summary.get("current_action"), summary.get("last_action")
    if (current and last and current["id"] == last["id"] and current != last):
        return None
    if last and last["state"] in {"reserved", "dispatched", "unknown"} and current != last:
        return None
    return summary


def _show_worker_actions(summary: Optional[dict], present: bool, worker: dict,
                         result: dict, at: Optional[datetime]) -> None:
    if summary is None:
        if present:
            result["sources"].append(_source("worker-actions", "Host action limits", "unavailable",
                "No fresh, identity-bound action summary matches the installed protocol. Per-action caps are unconfirmed."))
        return
    worker["host_actions"] = summary
    result["sources"].append(_source("worker-actions", "Host action limits", "runtime_reported",
        "Worker reports 64 actions/mission; 256/day; {} total reserved; {} unresolved. Each read, write and check consumes a reservation. Completion and hard containment remain unverified.".format(
            summary["total_reserved"], summary["unresolved_actions"]), at))
    current = summary.get("current_action")
    if current:
        needs_review = current["state"] == "unknown" or worker["state"] == "idle"
        detail = "Runtime-reported global action {}: {} in {}; {}. No selected-project execution is inferred.".format(
            current["id"], current["operation"], current["scope"], current["state"])
        result["sources"].append(_source("worker-current-action", "Unresolved host action",
            "review_required" if needs_review else "runtime_reported", detail, at))
        worker["recovery"]["unresolved_actions"] = summary["unresolved_actions"]
        if needs_review:
            worker["recovery"]["state"] = "review_required"
            result["blockers"].append("Worker reports {} unresolved host action(s); recovery review is required before any replay.".format(
                summary["unresolved_actions"]))
    last = summary.get("last_action")
    if last and last != current:
        result["sources"].append(_source("worker-last-action", "Latest host action", "runtime_reported",
            "Runtime-reported global action {}: {} in {}; {}. An observed action is not mission acceptance.".format(
                last["id"], last["operation"], last["scope"], last["state"]), at))


def _worker(home: Path, project: Optional[Path], now: datetime, probe: Callable, result: dict) -> None:
    root = home / "Library/Application Support/BuildRoulette/Worker"
    beat, beat_health = _object(root / "WORKER_HEARTBEAT.json", maximum_bytes=4096)
    projection, projection_health = _object(root / "WORKER_STATUS.json", maximum_bytes=262144)
    journal, journal_health = _worker_journal(root / "journal.json", now)
    worker = {"state": "unknown", "process_verified": False, "project_work_verified": False,
              "explicit_mission_execution": False, "desktop": False, "model_initiative": False,
              "per_action_caps": False, "limits": None, "recovery": {"state": "unknown", "unknown_claims": None}}
    result["worker"] = worker
    detail = "No fresh, matching persistent worker identity. Saved work is not proof of a running task."
    at = _valid_time(beat.get("updated_at"), now) if beat else None
    shape = (beat and projection and isinstance(projection.get("heartbeat"), dict)
             and json.dumps(projection["heartbeat"], sort_keys=True) == json.dumps(beat, sort_keys=True)
             and type(beat.get("schema_version")) is int and beat["schema_version"] == 1
             and beat.get("executor") == "BuildRoulette" and _uuid_key(beat.get("worker_id")) is not None
             and type(beat.get("heartbeat_interval_seconds")) is int and beat["heartbeat_interval_seconds"] == 5
             and isinstance(beat.get("status"), str) and beat["status"] in {"idle", "working", "stopping"}
             and at is not None and 0 <= (now - at).total_seconds() <= DIRECTOR_FRESH_SECONDS)
    if shape:
        pid, birth = beat.get("process_id"), beat.get("process_start_unix_microseconds")
        process = _probe(probe, pid)
        matched = (isinstance(birth, str) and birth.isdigit() and 1 <= len(birth) <= 20 and int(birth) > 0
                   and process and process.get("process_id") == pid and process.get("process_start_unix_microseconds") == birth
                   and process.get("executable") == str(home / "FortuneWheel/dist/FortuneWheel.app/Contents/MacOS/FortuneWheel"))
        if matched:
            worker.update(process_verified=True, state=beat["status"], updated_at=_iso(at),
                          age_seconds=round((now - at).total_seconds(), 1))
            detail = "Worker process verified. Idle; no active mission." if beat["status"] == "idle" else "Worker process verified. Active mission details are unconfirmed."
            active_id = beat.get("active_claim_id")
            if beat["status"] == "idle" and (active_id is not None or
                    journal and any(claim["outcome"] == "active" for claim in journal["claims"].values())):
                worker["state"] = "unknown"
                detail = "Worker process verified, but idle status conflicts with an active claim."
            elif beat["status"] in {"working", "stopping"}:
                joined = _worker_mission(home, project, now, beat, projection, journal) if journal else None
                if joined:
                    claim, state, stage, workspace, in_project = joined
                    worker["explicit_mission_execution"] = True
                    worker["project_work_verified"] = in_project
                    worker["mission"] = {"mission_id": claim["missionID"], "run_id": state["run_id"],
                        "stage_id": state["current_stage"], "stage_title": _text(stage.get("title")),
                        "state": state["status"], "authority": "advisory", "accepted": False}
                    detail = "Worker is {} on an explicitly queued mission in {}. {}".format(
                        beat["status"], workspace, "Selected project matched." if in_project else "Separate workspace; no selected-project task asserted.")
                    if in_project:
                        result["current_work"].append(_item(
                            "wheelspin:" + claim["missionID"] + ":" + state["run_id"], stage.get("title"),
                            "Explicitly queued Build Roulette mission. Live execution observed; completion is unverified.",
                            "Build Roulette worker", "running", at))
                else:
                    worker["state"] = "unknown"
    elif beat_health == "available" or projection_health == "available":
        detail = "Worker status is stale, mismatched or unverified; current work is unknown."
    actions = (_action_summary(projection.get("hostActions"))
               if projection and journal and worker["process_verified"] and worker["state"] != "unknown" else None)
    worker["per_action_caps"] = actions is not None
    result["sources"].append(_source("worker-service", "Worker service", worker["state"], detail,
                                      at if worker["process_verified"] else None))
    if worker["process_verified"]:
        result["heartbeat"] = {"state": "fresh", "updated_at": worker["updated_at"],
                               "age_seconds": worker["age_seconds"],
                               "detail": "Persistent worker checked in {} seconds ago. {}".format(int(worker["age_seconds"]), detail)}
    if journal:
        limits = journal["limits"]
        worker["limits"] = {"mission_seconds": limits["missionSeconds"], "claude_turns_per_mission": limits["claudeTurnsPerMission"],
                            "claude_turns_per_day": limits["claudeTurnsPerDay"], "paid_api_micro_usd_per_day": 0}
        unknown = sum(claim["outcome"] in {"unknown", "reconciled"} for claim in journal["claims"].values())
        worker["recovery"] = {"state": "review_required" if unknown else "clear", "unknown_claims": unknown}
        recovery = (_claim_recovery_summary(projection.get("claimRecovery"), journal, root, now)
                    if projection and worker["process_verified"] and worker["state"] != "unknown" else None)
        unresolved_claims = unknown
        if recovery is not None:
            worker["recovery"].update(recovery)
            unresolved_claims = recovery["effective_unresolved_claims"]
            worker["recovery"]["state"] = "review_required" if unresolved_claims else "clear"
        duration = ("{} minutes".format(limits["missionSeconds"] // 60) if limits["missionSeconds"] % 60 == 0
                    else "{} seconds".format(limits["missionSeconds"]))
        authority = ("Host action caps reported separately; no desktop authority or model initiative."
                     if actions else "Process-turn limits only; no per-action cap, desktop authority or model initiative.")
        result["sources"].append(_source("worker-limits", "Worker limits", "recorded",
            "{} Claude turns/mission; {}/day; {}/mission; paid API $0/day. {}".format(
                limits["claudeTurnsPerMission"], limits["claudeTurnsPerDay"], duration, authority)))
        if recovery is not None and unknown:
            result["sources"].append(_source("worker-recovery", "Worker recovery",
                "review_required" if unresolved_claims else "history_retained",
                "Worker reports {} retained unknown/reconciled claim(s): {} verified never started; {} still block new requests. History and charges remain; no replay or completion is inferred.".format(
                    unknown, recovery["verified_never_started_claims"], unresolved_claims), at))
        elif unknown:
            result["sources"].append(_source("worker-recovery", "Worker recovery", "unknown",
                "{} interrupted unknown/reconciled claim(s) remain unresolved. No fresh, corroborated recovery summary clears them; no completion or replay is inferred.".format(unknown)))
        elif projection and "claimRecovery" in projection and recovery is None:
            result["sources"].append(_source("worker-recovery", "Worker recovery", "unavailable",
                "Recovery projection is unavailable or uncorroborated. No admission or completion is established."))
        if unresolved_claims:
            result["blockers"].append("Worker recovery has {} unresolved claim(s); operator reconciliation is required.".format(unresolved_claims))
    else:
        result["sources"].append(_source("worker-limits", "Worker limits", journal_health,
            "Worker journal is unavailable; limits and recovery claims cannot be verified."))
    _show_worker_actions(actions, bool(projection and "hostActions" in projection), worker, result,
                         at if worker["process_verified"] else None)
    from file_memory_worker_recovery_review import worker_recovery_review
    result["recovery_review"] = worker_recovery_review(
        projection.get("actionReview") if projection else None, worker=worker, journal=journal, now=now)


def _wheelspin(home: Path, now: datetime, probe: Callable, result: dict) -> None:
    root = home / "Library/Application Support/BuildRoulette/Missions"
    installed_executable = str(home / "FortuneWheel/dist/FortuneWheel.app/Contents/MacOS/FortuneWheel")
    missions = _children(root, MAX_MISSIONS, directories=True)
    candidates = []
    for mission in missions:
        if not _IDENTIFIER.fullmatch(mission.name):
            continue
        state, _ = _object(mission / "DIRECTOR_STATE.json")
        blueprint, _ = _object(mission / "blueprint.json")
        if not state or not blueprint:
            continue
        at = _valid_time(state.get("last_updated_at"), now)
        run_id = state.get("run_id")
        stages = blueprint.get("stages")
        digest = state.get("goal_digest")
        try:
            uuid.UUID(run_id) if isinstance(run_id, str) else None
        except ValueError:
            continue
        if (at is None or state.get("mission_id") != mission.name or blueprint.get("id") != mission.name
                or not isinstance(state.get("status"), str)
                or state["status"] not in {"idle", "preflighting", "running", "pausing", "paused", "stopping", "stopped", "completed", "failed"}
                or not isinstance(digest, str) or not re.fullmatch(r"[a-f0-9]{64}", digest)
                or digest != blueprint.get("goalDigest")
                or not isinstance(run_id, str) or not _IDENTIFIER.fullmatch(run_id)
                or type(state.get("current_stage")) is not int or not 0 <= state["current_stage"] <= 1000
                or type(state.get("current_attempt")) is not int or not 0 <= state["current_attempt"] <= 1000
                or not isinstance(stages, list) or len(stages) > 64):
            continue
        stage_ids = [row.get("id") for row in stages if isinstance(row, dict)]
        if (len(stage_ids) != len(stages) or any(type(value) is not int or not 0 <= value <= 1000 for value in stage_ids)
                or len(set(stage_ids)) != len(stage_ids)
                or (state["status"] != "completed" and state["current_stage"] not in stage_ids)):
            continue
        completed = state.get("completed_stages", [])
        if (not isinstance(completed, list) or len(completed) > len(stage_ids)
                or any(type(value) is not int or value not in stage_ids for value in completed)
                or len(set(completed)) != len(completed)):
            continue
        candidates.append((at, mission, state, blueprint, stages))
    assessed = []
    # Examine every heartbeat in the bounded candidate window before choosing a saved
    # mission. A recently saved idle mission must not conceal an older active run.
    for candidate in sorted(candidates, key=lambda row: row[0], reverse=True):
        at, mission, state, blueprint, stages = candidate
        heartbeat, _ = _object(mission / "DIRECTOR_HEARTBEAT.json")
        beat_at = _valid_time(heartbeat.get("updated_at"), now) if heartbeat else None
        active = False
        if (heartbeat and beat_at and type(heartbeat.get("schema_version")) is int and heartbeat["schema_version"] == 1
                and heartbeat.get("executor") == "BuildRoulette"
                and type(heartbeat.get("current_stage")) is int and type(heartbeat.get("current_attempt")) is int
                and 0 <= (now - beat_at).total_seconds() <= DIRECTOR_FRESH_SECONDS
                and state.get("status") in {"running", "preflighting", "pausing", "stopping"}
                and all(heartbeat.get(key) == state.get(key) for key in (
                    "mission_id", "run_id", "status", "current_stage", "current_attempt", "goal_digest"))):
            pid = heartbeat.get("process_id")
            birth = heartbeat.get("process_start_unix_microseconds")
            process = _probe(probe, pid)
            active = bool(isinstance(birth, str) and birth.isdigit() and len(birth) <= 20 and process
                          and process.get("process_id") == pid
                          and process.get("process_start_unix_microseconds") == birth
                          and process.get("executable") == installed_executable)
        assessed.append((candidate, active, beat_at))
    live = [row for row in assessed if row[1]]
    saved = [row for row in assessed if not row[1]][:1]
    for candidate, active, beat_at in live + saved:
        at, mission, state, blueprint, stages = candidate
        run_id = state["run_id"]
        stage = next((row for row in stages if row["id"] == state["current_stage"]), {})
        completed = state.get("completed_stages", [])
        title = stage.get("title") or blueprint.get("goal") or "Wheelspin mission"
        detail = "Separate Build Roulette mission {}. Workspace: {}. No Kist mission receipt. {}".format(
            mission.name, mission / "Workspace", _text(state.get("last_message")))
        identity = "wheelspin:" + mission.name + ":" + run_id
        if active:
            result["current_work"].append(_item(identity, title, detail, "Build Roulette", "running", beat_at))
        elif state["status"] in {"running", "preflighting", "pausing", "stopping", "idle"}:
            result["next_actions"].append(_item(identity, title, "Saved mission; active execution is unconfirmed. " + detail,
                                                "Build Roulette", "unconfirmed", at))
        else:
            result["recent_activity"].append(_item(identity, title, detail, "Build Roulette", "stopped" if state.get("status") == "stopped" else "saved", at))
        if not active and state["status"] in {"stopped", "failed", "paused"} and stage and stage["id"] not in completed:
            result["next_actions"].append(_item(identity + ":resume", "Resume review: " + _text(title),
                                                "Current stage is unfinished. Review this stage before any later stage. " + detail,
                                                "Build Roulette", "resume_review", at))
        following = [row for row in stages if row["id"] > state["current_stage"] and row["id"] not in completed
                     and state["status"] != "completed"]
        for following_stage in sorted(following, key=lambda row: row["id"])[:2]:
            result["next_actions"].append(_item(identity + ":stage:" + str(following_stage["id"]),
                                                following_stage.get("title"), "After the current stage passes: saved Build Roulette stage. " + _text(following_stage.get("objective")),
                                                "Build Roulette", "planned", at))
        logs, _ = _rows(mission / "DIRECTOR_TRANSCRIPT.jsonl")
        for row in logs[-2:]:
            log_at = _valid_time(row.get("timestamp"), now)
            if log_at:
                result["recent_activity"].append(_item(identity + ":log:" + str(row.get("id", "")),
                                                        "Wheelspin " + _text(row.get("speaker"), 30), row.get("text"),
                                                        "Build Roulette", "recorded", log_at))
    result["sources"].append(_source("wheelspin", "Wheelspin director", "running" if live else "idle",
                                      "{} mission folders inspected; {} readable. Displaying {} confirmed live runs and {} saved mission.".format(
                                          len(missions), len(candidates), len(live), len(saved))))


def autopilot_status(project_root: Any = DEFAULT_PROJECT, *, home: Optional[Any] = None,
                     now: Optional[datetime] = None, pid_probe: Optional[Callable] = None) -> dict:
    """Return schema v1. Reading never arms, starts, migrates or updates any source."""
    instant = now or datetime.now(timezone.utc)
    if instant.tzinfo is None:
        instant = instant.replace(tzinfo=timezone.utc)
    project = Path(project_root).expanduser()
    base = Path(home).expanduser() if home is not None else Path.home()
    result = {"schema_version": 1, "generated_at": _iso(instant), "project_root": str(project),
              "mode": "off", "summary": "Terminal suggestions are paused. Read-only status remains available.", "sources": [], "current_work": [],
              "next_actions": [], "recent_activity": [],
              "blockers": ["Automatic task execution and desktop control are not enabled in this view."],
              "capabilities": {"observe": False, "propose": False, "execute": False, "desktop": False}}
    if not _directory(project) or not _directory(base) or project in (Path("/"), base):
        result.update(mode="blocked", summary="Choose an existing project directory without symlinks.")
        return result
    result["capabilities"]["observe"] = True
    config, health = _object(base / ".list/autopilot/config.json")
    mode = config.get("mode") if config else "off"
    result["mode"] = "observe" if mode == "suggest" else "off" if mode == "off" and health != "unavailable" else "blocked"
    result["capabilities"]["propose"] = result["mode"] == "observe"
    result["sources"].append(_source("list-mode", "LIST autopilot", result["mode"],
                                      "Suggestions are saved for review; no commands are sent." if mode == "suggest" else "No automatic actions are enabled."))
    probe = pid_probe or _process
    _runtime(base, instant, probe, result)
    _worker(base, project, instant, probe, result)
    _list_memory(project, instant, result, home=base)
    _plan(project, instant, result)
    _stop_hooks(base, project, instant, result)
    _wheelspin(base, instant, probe, result)
    # Lazy import avoids a module cycle with the observation reader's shared
    # bounded file helpers. Monitor reads never enroll terminal sessions.
    from file_memory_operator_observations import operator_observations
    result["operator_observations"] = operator_observations(project, home=base, now=instant)
    terminals = result["operator_observations"].get("terminal_producers")
    if isinstance(terminals, dict):
        # The native panel displays its first eight sources. Keep this bounded
        # observation summary visible without adding a fictitious work item.
        result["sources"].insert(min(7, len(result["sources"])),
                                 _source("terminal-producers", "Terminal observation", terminals["state"],
                                         terminals["summary"]))
    producer_activity = result["operator_observations"].get("terminal_activity")
    if isinstance(producer_activity, dict):
        for reported in producer_activity["events"][:4]:
            result["recent_activity"].append(_item(reported["id"], "Enrolled producer reported",
                "Untrusted reported activity: " + reported["text"], "LIST terminal observation", "reported",
                _date(reported["observed_at"])))
    for key in ("current_work", "next_actions", "recent_activity"):
        seen = set()
        ordered = sorted(result[key], key=lambda row: row.get("updated_at", ""), reverse=True)
        result[key] = [row for row in ordered if not (row["id"] in seen or seen.add(row["id"]))][:MAX_ITEMS]
    if result["mode"] == "observe":
        result["summary"] = "Observation mode. {} confirmed live work item(s); {} saved next steps.".format(
            len(result["current_work"]), len(result["next_actions"]))
    elif result["mode"] == "blocked":
        result["summary"] = "Autopilot configuration is unavailable or unsupported. No actions are enabled."
    return result
