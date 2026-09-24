#!/usr/bin/env python3
from __future__ import annotations

"""Activity constants, settings, and the immutable evidence write path.

Split from the former ``file_memory_activity`` monolith without behavior
change.  Collectors append facts here and nothing in this module derives a
human-facing metric: event recording (``record_event``, ``record_heartbeat``),
spool ingestion (``ingest_spool``), the session / command / inferred markers,
and retention pruning.  The deterministic reducers live in
``file_memory_activity_rollup``.
"""

import hashlib
import json
import os
import re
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
