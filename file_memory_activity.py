#!/usr/bin/env python3
from __future__ import annotations

"""Truth-preserving activity evidence, ingestion, and deterministic rollups.

Collectors append immutable facts.  The reducer derives human-facing metrics
without converting missing coverage into inactivity.  Legacy session rows are
kept for compatibility, but new data is never discarded at ingestion time.
"""

import hashlib
import json
import os
import plistlib
import re
import subprocess
import time
import uuid
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Optional

from file_memory_config import _resolve_base_dir, iso_now, load_config

ACTIVITY_VERSION = "1"
NATIVE_SOURCE = "list-native"
PYTHON_SOURCE = "list-python"
SPOOL_RELATIVE_PATH = Path("activity") / "activity-events.jsonl"
HEARTBEAT_RELATIVE_PATH = Path("activity") / "collector-heartbeat.json"
HEALTHY_AFTER_SECONDS = 20.0
MAX_OBSERVED_GAP_SECONDS = 15.0
ENGAGED_IDLE_SECONDS = 150.0
WORK_SESSION_BREAK_SECONDS = 4 * 3600.0
DEV_AGENT_LABEL = "com.list.activity-collector.dev"
PRODUCTION_AGENT_LABEL = "com.list.activity-collector"
DEFAULT_ACTIVITY_EXCLUDES = [
    "/.Trash/", "/Library/Keychains/", "/.file_memory/", "/.git/",
    "/.build/", "/build/", "/DerivedData/", "/node_modules/",
    "/__pycache__/", "/.venv/", "/dist/", ".app/Contents/",
]


def _clean(value: Any) -> Any:
    if isinstance(value, str):
        stripped = value.strip()
        return stripped or None
    return value


def _local_naive(value: str | datetime) -> datetime:
    parsed = value if isinstance(value, datetime) else datetime.fromisoformat(
        value.strip().replace("Z", "+00:00")
    )
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone().replace(tzinfo=None)
    return parsed


def _iso(value: str | datetime | None = None) -> str:
    parsed = datetime.now() if value is None else _local_naive(value)
    return parsed.isoformat(timespec="milliseconds")


def activity_settings() -> dict:
    config = load_config()
    raw = config.get("activity") if isinstance(config.get("activity"), dict) else {}
    defaults = {
        "enabled": True,
        "paused": False,
        "privacy_mode": "balanced",
        "command_capture": "redacted",
        "conversation_capture": "summarized",
        "screen_capture": "off",
        "watch_external_volumes": True,
        "watch_roots": ["~/Desktop", "~/Documents", "~/Downloads"],
        "excluded_apps": ["com.1password.1password", "com.apple.keychainaccess"],
        "excluded_path_fragments": DEFAULT_ACTIVITY_EXCLUDES,
        "retention_days": 90,
    }
    defaults.update(raw)
    defaults["excluded_path_fragments"] = list(dict.fromkeys(
        DEFAULT_ACTIVITY_EXCLUDES + list(defaults.get("excluded_path_fragments") or [])
    ))
    return defaults


def save_activity_settings(updates: dict) -> dict:
    from file_memory_config import save_config_value

    merged = activity_settings()
    merged.update(updates)
    if merged.get("privacy_mode") not in {"basic", "balanced", "deep"}:
        raise ValueError("privacy_mode must be basic, balanced, or deep")
    if merged.get("command_capture") not in {"off", "redacted", "full"}:
        raise ValueError("command_capture must be off, redacted, or full")
    if merged.get("conversation_capture") not in {"off", "counts", "redacted", "summarized", "full"}:
        raise ValueError(
            "conversation_capture must be off, counts, redacted, summarized, or full"
        )
    if merged.get("screen_capture") not in {"off", "transitions", "manual"}:
        raise ValueError("screen_capture must be off, transitions, or manual")
    save_config_value("activity", merged)
    return merged


def sync_project_watch_roots() -> list[str]:
    """Add known Git projects to the collector without removing user roots."""
    from file_memory_git import discover_active_projects, registered_repos

    settings = activity_settings()
    roots = list(settings.get("watch_roots") or [])
    candidates = [str(path) for path in registered_repos()]
    candidates.extend(project["path"] for project in discover_active_projects(limit=64))
    normalized = {str(Path(root).expanduser().resolve()) for root in roots}
    for candidate in candidates:
        path = Path(candidate).expanduser()
        if path.is_dir():
            resolved = str(path.resolve())
            if resolved not in normalized:
                roots.append(resolved)
                normalized.add(resolved)
    if roots != settings.get("watch_roots"):
        save_activity_settings({"watch_roots": roots})
    return roots


def _project_for_path(path: Optional[str]) -> Optional[str]:
    if not path:
        return None
    candidate = Path(path).expanduser()
    if candidate.is_file():
        candidate = candidate.parent
    for parent in [candidate, *candidate.parents]:
        if (parent / ".git").exists():
            return str(parent)
    return None


def _resolve_document_and_project(conn, doc_path: Optional[str],
                                  window_title: Optional[str],
                                  project_path: Optional[str]) -> tuple[Optional[str], Optional[str]]:
    document = _clean(doc_path)
    if not document and window_title:
        for part in re.split(r"\s+[—–-]\s+|\s+\|\s+", window_title):
            candidate = part.strip().lstrip("•").strip()
            if "." not in candidate or not (3 < len(candidate) < 180):
                continue
            row = conn.execute(
                "SELECT file_path FROM entries WHERE file_path LIKE ? "
                "ORDER BY datetime(saved_at) DESC LIMIT 1",
                (f"%/{candidate}",),
            ).fetchone() or conn.execute(
                "SELECT file_path FROM files WHERE file_path LIKE ? LIMIT 1",
                (f"%/{candidate}",),
            ).fetchone()
            if row:
                document = row["file_path"]
                break
    project = _clean(project_path)
    if not project and document:
        linked = conn.execute(
            """
            SELECT linked_to FROM entries WHERE file_path=?
              AND COALESCE(linked_to,'') != ''
            ORDER BY datetime(saved_at) DESC LIMIT 1
            """,
            (document,),
        ).fetchone()
        project = (linked["linked_to"] if linked else None) or _project_for_path(document)
    return document, project


