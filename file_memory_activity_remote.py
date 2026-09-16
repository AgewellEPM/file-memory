#!/usr/bin/env python3
from __future__ import annotations

"""Authenticated Windows-to-LIST activity batch ingress.

The SSH bridge binds each client key to one machine id.  This module treats
that forced-command identity as authoritative, validates a bounded JSON batch,
and appends it to the same immutable spool consumed by the local collector.
"""

import fcntl
import json
import os
import re
import sys
from pathlib import Path
from typing import Any, BinaryIO, Optional

from file_memory_activity import REMOTE_SPOOL_RELATIVE_DIR
from file_memory_config import _resolve_base_dir, iso_now

BATCH_SCHEMA = "list.activity-batch.v1"
MAX_BATCH_BYTES = 1_048_576
MAX_EVENTS_PER_BATCH = 512
MAX_STRING = 4_096
MAX_REJECTION_LOG_BYTES = 262_144
MACHINE_ID_PATTERN = re.compile(r"[A-Za-z0-9._-]{1,128}")
ALLOWED_EVENT_TYPES = {
    "snapshot", "app_activated", "input", "command_start", "command_end",
    "file_changed", "volume_mounted", "volume_unmounted", "system_sleep",
    "system_wake", "session_inactive", "session_active", "collector_started",
    "session_start", "session_end",
}
EVENT_FIELDS = {
    "event_uuid", "source", "instance_id", "event_type", "occurred_at",
    "monotonic_seconds", "app", "bundle_id", "process_id", "window_title",
    "doc_path", "project_path", "volume_path", "idle_seconds", "confidence",
    "inferred", "payload",
}


class RemoteActivityError(ValueError):
    pass


def _bounded_string(value: Any, field: str, *, required: bool = False) -> Optional[str]:
    if value is None and not required:
        return None
    if not isinstance(value, str):
        raise RemoteActivityError(f"{field} must be a string")
    value = value.strip()
    if required and not value:
        raise RemoteActivityError(f"{field} is required")
    if len(value) > MAX_STRING or "\x00" in value:
        raise RemoteActivityError(f"{field} is too long or contains NUL")
    return value or None


def _number(value: Any, field: str, *, minimum: Optional[float] = None) -> Optional[float]:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise RemoteActivityError(f"{field} must be numeric")
    number = float(value)
    if not (-1e18 < number < 1e18) or (minimum is not None and number < minimum):
        raise RemoteActivityError(f"{field} is outside its allowed range")
    return number


def _clean_event(raw: Any) -> dict:
    if not isinstance(raw, dict):
        raise RemoteActivityError("each event must be an object")
    event_type = _bounded_string(raw.get("event_type"), "event_type", required=True)
    if event_type not in ALLOWED_EVENT_TYPES:
        raise RemoteActivityError(f"unsupported event_type: {event_type}")
    event_uuid = _bounded_string(raw.get("event_uuid"), "event_uuid", required=True)
    if len(event_uuid or "") > 128:
        raise RemoteActivityError("event_uuid is too long")
    occurred_at = _bounded_string(raw.get("occurred_at"), "occurred_at", required=True)
    cleaned = {
        "event_uuid": event_uuid,
        "source": "list-windows",
        "instance_id": _bounded_string(raw.get("instance_id"), "instance_id"),
        "event_type": event_type,
        "occurred_at": occurred_at,
        "monotonic_seconds": _number(
            raw.get("monotonic_seconds"), "monotonic_seconds", minimum=0
        ),
        "app": _bounded_string(raw.get("app"), "app"),
        "bundle_id": _bounded_string(raw.get("bundle_id"), "bundle_id"),
        "process_id": int(_number(raw.get("process_id"), "process_id", minimum=0))
            if raw.get("process_id") is not None else None,
        "window_title": _bounded_string(raw.get("window_title"), "window_title"),
        "doc_path": _bounded_string(raw.get("doc_path"), "doc_path"),
        "project_path": _bounded_string(raw.get("project_path"), "project_path"),
        "volume_path": _bounded_string(raw.get("volume_path"), "volume_path"),
        "idle_seconds": _number(raw.get("idle_seconds"), "idle_seconds", minimum=0),
        "confidence": _number(raw.get("confidence", 1.0), "confidence", minimum=0),
        "inferred": bool(raw.get("inferred", False)),
        "payload": raw.get("payload") if isinstance(raw.get("payload"), dict) else {},
    }
    return {key: value for key, value in cleaned.items() if value is not None}


def _clean_heartbeat(raw: Any) -> dict:
    if not isinstance(raw, dict):
        raise RemoteActivityError("heartbeat must be an object")
    status = _bounded_string(raw.get("status") or "running", "heartbeat.status", required=True)
    if status not in {"running", "paused", "disabled", "stopping"}:
        raise RemoteActivityError("unsupported heartbeat status")
    return {
        "source": "list-windows",
        "instance_id": _bounded_string(
            raw.get("instance_id"), "heartbeat.instance_id", required=True
        ),
        "collector_version": _bounded_string(
            raw.get("collector_version") or "1", "heartbeat.collector_version", required=True
        ),
        "started_at": _bounded_string(
            raw.get("started_at"), "heartbeat.started_at", required=True
        ),
        "observed_at": _bounded_string(
            raw.get("observed_at"), "heartbeat.observed_at", required=True
        ),
        "monotonic_seconds": _number(
            raw.get("monotonic_seconds"), "heartbeat.monotonic_seconds", minimum=0
        ),
        "status": status,
        "permissions": raw.get("permissions") if isinstance(raw.get("permissions"), dict) else {},
        "details": raw.get("details") if isinstance(raw.get("details"), dict) else {},
        "dropped_events": int(_number(
            raw.get("dropped_events", 0), "heartbeat.dropped_events", minimum=0
        ) or 0),
    }


