#!/usr/bin/env python3
from __future__ import annotations

"""Deterministic rollups over recorded activity evidence.

Split from the former ``file_memory_activity`` monolith without behavior
change.  These reducers derive the day rollup and the current work session
from the facts ``file_memory_activity_events`` recorded, without converting
missing coverage into inactivity.  Read-only over the evidence: the only write
they trigger is the spool ingestion they share with the rest of the lane.
"""

import json
import heapq
from datetime import date, datetime, timedelta
from typing import Optional

from file_memory_activity_events import (
    ENGAGED_IDLE_SECONDS,
    HEALTHY_AFTER_SECONDS,
    MAX_OBSERVED_GAP_SECONDS,
    NATIVE_SOURCE,
    WORK_SESSION_BREAK_SECONDS,
    _local_naive,
    _project_for_path,
    activity_settings,
    ingest_spool,
)


def _overlap_seconds(start: datetime, end: datetime,
                     lower: datetime, upper: datetime) -> float:
    return max(0.0, (min(end, upper) - max(start, lower)).total_seconds())


def _visible_segments(segments: list) -> list:
    """Sweep interval endpoints in O(n log n), preserving source priority.

    Equal priorities retain the original insertion order, matching the old
    max(candidates) behavior. Ended intervals are discarded lazily from the
    heap; every selected interval spans the whole next endpoint interval.
    """
    boundaries = sorted({point for segment in segments
                         for point in (segment["start"], segment["end"])})
    starts = sorted(enumerate(segments), key=lambda pair: pair[1]["start"])
    active = []
    cursor = 0
    result = []
    for start, end in zip(boundaries, boundaries[1:]):
        while cursor < len(starts) and starts[cursor][1]["start"] <= start:
            index, segment = starts[cursor]
            heapq.heappush(active, (-segment["priority"], index))
            cursor += 1
        while active and segments[active[0][1]]["end"] <= start:
            heapq.heappop(active)
        if active:
            result.append((start, end, segments[active[0][1]]["row"]))
    return result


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
        WHERE occurred_at >= ? AND occurred_at < ?
          AND datetime(occurred_at) >= datetime(?) AND datetime(occurred_at) < datetime(?)
        ORDER BY datetime(occurred_at), id
        """,
        # Use the existing text index to narrow the candidates before SQLite
        # normalizes offsets. The extra calendar day on either side retains
        # ISO timestamps whose UTC offset moves them across the boundary.
        ((scan_lower - timedelta(days=1)).date().isoformat(),
         (scan_upper + timedelta(days=1)).date().isoformat(),
         scan_lower.isoformat(), scan_upper.isoformat()),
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
    for start, end, current in _visible_segments(segments):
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