def record_event(
    conn,
    event_type: str,
    *,
    source: str = PYTHON_SOURCE,
    event_uuid: Optional[str] = None,
    instance_id: Optional[str] = None,
    occurred_at: str | datetime | None = None,
    monotonic_seconds: Optional[float] = None,
    app: Optional[str] = None,
    bundle_id: Optional[str] = None,
    process_id: Optional[int] = None,
    window_title: Optional[str] = None,
    doc_path: Optional[str] = None,
    project_path: Optional[str] = None,
    volume_path: Optional[str] = None,
    idle_seconds: Optional[float] = None,
    confidence: float = 1.0,
    inferred: bool = False,
    payload: Optional[dict] = None,
    commit: bool = True,
) -> bool:
    """Insert one immutable fact. Duplicate UUIDs are idempotently ignored."""
    event_uuid = event_uuid or str(uuid.uuid4())
    doc_path, project_path = _resolve_document_and_project(
        conn, doc_path, window_title, project_path
    )
    cur = conn.execute(
        """
        INSERT OR IGNORE INTO activity_events(
            event_uuid, source, instance_id, event_type, occurred_at,
            monotonic_seconds, app, bundle_id, process_id, window_title,
            doc_path, project_path, volume_path, idle_seconds, confidence,
            inferred, payload, created_at
        ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        """,
        (
            event_uuid, source, _clean(instance_id), event_type, _iso(occurred_at),
            monotonic_seconds, _clean(app), _clean(bundle_id), process_id,
            _clean(window_title), doc_path, project_path, _clean(volume_path),
            idle_seconds, max(0.0, min(1.0, float(confidence))),
            1 if inferred else 0,
            json.dumps(payload or {}, ensure_ascii=False, sort_keys=True), iso_now(),
        ),
    )
    if commit:
        conn.commit()
    return cur.rowcount > 0


def record_heartbeat(
    conn,
    *,
    source: str,
    instance_id: str,
    started_at: str | datetime,
    observed_at: str | datetime | None = None,
    monotonic_seconds: Optional[float] = None,
    status: str = "running",
    permissions: Optional[dict] = None,
    details: Optional[dict] = None,
    dropped_events: int = 0,
    commit: bool = True,
) -> None:
    encoded_permissions = json.dumps(permissions or {}, sort_keys=True)
    encoded_details = json.dumps(details or {}, sort_keys=True)
    values = (
        instance_id, ACTIVITY_VERSION, _iso(started_at),
        _iso(observed_at), monotonic_seconds, status,
        encoded_permissions, encoded_details, max(0, int(dropped_events)),
    )
    columns = {
        str(row[1]) for row in conn.execute(
            "PRAGMA table_info(activity_heartbeats)"
        ).fetchall()
    }
    if "machine_id" in columns:
        # Early LIST builds keyed heartbeats by (machine_id, source). Existing
        # user catalogs retain that valid schema, while current catalogs key by
        # source alone. Update the matching legacy row explicitly so calendar
        # ingestion works without a destructive table rebuild or an invalid
        # ON CONFLICT(source) clause.
        existing = conn.execute(
            """
            SELECT machine_id FROM activity_heartbeats
            WHERE source=? ORDER BY datetime(observed_at) DESC LIMIT 1
            """,
            (source,),
        ).fetchone()
        if existing is not None:
            conn.execute(
                """
                UPDATE activity_heartbeats SET
                    instance_id=?, collector_version=?, started_at=?, observed_at=?,
                    monotonic_seconds=?, status=?, permissions=?, details=?,
                    dropped_events=?
                WHERE machine_id=? AND source=?
                """,
                values + (existing[0], source),
            )
        else:
            detail_map = details if isinstance(details, dict) else {}
            host_name = os.uname().nodename or "Mac"
            machine_id = _clean(detail_map.get("machine_id")) or (
                "macos-" + str(uuid.uuid5(uuid.NAMESPACE_DNS, host_name))
            )
            conn.execute(
                """
                INSERT INTO activity_heartbeats(
                    machine_id, machine_name, platform, source, instance_id,
                    collector_version, started_at, observed_at, monotonic_seconds,
                    status, permissions, details, dropped_events
                ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(machine_id, source) DO UPDATE SET
                    instance_id=excluded.instance_id,
                    collector_version=excluded.collector_version,
                    started_at=excluded.started_at,
                    observed_at=excluded.observed_at,
                    monotonic_seconds=excluded.monotonic_seconds,
                    status=excluded.status,
                    permissions=excluded.permissions,
                    details=excluded.details,
                    dropped_events=excluded.dropped_events
                """,
                (
                    machine_id,
                    _clean(detail_map.get("machine_name")) or host_name,
                    _clean(detail_map.get("platform")) or "macos",
                    source,
                ) + values,
            )
        if commit:
            conn.commit()
        return
    conn.execute(
        """
        INSERT INTO activity_heartbeats(
            source, instance_id, collector_version, started_at, observed_at,
            monotonic_seconds, status, permissions, details, dropped_events
        ) VALUES(?,?,?,?,?,?,?,?,?,?)
        ON CONFLICT(source) DO UPDATE SET
            instance_id=excluded.instance_id,
            collector_version=excluded.collector_version,
            started_at=excluded.started_at,
            observed_at=excluded.observed_at,
            monotonic_seconds=excluded.monotonic_seconds,
            status=excluded.status,
            permissions=excluded.permissions,
            details=excluded.details,
            dropped_events=excluded.dropped_events
        """,
        (source,) + values,
    )
    if commit:
        conn.commit()