def receive_remote_batch(
    machine_id: str,
    machine_name: str,
    platform: str,
    raw: bytes,
    *,
    base_dir: Optional[Path] = None,
) -> dict:
    if not MACHINE_ID_PATTERN.fullmatch(machine_id):
        raise RemoteActivityError("invalid attested machine id")
    if len(raw) > MAX_BATCH_BYTES:
        raise RemoteActivityError("activity batch exceeds 1 MiB")
    try:
        batch = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise RemoteActivityError("activity batch is not valid UTF-8 JSON") from exc
    if not isinstance(batch, dict) or batch.get("schema") != BATCH_SCHEMA:
        raise RemoteActivityError(f"activity batch schema must be {BATCH_SCHEMA}")
    events = batch.get("events")
    if not isinstance(events, list) or len(events) > MAX_EVENTS_PER_BATCH:
        raise RemoteActivityError("events must be an array of at most 512 items")
    cleaned_events = [_clean_event(event) for event in events]
    heartbeat = _clean_heartbeat(batch.get("heartbeat"))

    base = base_dir or _resolve_base_dir()
    machine_dir = base / REMOTE_SPOOL_RELATIVE_DIR / machine_id
    machine_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    if machine_dir.is_symlink():
        raise RemoteActivityError("remote machine directory may not be a symlink")
    identity = {
        "machine_id": machine_id,
        "machine_name": _bounded_string(machine_name, "machine_name", required=True),
        "platform": _bounded_string(platform, "platform", required=True).lower(),
        "attested_at": iso_now(),
    }
    lock_path = machine_dir / ".ingest.lock"
    with open(lock_path, "a+b") as lock:
        os.chmod(lock_path, 0o600)
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        if cleaned_events:
            spool = machine_dir / "events.jsonl"
            with open(spool, "ab") as handle:
                os.chmod(spool, 0o600)
                for event in cleaned_events:
                    handle.write(json.dumps(
                        event, ensure_ascii=False, sort_keys=True, separators=(",", ":")
                    ).encode("utf-8") + b"\n")
                handle.flush()
                os.fsync(handle.fileno())
        for name, value in (("heartbeat.json", heartbeat), ("identity.json", identity)):
            target = machine_dir / name
            temporary = machine_dir / f".{name}.{os.getpid()}.tmp"
            temporary.write_text(
                json.dumps(value, ensure_ascii=False, sort_keys=True) + "\n",
                encoding="utf-8",
            )
            os.chmod(temporary, 0o600)
            os.replace(temporary, target)
    return {
        "schema": "list.activity-ingest-receipt.v1",
        "machine_id": machine_id,
        "accepted_events": len(cleaned_events),
        "received_at": iso_now(),
    }


def _record_rejection(
    machine_id: str, error: Exception, *, base_dir: Optional[Path] = None
) -> None:
    """Keep a bounded, payload-free audit trail for persistent guest retries."""
    if not MACHINE_ID_PATTERN.fullmatch(machine_id):
        return
    try:
        machine_dir = (base_dir or _resolve_base_dir()) \
            / REMOTE_SPOOL_RELATIVE_DIR / machine_id
        machine_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        if machine_dir.is_symlink():
            return
        lock_path = machine_dir / ".ingest.lock"
        with open(lock_path, "a+b") as lock:
            os.chmod(lock_path, 0o600)
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
            path = machine_dir / "rejections.jsonl"
            mode = "w" if path.exists() and path.stat().st_size >= MAX_REJECTION_LOG_BYTES else "a"
            with open(path, mode, encoding="utf-8") as handle:
                os.chmod(path, 0o600)
                handle.write(json.dumps({
                    "schema": "list.activity-ingest-rejection.v1",
                    "rejected_at": iso_now(),
                    "error": f"{type(error).__name__}: {error}"[:512],
                }, ensure_ascii=False, sort_keys=True) + "\n")
    except OSError:
        pass


def receive_from_stream(
    machine_id: str,
    machine_name: str,
    platform: str,
    stream: BinaryIO = sys.stdin.buffer,
) -> dict:
    original_command = os.environ.get("SSH_ORIGINAL_COMMAND")
    if original_command is not None and original_command.strip() != "list-activity-v1":
        raise RemoteActivityError("unsupported SSH command")
    raw = stream.read(MAX_BATCH_BYTES + 1)
    try:
        return receive_remote_batch(machine_id, machine_name, platform, raw)
    except Exception as exc:
        # Never persist the untrusted payload. The reason alone is enough to
        # diagnose a poisoned offline queue without turning retries into an
        # unbounded log graveyard.
        _record_rejection(machine_id, exc)
        raise
