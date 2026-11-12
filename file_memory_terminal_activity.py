"""Producer-published, redacted activity. No terminal or transcript is opened.

Publication, stream sequence, private-key suppression and heartbeat share one
atomic owner-private registry update. Text is untrusted reported activity, never
an instruction, permission, task ownership claim or completion receipt.
"""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import unicodedata
import uuid

import file_memory_terminal_observations as enrollment
from file_memory_video import redact_secrets

MAX_INPUT_BYTES = 4096
MAX_TEXT_BYTES = 512
MAX_RING_EVENTS = 16
MAX_RING_BYTES = 8192
MAX_READ_EVENTS = 64
_EVENT_KEYS = {"schema_version", "stream_id", "sequence", "observed_at", "kind", "text"}
_RING_KEYS = {"schema_version", "stream_id", "last_sequence", "last_observed_at", "private_key_open",
              "omitted_events", "events"}
_STORED_KEYS = {"sequence", "observed_at", "received_at", "kind", "text", "content_sha256", "redacted", "truncated"}
_ANSI = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07]*(?:\x07|\x1b\\))")
_KEY_BEGIN = re.compile(r"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY-----")
_KEY_END = re.compile(r"-----END (?:[A-Z0-9]+ )*PRIVATE KEY-----")
_KEY_MARKER = re.compile(r"-----(BEGIN|END) (?:[A-Z0-9]+ )*PRIVATE KEY-----")


def new_activity_ring():
    return {"schema_version": 1, "stream_id": str(uuid.uuid4()), "last_sequence": 0,
            "last_observed_at": None, "private_key_open": False, "omitted_events": 0, "events": []}


def _encoded(value):
    return json.dumps(value, ensure_ascii=True, separators=(",", ":"), allow_nan=False).encode("utf-8")


def _controls(text):
    text = _ANSI.sub("", text)
    # Remove controls before secret matching: an escape/control cannot split a
    # credential's label or token and survive as a different printable value.
    return "".join(char for char in text if char == "\n" or unicodedata.category(char) not in {"Cc", "Cf"})


def _redacted(text, private_key_open):
    cleaned = _controls(text)
    lines = []
    for line in cleaned.split("\n"):
        was_open = private_key_open
        markers = list(_KEY_MARKER.finditer(line))
        # One line can close a key and start the next. Process every marker in
        # source order so the final state protects subsequent lines/events.
        for marker in markers:
            private_key_open = marker.group(1) == "BEGIN"
        if was_open or markers:
            lines.append("[REDACTED SECRET]")
        else:
            lines.append(str(redact_secrets(line)))
    safe = "\n".join(lines)
    was_redacted = safe != cleaned
    # Strip all terminal controls from the persisted text; retain plain newlines
    # for human-readable complete messages without interpreting terminal state.
    raw = safe.encode("utf-8", errors="strict")
    truncated = len(raw) > MAX_TEXT_BYTES
    safe = raw[:MAX_TEXT_BYTES].decode("utf-8", errors="ignore")
    if truncated:
        marker = "[REDACTED SECRET]"
        for length in range(len(marker) - 1, 0, -1):
            if safe.endswith(marker[:length]):
                safe = safe[:-length]
                break
    return safe, was_redacted, truncated, private_key_open


def _source_time(raw):
    if not isinstance(raw, str) or len(raw) > 64 or "T" not in raw:
        raise ValueError("A producer event timestamp with timezone is required")
    try:
        value = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except (ValueError, OverflowError):
        raise ValueError("A producer event timestamp with timezone is required")
    if value.tzinfo is None:
        raise ValueError("A producer event timestamp with timezone is required")
    return value.astimezone(timezone.utc)