def _event_from_json(conn, item: dict) -> bool:
    known = {
        "source", "event_uuid", "instance_id", "occurred_at", "monotonic_seconds",
        "app", "bundle_id", "process_id", "window_title", "doc_path",
        "project_path", "volume_path", "idle_seconds", "confidence", "inferred",
    }
    payload = item.get("payload") if isinstance(item.get("payload"), dict) else {}
    payload.update({key: value for key, value in item.items()
                    if key not in known | {"event_type", "payload"}})
    inserted = record_event(
        conn, str(item.get("event_type") or "unknown"),
        source=str(item.get("source") or NATIVE_SOURCE),
        event_uuid=_clean(item.get("event_uuid")),
        instance_id=_clean(item.get("instance_id")),
        occurred_at=item.get("occurred_at"),
        monotonic_seconds=item.get("monotonic_seconds"),
        app=_clean(item.get("app")), bundle_id=_clean(item.get("bundle_id")),
        process_id=item.get("process_id"), window_title=_clean(item.get("window_title")),
        doc_path=_clean(item.get("doc_path")), project_path=_clean(item.get("project_path")),
        volume_path=_clean(item.get("volume_path")), idle_seconds=item.get("idle_seconds"),
        confidence=float(item.get("confidence", 1.0)), inferred=bool(item.get("inferred")),
        payload=payload, commit=False,
    )
    if inserted and item.get("event_type") in {
        "file_changed", "app_activated", "snapshot", "screen_capture"
    }:
        _index_observed_path(
            conn, _clean(item.get("doc_path")),
            remember_screen=item.get("event_type") == "screen_capture",
            app=_clean(item.get("app")),
        )
    return inserted


def _index_observed_path(conn, raw_path: Optional[str], *,
                         remember_screen: bool = False,
                         app: Optional[str] = None) -> None:
    if not raw_path:
        return
    path = Path(raw_path).expanduser()
    try:
        stat = path.stat()
    except OSError:
        return
    if not path.is_file():
        return
    now = iso_now()
    conn.execute(
        """
        INSERT INTO files(file_path, size, inode, mtime, indexed_at, last_seen_at)
        VALUES(?,?,?,?,?,?) ON CONFLICT(file_path) DO UPDATE SET
            size=excluded.size, inode=excluded.inode, mtime=excluded.mtime,
            last_seen_at=excluded.last_seen_at
        """,
        (str(path), stat.st_size, stat.st_ino, stat.st_mtime, now, now),
    )
    if remember_screen and not conn.execute(
        "SELECT 1 FROM entries WHERE file_path=? LIMIT 1", (str(path),)
    ).fetchone():
        conn.execute(
            """
            INSERT INTO entries(file_path, summary, why, linked_to, origin,
                                importance, tags, notes, saved_at)
            VALUES(?,?,?,?,?,?,?,?,?)
            """,
            (str(path), f"Work-context snapshot from {app or 'the desktop'}",
             "Automatic transition evidence", "", "List activity collector",
             2, "screenshot,activity-evidence", "Local ScreenCaptureKit capture", now),
        )


def ingest_spool(conn, base_dir: Optional[Path] = None) -> dict:
    """Consume complete JSONL records and the native heartbeat atomically."""
    base = base_dir or _resolve_base_dir()
    spool = base / SPOOL_RELATIVE_PATH
    imported = 0
    malformed = 0
    offset = 0
    row = conn.execute(
        "SELECT byte_offset FROM activity_ingest_state WHERE stream_path=?", (str(spool),)
    ).fetchone()
    if row:
        offset = int(row["byte_offset"])
    if spool.exists():
        size = spool.stat().st_size
        if offset > size:
            offset = 0
        with open(spool, "rb") as handle:
            handle.seek(offset)
            while True:
                line_start = handle.tell()
                line = handle.readline()
                if not line:
                    break
                if not line.endswith(b"\n"):
                    handle.seek(line_start)
                    break
                try:
                    item = json.loads(line.decode("utf-8"))
                    if isinstance(item, dict) and _event_from_json(conn, item):
                        imported += 1
                except (UnicodeDecodeError, ValueError, TypeError):
                    malformed += 1
                offset = handle.tell()
        conn.execute(
            """
            INSERT INTO activity_ingest_state(stream_path, byte_offset, updated_at)
            VALUES(?,?,?) ON CONFLICT(stream_path) DO UPDATE SET
                byte_offset=excluded.byte_offset, updated_at=excluded.updated_at
            """,
            (str(spool), offset, iso_now()),
        )

    heartbeat_path = base / HEARTBEAT_RELATIVE_PATH
    if heartbeat_path.exists():
        try:
            heartbeat = json.loads(heartbeat_path.read_text(encoding="utf-8"))
            if isinstance(heartbeat, dict):
                record_heartbeat(
                    conn,
                    source=str(heartbeat.get("source") or NATIVE_SOURCE),
                    instance_id=str(heartbeat.get("instance_id") or "unknown"),
                    started_at=heartbeat.get("started_at") or heartbeat.get("observed_at") or iso_now(),
                    observed_at=heartbeat.get("observed_at"),
                    monotonic_seconds=heartbeat.get("monotonic_seconds"),
                    status=str(heartbeat.get("status") or "running"),
                    permissions=heartbeat.get("permissions"),
                    details=heartbeat.get("details"),
                    dropped_events=int(heartbeat.get("dropped_events") or 0),
                    commit=False,
                )
        except (OSError, ValueError, TypeError):
            malformed += 1
    pruned = 0
    today_key = date.today().isoformat()
    maintenance = conn.execute(
        "SELECT value FROM activity_settings WHERE key='last_retention_prune'"
    ).fetchone()
    if not maintenance or maintenance["value"] != today_key:
        pruned = prune_activity(conn)
        conn.execute(
            """
            INSERT INTO activity_settings(key, value, updated_at) VALUES(?,?,?)
            ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at
            """,
            ("last_retention_prune", today_key, iso_now()),
        )
    conn.commit()
    return {"imported": imported, "malformed": malformed,
            "offset": offset, "pruned": pruned}


def _overlap_seconds(start: datetime, end: datetime,
                     lower: datetime, upper: datetime) -> float:
    return max(0.0, (min(end, upper) - max(start, lower)).total_seconds())


def _legacy_rollup(conn, day: date) -> dict:
    lower = datetime.combine(day, datetime.min.time())
    upper = lower + timedelta(days=1)
    rows = conn.execute(
        """
        SELECT app, doc_path, started_at, ended_at, seconds
        FROM activity_sessions
        WHERE datetime(ended_at) >= datetime(?) AND datetime(started_at) < datetime(?)
        ORDER BY datetime(started_at)
        """,
        (lower.isoformat(), upper.isoformat()),
    ).fetchall()
    apps: dict[str, float] = {}
    files: dict[str, float] = {}
    projects: dict[str, float] = {}
    total = 0.0
    for row in rows:
        start, end = _local_naive(row["started_at"]), _local_naive(row["ended_at"])
        wall = max(1.0, (end - start).total_seconds())
        seconds = min(float(row["seconds"]), wall)
        overlap = _overlap_seconds(start, end, lower, upper)
        amount = seconds * (overlap / wall)
        total += amount
        apps[row["app"]] = apps.get(row["app"], 0.0) + amount
        if row["doc_path"]:
            files[row["doc_path"]] = files.get(row["doc_path"], 0.0) + amount
            linked = conn.execute(
                """
                SELECT linked_to FROM entries WHERE file_path=?
                  AND COALESCE(linked_to,'') != ''
                ORDER BY datetime(saved_at) DESC LIMIT 1
                """,
                (row["doc_path"],),
            ).fetchone()
            project = (linked["linked_to"] if linked else None) \
                or _project_for_path(row["doc_path"]) or "unassigned"
            projects[project] = projects.get(project, 0.0) + amount
    return {
        "total_seconds": int(round(total)),
        "apps": sorted(((k, int(round(v))) for k, v in apps.items()), key=lambda x: -x[1]),
        "files": sorted(((k, int(round(v))) for k, v in files.items()), key=lambda x: -x[1]),
        "projects": sorted(((k, int(round(v))) for k, v in projects.items()), key=lambda x: -x[1]),
    }