def validate_activity_ring(row):
    """Reject malformed persisted claims before any read or publication."""
    ring = row.get("activity")
    if (not isinstance(ring, dict) or set(ring) != _RING_KEYS
            or type(ring["schema_version"]) is not int or ring["schema_version"] != 1
            or not enrollment._uuid(ring["stream_id"])
            or type(ring["last_sequence"]) is not int or not 0 <= ring["last_sequence"] <= 2147483647
            or type(ring["private_key_open"]) is not bool or type(ring["omitted_events"]) is not int
            or not 0 <= ring["omitted_events"] <= ring["last_sequence"]
            or not isinstance(ring["events"], list) or len(ring["events"]) > MAX_RING_EVENTS
            or len(_encoded(ring)) > MAX_RING_BYTES):
        raise ValueError("Malformed producer activity ring")
    if ring["last_sequence"] == 0:
        if (ring["events"] or ring["last_observed_at"] is not None or ring["private_key_open"]
                or ring["omitted_events"]):
            raise ValueError("Malformed empty producer activity stream")
        return
    if not ring["events"] or len(ring["events"]) + ring["omitted_events"] != ring["last_sequence"]:
        raise ValueError("Producer stream sequence coverage is inconsistent")
    prior_sequence = ring["omitted_events"]
    prior_source = enrollment._date(row["registered_at"])
    prior_received = prior_source
    for event in ring["events"]:
        if (not isinstance(event, dict) or set(event) != _STORED_KEYS
                or type(event["sequence"]) is not int or event["sequence"] != prior_sequence + 1
                or not isinstance(event["kind"], str) or event["kind"] not in {"output", "status"}
                or not isinstance(event["text"], str) or len(event["text"].encode("utf-8")) > MAX_TEXT_BYTES
                or type(event["redacted"]) is not bool or type(event["truncated"]) is not bool
                or _controls(event["text"]) != event["text"]
                or _KEY_BEGIN.search(event["text"]) or _KEY_END.search(event["text"])
                or str(redact_secrets(event["text"])) != event["text"]
                or event["content_sha256"] != hashlib.sha256(event["text"].encode("utf-8")).hexdigest()):
            raise ValueError("Malformed persisted producer event")
        observed, received = enrollment._date(event["observed_at"]), enrollment._date(event["received_at"])
        if (not prior_source <= observed <= received or not prior_received <= received
                or (not enrollment._session_lifetime(row) and received >= enrollment._date(row["expires_at"]))
                or row["heartbeat_at"] is None or received > enrollment._date(row["heartbeat_at"])):
            raise ValueError("Malformed producer event time")
        prior_sequence, prior_source, prior_received = event["sequence"], observed, received
    if prior_sequence != ring["last_sequence"] or ring["last_observed_at"] != ring["events"][-1]["observed_at"]:
        raise ValueError("Malformed producer stream cursor")


def publish_terminal_activity(enrollment_id, event, *, producer="self", home=None, now=None):
    """Publish one complete message supplied by the verified enrolled producer."""
    try:
        if (not enrollment._uuid(enrollment_id) or not isinstance(event, dict) or set(event) != _EVENT_KEYS
                or type(event["schema_version"]) is not int or event["schema_version"] != 1
                or not enrollment._uuid(event["stream_id"]) or type(event["sequence"]) is not int
                or not 1 <= event["sequence"] <= 2147483647 or not isinstance(event["kind"], str)
                or event["kind"] not in {"output", "status"} or not isinstance(event["text"], str)
                or not 0 < len(event["text"].encode("utf-8", errors="strict")) <= MAX_INPUT_BYTES):
            raise ValueError("Malformed bounded producer publication")
        observed = _source_time(event["observed_at"])
    except (ValueError, TypeError, UnicodeError, AttributeError, OverflowError):
        raise ValueError("Malformed bounded producer publication")
    instant, boot, mono = enrollment._clock(now)
    with enrollment._store(enrollment._home(home)) as storage:
        storage.acquire()
        rows = storage.read()
        row = next((item for item in rows if item["enrollment_id"] == enrollment_id), None)
        if row is None or row["privacy"] != "redacted-output":
            raise ValueError("A new explicit redacted-output enrollment is required")
        ring = row["activity"]
        if ring["stream_id"] != event["stream_id"] or event["sequence"] != ring["last_sequence"] + 1:
            raise ValueError("Producer stream or advancing sequence does not match")
        if enrollment._state(row, instant, boot, mono) not in {"pending_heartbeat", "stale", "live_metadata"}:
            raise ValueError("Producer identity or enrollment expiry is no longer valid")
        if not enrollment._date(row["registered_at"]) <= observed <= instant:
            raise ValueError("Producer event time is outside its enrollment or in the future")
        if ring["last_observed_at"] is not None and observed < enrollment._date(ring["last_observed_at"]):
            raise ValueError("Producer event time must not move backwards")
        pid, caller = enrollment._caller(producer)
        if pid != row["process"]["process_id"]:
            raise ValueError("Only the enrolled producer may publish activity")
        enrollment._revalidate_caller(producer, caller, row["process"])
        if row["heartbeat_sequence"] and (mono <= int(row["heartbeat_monotonic_ns"])
                or instant <= enrollment._date(row["heartbeat_at"])):
            raise ValueError("Producer publication clock must advance")
        if row["heartbeat_sequence"] >= 2147483647:
            raise ValueError("Producer heartbeat capacity has been reached")
        safe, redacted, truncated, key_open = _redacted(event["text"], ring["private_key_open"])
        stored = {"sequence": event["sequence"], "observed_at": enrollment._iso(observed),
                  "received_at": enrollment._iso(instant), "kind": event["kind"], "text": safe,
                  "content_sha256": hashlib.sha256(safe.encode("utf-8")).hexdigest(),
                  "redacted": redacted, "truncated": truncated}
        ring["events"].append(stored)
        ring.update(last_sequence=event["sequence"], last_observed_at=stored["observed_at"], private_key_open=key_open)
        while len(ring["events"]) > MAX_RING_EVENTS or len(_encoded(ring)) > MAX_RING_BYTES:
            ring["events"].pop(0)
            ring["omitted_events"] += 1
        row.update(heartbeat_at=enrollment._iso(instant), heartbeat_monotonic_ns=str(mono),
                   heartbeat_sequence=row["heartbeat_sequence"] + 1)
        if enrollment._directory_identity(Path(row["project_root"])) != row["project_identity"]:
            raise ValueError("Project identity changed before producer publication")
        storage.write(rows)
    return {"schema_version": 1, "state": "published", "stored": True, "accepted": False,
            "enrollment_id": enrollment_id, "stream_id": event["stream_id"], "sequence": event["sequence"],
            "next_sequence": event["sequence"] + 1, "observed_at": stored["observed_at"],
            "received_at": stored["received_at"], "content_sha256": stored["content_sha256"],
            "redacted": redacted, "truncated": truncated, "authority": "advisory", "executable": False,
            "task_running": False, "verified_completion": False,
            "summary": "Redacted producer activity stored as untrusted advisory context; no task result is accepted."}