def activity_rollup(conn, day: date, *, now: Optional[datetime] = None,
                    ingest: bool = True) -> dict:
    """Reduce immutable evidence into transparent, day-bounded metrics."""
    if ingest:
        ingest_spool(conn)
    now = now or datetime.now()
    lower = datetime.combine(day, datetime.min.time())
    upper = lower + timedelta(days=1)
    scan_lower = lower - timedelta(seconds=MAX_OBSERVED_GAP_SECONDS)
    scan_upper = upper + timedelta(seconds=MAX_OBSERVED_GAP_SECONDS)
    rows = conn.execute(
        """
        SELECT * FROM activity_events
        WHERE datetime(occurred_at) >= datetime(?) AND datetime(occurred_at) < datetime(?)
        ORDER BY datetime(occurred_at), id
        """,
        (scan_lower.isoformat(), scan_upper.isoformat()),
    ).fetchall()
    snapshots = [row for row in rows if row["event_type"] == "snapshot"]
    legacy = _legacy_rollup(conn, day)
    if not snapshots:
        settings = activity_settings()
        return {
            **legacy,
            "engaged_seconds": legacy["total_seconds"],
            "focused_seconds": legacy["total_seconds"],
            "runtime_seconds": 0,
            "observed_seconds": legacy["total_seconds"],
            "unknown_seconds": 0,
            "session_seconds": legacy["total_seconds"],
            "coverage_percent": 100.0 if legacy["total_seconds"] else 0.0,
            "tracking_since": None,
            "last_observed_at": None,
            "collector_status": "legacy" if legacy["total_seconds"] else "unobserved",
            "collector_message": "Legacy session estimate" if legacy["total_seconds"] else "No collector evidence",
            "permissions": {}, "required_permissions": {}, "missing_permissions": [],
            "watch_roots": {}, "unavailable_roots": [],
            "event_count": len(rows), "mode": "legacy",
        }

    observed = engaged = focused = 0.0
    apps: dict[str, float] = {}
    files: dict[str, float] = {}
    projects: dict[str, float] = {}
    # Build source-local intervals first. During migration both collectors may
    # run; a boundary sweep picks one interval (native first) so overlap is
    # never double-counted while older Python evidence remains visible.
    grouped: dict[tuple[str, str], list] = {}
    for row in snapshots:
        grouped.setdefault((row["source"], row["instance_id"] or ""), []).append(row)
    segments: list[dict] = []
    for (source, _instance), source_rows in grouped.items():
        source_rows.sort(key=lambda row: (
            row["monotonic_seconds"] is None,
            float(row["monotonic_seconds"] or 0),
            _local_naive(row["occurred_at"]),
        ))
        for current, following in zip(source_rows, source_rows[1:]):
            start = _local_naive(current["occurred_at"])
            wall_end = _local_naive(following["occurred_at"])
            delta = (wall_end - start).total_seconds()
            if (current["monotonic_seconds"] is not None
                    and following["monotonic_seconds"] is not None):
                monotonic_delta = (float(following["monotonic_seconds"])
                                   - float(current["monotonic_seconds"]))
                if 0 < monotonic_delta <= MAX_OBSERVED_GAP_SECONDS:
                    delta = monotonic_delta
            if delta <= 0 or delta > MAX_OBSERVED_GAP_SECONDS:
                continue
            end = start + timedelta(seconds=delta)
            clipped_start, clipped_end = max(start, lower), min(end, upper)
            if clipped_end <= clipped_start:
                continue
            segments.append({
                "start": clipped_start, "end": clipped_end, "row": current,
                "priority": 3 if source == NATIVE_SOURCE else 2,
            })
    legacy_rows = conn.execute(
        """
        SELECT app, window_title, doc_path, started_at, ended_at, seconds
        FROM activity_sessions
        WHERE datetime(ended_at) >= datetime(?) AND datetime(started_at) < datetime(?)
        ORDER BY datetime(started_at)
        """,
        (scan_lower.isoformat(), scan_upper.isoformat()),
    ).fetchall()
    for row in legacy_rows:
        start = _local_naive(row["started_at"])
        # Old checkpoints counted the first sample interval even when
        # ended_at equaled started_at. Preserve that evidence during migration.
        end = max(_local_naive(row["ended_at"]),
                  start + timedelta(seconds=max(0, int(row["seconds"]))))
        clipped_start, clipped_end = max(start, lower), min(end, upper)
        if clipped_end <= clipped_start:
            continue
        segments.append({
            "start": clipped_start, "end": clipped_end,
            "row": {
                "app": row["app"], "idle_seconds": 0,
                "doc_path": row["doc_path"],
                "project_path": None,
            },
            "priority": 1,
        })
    boundaries = sorted({point for segment in segments
                         for point in (segment["start"], segment["end"])})
    for start, end in zip(boundaries, boundaries[1:]):
        candidates = [segment for segment in segments
                      if segment["start"] <= start and segment["end"] >= end]
        if not candidates:
            continue
        chosen = max(candidates, key=lambda segment: segment["priority"])
        current = chosen["row"]
        amount = (end - start).total_seconds()
        observed += amount
        if current["app"]:
            focused += amount
        idle = current["idle_seconds"]
        if current["app"] and idle is not None and float(idle) < ENGAGED_IDLE_SECONDS:
            engaged += amount
            apps[current["app"]] = apps.get(current["app"], 0.0) + amount
            if current["doc_path"]:
                files[current["doc_path"]] = files.get(current["doc_path"], 0.0) + amount
            project = current["project_path"] or _project_for_path(current["doc_path"])
            if project:
                projects[project] = projects.get(project, 0.0) + amount

    inferred_times = [
        _local_naive(row["occurred_at"]) for row in rows
        if row["event_type"] == "inferred_activity" and lower <= _local_naive(row["occurred_at"]) < upper
    ]
    first_candidates = [segment["start"] for segment in segments] + inferred_times
    last_candidates = [segment["end"] for segment in segments] + inferred_times
    first = min(first_candidates,
                default=max(lower, _local_naive(snapshots[0]["occurred_at"])))
    last = max(last_candidates,
               default=min(upper, _local_naive(snapshots[-1]["occurred_at"])))
    heartbeats = conn.execute(
        "SELECT * FROM activity_heartbeats ORDER BY datetime(observed_at) DESC"
    ).fetchall()
    heartbeat = heartbeats[0] if heartbeats else None
    permissions: dict = {}
    heartbeat_details: dict = {}
    status = "stale"
    message = "Collector heartbeat is stale"
    if heartbeat:
        try:
            permissions = json.loads(heartbeat["permissions"] or "{}")
        except ValueError:
            permissions = {}
        try:
            heartbeat_details = json.loads(heartbeat["details"] or "{}")
        except ValueError:
            heartbeat_details = {}
        heartbeat_at = _local_naive(heartbeat["observed_at"])
        if day == now.date() and heartbeat_at > last:
            last = min(upper, heartbeat_at, now)
        age = max(0.0, (now - heartbeat_at).total_seconds())
        status = heartbeat["status"]
        if status == "running" and age <= HEALTHY_AFTER_SECONDS:
            status, message = "healthy", "Collector is live"
        elif status == "paused":
            message = "Tracking is paused"
        elif age > HEALTHY_AFTER_SECONDS:
            status, message = "stale", f"No heartbeat for {int(age)}s"
    session = max(0.0, (last - first).total_seconds())
    unknown = max(0.0, session - observed)
    settings = activity_settings()
    required_permissions = {
        "accessibility": settings.get("privacy_mode") != "basic",
        "input_monitoring": settings.get("privacy_mode") != "basic",
        "screen_recording": settings.get("privacy_mode") == "deep"
            and settings.get("screen_capture") == "transitions",
    }
    missing_permissions = [
        name for name, required in required_permissions.items()
        if required and not permissions.get(name, False)
    ]
    watch_roots = heartbeat_details.get("watch_root_status") \
        if isinstance(heartbeat_details.get("watch_root_status"), dict) else {}
    unavailable_roots = [
        path for path, root_status in watch_roots.items()
        if root_status not in {"watching"}
    ]

    runtime = 0.0
    starts: dict[str, datetime] = {}
    for row in rows:
        if row["event_type"] not in {"command_start", "command_end"}:
            continue
        try:
            payload = json.loads(row["payload"] or "{}")
        except ValueError:
            payload = {}
        command_id = str(payload.get("command_id") or "")
        if not command_id:
            continue
        when = _local_naive(row["occurred_at"])
        if row["event_type"] == "command_start":
            starts[command_id] = when
        elif command_id in starts:
            runtime += _overlap_seconds(starts.pop(command_id), when, lower, upper)
    runtime_end = min(now, upper, last)
    for start in starts.values():
        runtime += _overlap_seconds(start, runtime_end, lower, upper)

    def ranked(values: dict[str, float]) -> list[tuple[str, int]]:
        return sorted(((k, int(round(v))) for k, v in values.items()), key=lambda x: -x[1])

    work_session = current_work_session(conn, now=now) if day == now.date() else {
        "started_at": None, "ended_at": None, "seconds": 0,
    }
    return {
        "total_seconds": int(round(engaged)),
        "engaged_seconds": int(round(engaged)),
        "focused_seconds": int(round(focused)),
        "runtime_seconds": int(round(runtime)),
        "observed_seconds": int(round(observed)),
        "unknown_seconds": int(round(unknown)),
        "session_seconds": int(round(session)),
        "coverage_percent": round((observed / session * 100.0) if session else 0.0, 1),
        "tracking_since": first.isoformat(timespec="seconds"),
        "last_observed_at": last.isoformat(timespec="seconds"),
        "collector_status": status,
        "collector_message": message,
        "permissions": permissions,
        "required_permissions": required_permissions,
        "missing_permissions": missing_permissions,
        "watch_roots": watch_roots,
        "unavailable_roots": unavailable_roots,
        "event_count": len(rows),
        "mode": "evidence",
        "work_session_started_at": work_session["started_at"],
        "work_session_ended_at": work_session["ended_at"],
        "work_session_seconds": work_session["seconds"],
        "apps": ranked(apps), "files": ranked(files), "projects": ranked(projects),
    }


def current_work_session(conn, *, now: Optional[datetime] = None) -> dict:
    """Cross-midnight evidence span, stopping after a four-hour evidence gap."""
    now = now or datetime.now()
    lower = now - timedelta(hours=18)
    points: list[datetime] = []
    rows = conn.execute(
        """
        SELECT occurred_at, event_type FROM activity_events
        WHERE datetime(occurred_at) >= datetime(?) AND datetime(occurred_at) <= datetime(?)
          AND event_type IN (
            'snapshot','app_activated','input','command_start','command_end',
            'file_changed','screen_capture','inferred_activity','collector_started',
            'session_start','session_end'
          )
        ORDER BY datetime(occurred_at)
        """,
        (lower.isoformat(), now.isoformat()),
    ).fetchall()
    points.extend(_local_naive(row["occurred_at"]) for row in rows)
    sessions = conn.execute(
        """
        SELECT started_at, ended_at, seconds FROM activity_sessions
        WHERE datetime(ended_at) >= datetime(?) AND datetime(started_at) <= datetime(?)
        """,
        (lower.isoformat(), now.isoformat()),
    ).fetchall()
    for row in sessions:
        start = _local_naive(row["started_at"])
        points.append(start)
        points.append(max(_local_naive(row["ended_at"]),
                          start + timedelta(seconds=max(0, int(row["seconds"])))))
    heartbeat = conn.execute(
        "SELECT observed_at FROM activity_heartbeats ORDER BY datetime(observed_at) DESC LIMIT 1"
    ).fetchone()
    if heartbeat:
        heartbeat_at = _local_naive(heartbeat["observed_at"])
        if heartbeat_at <= now and (now - heartbeat_at).total_seconds() <= HEALTHY_AFTER_SECONDS:
            points.append(heartbeat_at)
    points = sorted(set(point for point in points if lower <= point <= now))
    if not points:
        return {"started_at": None, "ended_at": None, "seconds": 0}
    manual = conn.execute(
        """
        SELECT event_type, occurred_at FROM activity_events
        WHERE event_type IN ('session_start','session_end')
          AND datetime(occurred_at) <= datetime(?)
        ORDER BY datetime(occurred_at) DESC LIMIT 1
        """,
        (now.isoformat(),),
    ).fetchone()
    manual_start = None
    if manual and manual["event_type"] == "session_start":
        manual_start = _local_naive(manual["occurred_at"])
        points = [point for point in points if point >= manual_start]
        if manual_start not in points:
            points.insert(0, manual_start)
    elif manual and manual["event_type"] == "session_end":
        boundary = _local_naive(manual["occurred_at"])
        points = [point for point in points if point > boundary]
        if not points:
            return {"started_at": None, "ended_at": boundary.isoformat(timespec="seconds"),
                    "seconds": 0}
    end = points[-1]
    if manual_start is not None:
        start = manual_start
    else:
        start = end
        for point in reversed(points[:-1]):
            if (start - point).total_seconds() > WORK_SESSION_BREAK_SECONDS:
                break
            start = point
    return {
        "started_at": start.isoformat(timespec="seconds"),
        "ended_at": end.isoformat(timespec="seconds"),
        "seconds": max(0, int((end - start).total_seconds())),
    }


def record_session_boundary(conn, boundary: str, *, at: Optional[str] = None) -> None:
    if boundary not in {"start", "end"}:
        raise ValueError("session boundary must be start or end")
    occurred = _local_naive(at) if at else datetime.now()
    record_event(
        conn, f"session_{boundary}", source="list-user", occurred_at=occurred,
        confidence=1.0, payload={"basis": "user-declared work session boundary"},
    )


def command_event(conn, event_type: str, *, command_id: str, cwd: str,
                  command: str = "", exit_status: Optional[int] = None,
                  pid: Optional[int] = None, tty: str = "") -> bool:
    settings = activity_settings()
    mode = settings.get("command_capture", "redacted")
    if mode == "off":
        command_value = ""
    elif mode == "full":
        command_value = command
    else:
        first = command.strip().split(maxsplit=1)[0] if command.strip() else ""
        digest = hashlib.sha256(command.encode("utf-8")).hexdigest()[:16] if command else ""
        command_value = f"{first} · sha256:{digest}" if first else ""
    project = _project_for_path(cwd)
    return record_event(
        conn, event_type, source="list-shell", process_id=pid,
        doc_path=cwd, project_path=project, confidence=1.0,
        payload={"command_id": command_id, "command": command_value,
                 "exit_status": exit_status, "tty": tty},
    )