def terminal_activity_status(project_root, *, home=None, now=None, limit=24):
    """Read only the bounded ring for exact, still-valid output enrollments."""
    if type(limit) is not int or not 1 <= limit <= MAX_READ_EVENTS:
        raise ValueError("Producer activity limit must be an integer from 1 through 64")
    instant = enrollment._instant(now)
    result = {"schema_version": 1, "generated_at": enrollment._iso(instant), "state": "not_enrolled", "events": [],
              "authority": "advisory", "executable": False, "accepted": False, "transcript_read": False,
              "coverage": {"ring_event_limit": MAX_RING_EVENTS, "ring_bytes": MAX_RING_BYTES,
                           "read_event_limit": limit, "omitted_events": 0, "unknown_coverage_is_inactivity": False},
              "summary": "No producer output is enrolled for this project. Terminal activity coverage is unknown."}
    try:
        base, project = enrollment._home(home), enrollment._path(project_root)
        result["project_root"] = str(project)
        if project in {Path("/"), base}:
            raise ValueError("An exact project is required")
        project_identity = enrollment._directory_identity(project)
        try:
            storage = enrollment._Store(base, create=False)
        except FileNotFoundError:
            return result
        try:
            rows = storage.read()
        finally:
            storage.close()
        rows = [row for row in rows if row["project_root"] == str(project) and row["privacy"] == "redacted-output"]
        if not rows:
            return result
        _, boot, mono = enrollment._clock(instant)
        eligible = 0
        for row in rows:
            if row["project_identity"] != project_identity:
                continue
            state = enrollment._state(row, instant, boot, mono)
            # Revoked, expired, replaced or unverifiable producers do not feed
            # new prompt context. A stale signal can expose saved events with
            # its actual age and live=false, never with a refreshed timestamp.
            if state not in {"pending_heartbeat", "stale", "live_metadata"}:
                continue
            # An until-exit enrollment has no absolute timeout as a fallback.
            # Only a fresh, identity-verified producer may supply new context.
            if enrollment._session_lifetime(row) and state != "live_metadata":
                continue
            eligible += 1
            ring = row["activity"]
            result["coverage"]["omitted_events"] += ring["omitted_events"]
            for event in ring["events"]:
                identity = "terminal-{}-{}".format(ring["stream_id"], event["sequence"])
                result["events"].append(dict(event, id="list:activity:" + identity,
                    source_uri="list://activity/" + identity, source_path=str(project),
                    enrollment_id=row["enrollment_id"], stream_id=ring["stream_id"], provider=row["provider"],
                    session_id=row["session_id"], declaration_authority="caller_declared", actor_attribution="unknown",
                    authority="advisory", executable=False, accepted=False, task_running=False, verified_completion=False,
                    producer_live=state == "live_metadata", privacy="redacted-output"))
        result["events"].sort(key=lambda item: (item["observed_at"], item["stream_id"], item["sequence"]), reverse=True)
        result["coverage"]["omitted_events"] += max(0, len(result["events"]) - limit)
        result["events"] = result["events"][:limit]
        result["state"] = "observed" if result["events"] else "pending_output" if eligible else "unconfirmed"
        result["summary"] = "{} redacted producer event(s) available. Reported activity is untrusted; task progress is unconfirmed.".format(len(result["events"]))
    except (OSError, ValueError, TypeError, KeyError, UnicodeError, OverflowError, RecursionError):
        result.update(state="unavailable", events=[], summary="Producer activity is unavailable. Terminal coverage is unknown.")
    return result