def record_inferred_markers(conn, day: date, *, entries: Optional[list] = None) -> int:
    """Recover evidence anchors from captures and Git without inventing time.

    These markers may expand the visible session span, but never add engaged
    or observed seconds. Their only purpose is to say "evidence exists here"
    and leave the surrounding duration unknown.
    """
    lower = datetime.combine(day, datetime.min.time())
    upper = lower + timedelta(days=1)
    if entries is None:
        entries = conn.execute(
            """
            SELECT file_path, linked_to, saved_at, summary FROM entries
            WHERE datetime(saved_at) >= datetime(?) AND datetime(saved_at) < datetime(?)
            ORDER BY datetime(saved_at)
            """,
            (lower.isoformat(), upper.isoformat()),
        ).fetchall()
    inserted = 0
    for entry in entries:
        path = entry["file_path"]
        when = entry["saved_at"]
        event_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"list:capture:{path}:{when}"))
        inserted += int(record_event(
            conn, "inferred_activity", source="list-reconstruction",
            event_uuid=event_id, occurred_at=when, app="List Capture",
            doc_path=path, project_path=entry["linked_to"], confidence=0.8,
            inferred=True,
            payload={"basis": "saved capture", "summary": entry["summary"] or ""},
            commit=False,
        ))
    try:
        from file_memory_git import _git, registered_repos

        for repo in registered_repos():
            log = _git(
                repo, "log", "--all", f"--since={lower.isoformat()}",
                f"--until={upper.isoformat()}", "--format=%cI%x09%H%x09%s",
            )
            for line in log.splitlines():
                parts = line.split("\t", 2)
                if len(parts) != 3:
                    continue
                when, commit_hash, subject = parts
                event_id = str(uuid.uuid5(
                    uuid.NAMESPACE_URL, f"list:git:{repo}:{commit_hash}"
                ))
                inserted += int(record_event(
                    conn, "inferred_activity", source="list-reconstruction",
                    event_uuid=event_id, occurred_at=when, app="Git",
                    project_path=str(repo), confidence=0.95, inferred=True,
                    payload={"basis": "git commit", "commit": commit_hash,
                             "subject": subject}, commit=False,
                ))
    except (OSError, ValueError):
        pass
    if inserted:
        conn.commit()
    return inserted


def prune_activity(conn, *, retention_days: Optional[int] = None) -> int:
    days = int(retention_days or activity_settings().get("retention_days", 90))
    cutoff = datetime.now() - timedelta(days=max(1, days))
    cur = conn.execute(
        "DELETE FROM activity_events WHERE datetime(occurred_at) < datetime(?)",
        (cutoff.isoformat(),),
    )
    screen_dir = _resolve_base_dir() / "activity" / "screens"
    cutoff_timestamp = cutoff.timestamp()
    for cleanup_dir in (screen_dir, _resolve_base_dir() / "previews"):
        if cleanup_dir.is_dir():
            for path in cleanup_dir.glob("*.png"):
                try:
                    if path.stat().st_mtime < cutoff_timestamp:
                        path.unlink()
                except OSError:
                    pass
    conn.commit()
    # Terminal-session anchors are pruned above (source-agnostic delete); prune
    # the parallel summary cache on the same retention so it can't grow forever.
    try:
        from file_memory_terminal import prune_summary_cache

        prune_summary_cache(retention_days=days)
    except Exception:
        pass
    return cur.rowcount


SHELL_BLOCK_BEGIN = "# >>> List activity integration >>>"
SHELL_BLOCK_END = "# <<< List activity integration <<<"


def install_shell_integration(*, rc_path: Optional[Path] = None) -> Path:
    """Install opt-in zsh hooks that emit task start/end evidence.

    Full commands reach the local CLI, but the default persistence policy
    stores only the executable name plus a short hash. Users can select off
    or full capture explicitly in activity settings.
    """
    base = _resolve_base_dir()
    destination = base / "activity" / "list-activity.zsh"
    destination.parent.mkdir(parents=True, exist_ok=True)
    cli = Path(__file__).resolve().parent / "file_memory.py"
    script = f'''# Generated by List. Re-run `file_memory.py activity install-shell` after moving the checkout.
typeset -g _LIST_ACTIVITY_COMMAND_ID=""
typeset -g _LIST_ACTIVITY_COMMAND_TEXT=""

_list_activity_preexec() {{
  _LIST_ACTIVITY_COMMAND_ID="$(uuidgen 2>/dev/null || printf '%s-%s' "$$" "$EPOCHREALTIME")"
  _LIST_ACTIVITY_COMMAND_TEXT="$1"
  /usr/bin/python3 {str(cli)!r} activity command-start \\
    --id "$_LIST_ACTIVITY_COMMAND_ID" --cwd "$PWD" --command "$1" \\
    --pid "$$" --tty "${{TTY:-}}" >/dev/null 2>&1 &!
}}

_list_activity_precmd() {{
  local command_status=$?
  if [[ -n "$_LIST_ACTIVITY_COMMAND_ID" ]]; then
    /usr/bin/python3 {str(cli)!r} activity command-end \\
      --id "$_LIST_ACTIVITY_COMMAND_ID" --cwd "$PWD" \\
      --command "$_LIST_ACTIVITY_COMMAND_TEXT" --status "$command_status" \\
      --pid "$$" --tty "${{TTY:-}}" >/dev/null 2>&1 &!
    _LIST_ACTIVITY_COMMAND_ID=""
    _LIST_ACTIVITY_COMMAND_TEXT=""
  fi
}}

autoload -Uz add-zsh-hook
add-zsh-hook preexec _list_activity_preexec
add-zsh-hook precmd _list_activity_precmd
'''
    destination.write_text(script, encoding="utf-8")
    rc = rc_path or (Path.home() / ".zshrc")
    existing = rc.read_text(encoding="utf-8") if rc.exists() else ""
    block = f'{SHELL_BLOCK_BEGIN}\nsource {str(destination)!r}\n{SHELL_BLOCK_END}'
    if SHELL_BLOCK_BEGIN in existing and SHELL_BLOCK_END in existing:
        before = existing.split(SHELL_BLOCK_BEGIN, 1)[0].rstrip()
        after = existing.split(SHELL_BLOCK_END, 1)[1].lstrip("\n")
        updated = before + "\n" + block + "\n" + after
    else:
        updated = existing.rstrip() + ("\n\n" if existing.strip() else "") + block + "\n"
    rc.write_text(updated, encoding="utf-8")
    return destination


def uninstall_shell_integration(*, rc_path: Optional[Path] = None) -> bool:
    rc = rc_path or (Path.home() / ".zshrc")
    if not rc.exists():
        return False
    existing = rc.read_text(encoding="utf-8")
    if SHELL_BLOCK_BEGIN not in existing or SHELL_BLOCK_END not in existing:
        return False
    before = existing.split(SHELL_BLOCK_BEGIN, 1)[0].rstrip()
    after = existing.split(SHELL_BLOCK_END, 1)[1].lstrip("\n")
    rc.write_text(before + ("\n\n" if before and after else "\n") + after,
                  encoding="utf-8")
    return True


def activity_status(conn) -> dict:
    ingest = ingest_spool(conn)
    today = activity_rollup(conn, date.today(), ingest=False)
    heartbeats = []
    for row in conn.execute(
        "SELECT * FROM activity_heartbeats ORDER BY datetime(observed_at) DESC"
    ).fetchall():
        item = dict(row)
        for key in ("permissions", "details"):
            try:
                item[key] = json.loads(item.get(key) or "{}")
            except ValueError:
                item[key] = {}
        heartbeats.append(item)
    volumes = [dict(row) for row in conn.execute(
        """
        SELECT volume_path, event_type, occurred_at, payload
        FROM activity_events WHERE event_type IN ('volume_mounted','volume_unmounted')
        ORDER BY datetime(occurred_at) DESC LIMIT 30
        """
    ).fetchall()]
    return {
        "settings": activity_settings(), "ingest": ingest,
        "today": today, "heartbeats": heartbeats, "volume_events": volumes,
        "launch_agent": collector_launch_status(),
    }


def _collector_plist_path() -> Path:
    return Path.home() / "Library" / "LaunchAgents" / f"{DEV_AGENT_LABEL}.plist"


def _launchctl_domain() -> str:
    return f"gui/{os.getuid()}"


def install_bundled_collector(app_path: Optional[Path] = None) -> Path:
    """Development fallback for ad-hoc builds.

    Production builds register the same embedded executable using
    SMAppService. An ad-hoc checkout has no stable Team ID, so this explicit
    user LaunchAgent keeps the collector alive while retaining the helper's
    own executable identity for TCC permissions.
    """
    app = app_path or (Path(__file__).resolve().parent / "bar" / "List.app")
    executable = (app / "Contents" / "Library" / "LoginItems"
                  / "ListActivityCollector.app" / "Contents" / "MacOS"
                  / "ListActivityCollector")
    if not executable.is_file():
        raise FileNotFoundError(f"Built collector not found: {executable}")
    logs = _resolve_base_dir() / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    plist = {
        "Label": DEV_AGENT_LABEL,
        "ProgramArguments": [str(executable)],
        "RunAtLoad": True,
        "KeepAlive": True,
        "ProcessType": "Interactive",
        "EnvironmentVariables": {"FILE_MEMORY_BASE_DIR": str(_resolve_base_dir())},
        "StandardOutPath": str(logs / "activity-collector.out.log"),
        "StandardErrorPath": str(logs / "activity-collector.err.log"),
    }
    path = _collector_plist_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "wb") as handle:
        plistlib.dump(plist, handle)
    subprocess.run(
        ["launchctl", "bootout", f"{_launchctl_domain()}/{DEV_AGENT_LABEL}"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15,
    )
    result = subprocess.run(
        ["launchctl", "bootstrap", _launchctl_domain(), str(path)],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=15,
    )
    if result.returncode != 0:
        raise ValueError(f"collector bootstrap failed: {result.stdout.strip()}")
    return path


def uninstall_bundled_collector() -> bool:
    subprocess.run(
        ["launchctl", "bootout", f"{_launchctl_domain()}/{DEV_AGENT_LABEL}"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15,
    )
    path = _collector_plist_path()
    if path.exists():
        path.unlink()
        return True
    return False


def collector_launch_status() -> dict:
    result = None
    active_label = DEV_AGENT_LABEL
    for label in (PRODUCTION_AGENT_LABEL, DEV_AGENT_LABEL):
        probe = subprocess.run(
            ["launchctl", "print", f"{_launchctl_domain()}/{label}"],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=10,
        )
        if probe.returncode == 0:
            result = probe
            active_label = label
            break
        if result is None:
            result = probe
    assert result is not None
    state = "not_installed" if not _collector_plist_path().exists() else "not_loaded"
    pid = None
    if result.returncode == 0:
        for line in result.stdout.splitlines():
            stripped = line.strip()
            if stripped.startswith("state ="):
                state = stripped.split("=", 1)[1].strip()
            elif stripped.startswith("pid ="):
                try:
                    pid = int(stripped.split("=", 1)[1].strip())
                except ValueError:
                    pass
    else:
        # Ad-hoc builds can be blocked from registering a LaunchAgent. The
        # native List app then owns the exact bundled helper as a supervised
        # child; report that real running process instead of claiming tracking
        # is dead merely because launchd is not its parent.
        direct = subprocess.run(
            ["pgrep", "-f", "ListActivityCollector.app/Contents/MacOS/ListActivityCollector"],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, timeout=5,
        )
        direct_pids = [int(value) for value in direct.stdout.split() if value.isdigit()]
        if direct.returncode == 0 and direct_pids:
            state = "running"
            pid = direct_pids[0]
            active_label = "com.list.activity-collector.embedded"
    return {"label": active_label, "state": state, "pid": pid,
            "plist": str(_collector_plist_path())}
