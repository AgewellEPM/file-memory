"""Project-scoped Kanban tasks with an append-only activity history.

The task store is intentionally independent of the CLI and desktop UI.  It
accepts an existing SQLite connection, uses canonical absolute project paths
as its tenancy boundary, and records every meaningful mutation in
``project_task_events``.  Calendar-day views are consequently based on what
happened on a day, rather than on a task's latest ``updated_at`` value.

Deleting a task is a soft operation: :func:`delete_task` is an alias for
:func:`archive_task`.  That keeps task history available for journals,
billing, and audit views while hiding archived cards from the default board.
"""

from __future__ import annotations

import json
import os
import sqlite3
import uuid
from datetime import date, datetime
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple, Union


LANES: Tuple[str, ...] = (
    "backlog",
    "todo",
    "in_progress",
    "blocked",
    "done",
)

_UNSET = object()

_TASK_COLUMNS: Tuple[str, ...] = (
    "id",
    "project_path",
    "title",
    "description",
    "lane",
    "position",
    "labels",
    "due_at",
    "created_at",
    "updated_at",
    "archived_at",
)
_TASK_SELECT = ", ".join("t.%s" % column for column in _TASK_COLUMNS)

_EVENT_COLUMNS: Tuple[str, ...] = (
    "id",
    "event_uuid",
    "task_id",
    "project_path",
    "event_type",
    "occurred_at",
    "from_lane",
    "to_lane",
    "payload",
)


class TaskNotFoundError(LookupError):
    """Raised when a task is absent from the requested project."""


class InvalidLaneError(ValueError):
    """Raised when a lane is not one of :data:`LANES`."""


def canonical_project_path(project_path: Union[str, os.PathLike]) -> str:
    """Return the stable absolute identity used to isolate a project.

    The path does not need to exist.  That is important for archived projects:
    their boards remain readable even after the working tree has moved or been
    disconnected.
    """

    if project_path is None:
        raise ValueError("project_path is required")
    try:
        raw = os.fspath(project_path)
    except TypeError as exc:
        raise ValueError("project_path must be a path") from exc
    if isinstance(raw, bytes):
        raw = os.fsdecode(raw)
    if not str(raw).strip():
        raise ValueError("project_path is required")
    return str(Path(raw).expanduser().resolve(strict=False))


def ensure_tasks_schema(conn: sqlite3.Connection) -> None:
    """Create the task tables, indexes, and event immutability guards."""

    # Task rows are never hard-deleted by this module.  Enabling foreign keys
    # also makes a direct task DELETE fail once its first event exists.
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS project_tasks (
            id           TEXT PRIMARY KEY,
            project_path TEXT NOT NULL,
            title        TEXT NOT NULL,
            description  TEXT NOT NULL DEFAULT '',
            lane         TEXT NOT NULL CHECK (
                lane IN ('backlog', 'todo', 'in_progress', 'blocked', 'done')
            ),
            position     INTEGER NOT NULL CHECK (position >= -1),
            labels       TEXT NOT NULL DEFAULT '[]',
            due_at       TEXT,
            created_at   TEXT NOT NULL,
            updated_at   TEXT NOT NULL,
            archived_at  TEXT
        );

        CREATE INDEX IF NOT EXISTS idx_project_tasks_board
            ON project_tasks(project_path, lane, archived_at, position);
        CREATE INDEX IF NOT EXISTS idx_project_tasks_updated
            ON project_tasks(project_path, updated_at, id);

        CREATE TABLE IF NOT EXISTS project_task_events (
            id           INTEGER PRIMARY KEY AUTOINCREMENT,
            event_uuid   TEXT NOT NULL UNIQUE,
            task_id      TEXT NOT NULL,
            project_path TEXT NOT NULL,
            event_type   TEXT NOT NULL CHECK (
                event_type IN ('created', 'updated', 'moved', 'archived')
            ),
            occurred_at  TEXT NOT NULL,
            from_lane    TEXT,
            to_lane      TEXT,
            payload      TEXT NOT NULL DEFAULT '{}',
            FOREIGN KEY(task_id) REFERENCES project_tasks(id) ON DELETE RESTRICT
        );

        CREATE INDEX IF NOT EXISTS idx_project_task_events_project_day
            ON project_task_events(project_path, occurred_at, id);
        CREATE INDEX IF NOT EXISTS idx_project_task_events_task
            ON project_task_events(task_id, occurred_at, id);

        CREATE TRIGGER IF NOT EXISTS project_task_events_no_update
        BEFORE UPDATE ON project_task_events
        BEGIN
            SELECT RAISE(ABORT, 'project_task_events are immutable');
        END;

        CREATE TRIGGER IF NOT EXISTS project_task_events_no_delete
        BEFORE DELETE ON project_task_events
        BEGIN
            SELECT RAISE(ABORT, 'project_task_events are immutable');
        END;

        -- UNIQUE alone is not sufficient for an immutable log because an
        -- INSERT OR REPLACE could otherwise replace an existing UUID.
        CREATE TRIGGER IF NOT EXISTS project_task_events_no_replace
        BEFORE INSERT ON project_task_events
        WHEN EXISTS (
            SELECT 1 FROM project_task_events
             WHERE event_uuid = NEW.event_uuid
                OR (NEW.id >= 0 AND id = NEW.id)
        )
        BEGIN
            SELECT RAISE(ABORT, 'project_task_events are immutable');
        END;
        """
    )
    conn.commit()


def _validate_lane(lane: str) -> str:
    if lane not in LANES:
        raise InvalidLaneError(
            "invalid lane %r (expected one of %s)" % (lane, ", ".join(LANES))
        )
    return lane


def _normalize_day(value: Union[str, date, datetime]) -> str:
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    text = str(value or "").strip()
    try:
        return date.fromisoformat(text).isoformat()
    except (TypeError, ValueError) as exc:
        raise ValueError("day must be an ISO date (YYYY-MM-DD)") from exc


def _normalize_instant(value: Optional[Union[str, date, datetime]] = None) -> str:
    """Normalize an event instant to local, second-resolution ISO text."""

    if value is None:
        parsed = datetime.now()
    elif isinstance(value, datetime):
        parsed = value
    elif isinstance(value, date):
        parsed = datetime.combine(value, datetime.min.time())
    else:
        text = str(value).strip()
        if not text:
            raise ValueError("occurred_at must be a non-empty ISO timestamp")
        if text.endswith(("Z", "z")):
            text = text[:-1] + "+00:00"
        try:
            parsed = datetime.fromisoformat(text)
        except ValueError as exc:
            raise ValueError("occurred_at must be an ISO timestamp") from exc
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone().replace(tzinfo=None)
    return parsed.isoformat(timespec="seconds")


def _normalize_due_at(value: Any) -> Optional[str]:
    if value is None:
        return None
    if isinstance(value, datetime):
        return _normalize_instant(value)
    if isinstance(value, date):
        return value.isoformat()
    text = str(value).strip()
    if not text:
        return None
    # Preserve date-only deadlines because the UI may intentionally omit a
    # time.  Datetime deadlines receive the same normalization as events.
    if len(text) == 10:
        try:
            return date.fromisoformat(text).isoformat()
        except ValueError as exc:
            raise ValueError("due_at must be an ISO date or timestamp") from exc
    try:
        return _normalize_instant(text)
    except ValueError as exc:
        raise ValueError("due_at must be an ISO date or timestamp") from exc


def _normalize_position(position: Optional[int], maximum: int) -> int:
    if position is None:
        return maximum
    if isinstance(position, bool) or not isinstance(position, int):
        raise ValueError("position must be an integer")
    return max(0, min(position, maximum))


def _normalize_labels(labels: Optional[Iterable[str]]) -> List[str]:
    if labels is None:
        return []
    if isinstance(labels, (str, bytes)):
        raise ValueError("labels must be a sequence of strings")
    result: List[str] = []
    seen = set()
    try:
        values = list(labels)
    except TypeError as exc:
        raise ValueError("labels must be a sequence of strings") from exc
    for value in values:
        if not isinstance(value, str):
            raise ValueError("labels must contain only strings")
        label = value.strip()
        if label and label not in seen:
            seen.add(label)
            result.append(label)
    return result


def _decode_labels(raw: str) -> List[str]:
    try:
        decoded = json.loads(raw)
    except (TypeError, ValueError):
        return []
    if not isinstance(decoded, list):
        return []
    return [value for value in decoded if isinstance(value, str)]


def _task_to_dict(row: Sequence[Any]) -> Dict[str, Any]:
    task = dict(zip(_TASK_COLUMNS, row))
    task["position"] = int(task["position"])
    task["labels"] = _decode_labels(task["labels"])
    task["archived"] = task["archived_at"] is not None
    return task


def _event_to_dict(row: Sequence[Any]) -> Dict[str, Any]:
    event = dict(zip(_EVENT_COLUMNS, row))
    try:
        event["payload"] = json.loads(event["payload"])
    except (TypeError, ValueError):
        event["payload"] = {}
    return event


def _fetch_task_row(
    conn: sqlite3.Connection, project_path: str, task_id: str
) -> Optional[Sequence[Any]]:
    return conn.execute(
        "SELECT %s FROM project_tasks t WHERE t.project_path=? AND t.id=?"
        % _TASK_SELECT,
        (project_path, task_id),
    ).fetchone()


def _require_task_row(
    conn: sqlite3.Connection, project_path: str, task_id: str
) -> Sequence[Any]:
    row = _fetch_task_row(conn, project_path, task_id)
    if row is None:
        raise TaskNotFoundError(
            "no task %s in project %s" % (task_id, project_path)
        )
    return row


def _lane_task_ids(
    conn: sqlite3.Connection,
    project_path: str,
    lane: str,
    *,
    excluding: Optional[str] = None,
) -> List[str]:
    sql = (
        "SELECT id FROM project_tasks "
        "WHERE project_path=? AND lane=? AND archived_at IS NULL"
    )
    params: List[Any] = [project_path, lane]
    if excluding is not None:
        sql += " AND id<>?"
        params.append(excluding)
    sql += " ORDER BY position ASC, created_at ASC, id ASC"
    return [row[0] for row in conn.execute(sql, params).fetchall()]


def _write_lane_positions(
    conn: sqlite3.Connection, project_path: str, lane: str, task_ids: Sequence[str]
) -> None:
    for position, task_id in enumerate(task_ids):
        conn.execute(
            "UPDATE project_tasks SET position=? "
            "WHERE id=? AND project_path=? AND lane=? AND archived_at IS NULL",
            (position, task_id, project_path, lane),
        )


def _append_event(
    conn: sqlite3.Connection,
    *,
    task_id: str,
    project_path: str,
    event_type: str,
    occurred_at: str,
    from_lane: Optional[str] = None,
    to_lane: Optional[str] = None,
    payload: Optional[Dict[str, Any]] = None,
) -> None:
    conn.execute(
        """
        INSERT INTO project_task_events(
            event_uuid, task_id, project_path, event_type, occurred_at,
            from_lane, to_lane, payload
        ) VALUES(?,?,?,?,?,?,?,?)
        """,
        (
            uuid.uuid4().hex,
            task_id,
            project_path,
            event_type,
            occurred_at,
            from_lane,
            to_lane,
            json.dumps(payload or {}, sort_keys=True, separators=(",", ":")),
        ),
    )


def create_task(
    conn: sqlite3.Connection,
    project_path: Union[str, os.PathLike],
    title: str,
    *,
    description: str = "",
    lane: str = "backlog",
    position: Optional[int] = None,
    labels: Optional[Iterable[str]] = None,
    due_at: Optional[Union[str, date, datetime]] = None,
    occurred_at: Optional[Union[str, date, datetime]] = None,
    task_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Create a card and append its ``created`` event."""

    project = canonical_project_path(project_path)
    lane = _validate_lane(lane)
    clean_title = str(title or "").strip()
    if not clean_title:
        raise ValueError("title is required")
    clean_description = "" if description is None else str(description)
    clean_labels = _normalize_labels(labels)
    clean_due_at = _normalize_due_at(due_at)
    when = _normalize_instant(occurred_at)
    identifier = str(task_id).strip() if task_id is not None else uuid.uuid4().hex
    if not identifier:
        raise ValueError("task_id cannot be empty")

    with conn:
        lane_ids = _lane_task_ids(conn, project, lane)
        insert_at = _normalize_position(position, len(lane_ids))
        lane_ids.insert(insert_at, identifier)
        conn.execute(
            """
            INSERT INTO project_tasks(
                id, project_path, title, description, lane, position, labels,
                due_at, created_at, updated_at, archived_at
            ) VALUES(?,?,?,?,?,?,?,?,?,?,NULL)
            """,
            (
                identifier,
                project,
                clean_title,
                clean_description,
                lane,
                insert_at,
                json.dumps(clean_labels, separators=(",", ":")),
                clean_due_at,
                when,
                when,
            ),
        )
        _write_lane_positions(conn, project, lane, lane_ids)
        _append_event(
            conn,
            task_id=identifier,
            project_path=project,
            event_type="created",
            occurred_at=when,
            to_lane=lane,
            payload={
                "title": clean_title,
                "description": clean_description,
                "labels": clean_labels,
                "due_at": clean_due_at,
                "position": insert_at,
            },
        )
    return get_task(conn, project, identifier)


def get_task(
    conn: sqlite3.Connection,
    project_path: Union[str, os.PathLike],
    task_id: str,
    *,
    include_archived: bool = True,
) -> Dict[str, Any]:
    """Return one task, enforcing the requested project's tenancy boundary."""

    project = canonical_project_path(project_path)
    row = _require_task_row(conn, project, task_id)
    task = _task_to_dict(row)
    if task["archived"] and not include_archived:
        raise TaskNotFoundError(
            "no active task %s in project %s" % (task_id, project)
        )
    return task


def list_tasks(
    conn: sqlite3.Connection,
    project_path: Union[str, os.PathLike],
    *,
    lane: Optional[str] = None,
    include_archived: bool = False,
    day: Optional[Union[str, date, datetime]] = None,
) -> List[Dict[str, Any]]:
    """List a project's cards in stable board order.

    When ``day`` is supplied, membership is determined by the immutable event
    log.  A task updated today therefore remains visible in yesterday's view if
    it also had an event yesterday.
    """

    project = canonical_project_path(project_path)
    if lane is not None:
        lane = _validate_lane(lane)
    clauses = ["t.project_path=?"]
    params: List[Any] = [project]
    if not include_archived:
        clauses.append("t.archived_at IS NULL")
    if lane is not None:
        clauses.append("t.lane=?")
        params.append(lane)
    if day is not None:
        clauses.append(
            "EXISTS ("
            "SELECT 1 FROM project_task_events e "
            "WHERE e.task_id=t.id AND e.project_path=t.project_path "
            "AND substr(e.occurred_at,1,10)=?"
            ")"
        )
        params.append(_normalize_day(day))

    lane_order = "CASE t.lane " + " ".join(
        "WHEN '%s' THEN %d" % (name, index) for index, name in enumerate(LANES)
    ) + " ELSE 99 END"
    sql = (
        "SELECT %s FROM project_tasks t WHERE %s "
        "ORDER BY CASE WHEN t.archived_at IS NULL THEN 0 ELSE 1 END, "
        "%s, t.position ASC, t.created_at ASC, t.id ASC"
        % (_TASK_SELECT, " AND ".join(clauses), lane_order)
    )
    return [_task_to_dict(row) for row in conn.execute(sql, params).fetchall()]


def update_task(
    conn: sqlite3.Connection,
    project_path: Union[str, os.PathLike],
    task_id: str,
    *,
    title: Any = _UNSET,
    description: Any = _UNSET,
    labels: Any = _UNSET,
    due_at: Any = _UNSET,
    occurred_at: Optional[Union[str, date, datetime]] = None,
) -> Dict[str, Any]:
    """Update card metadata and append one ``updated`` event if it changed."""

    project = canonical_project_path(project_path)
    when = _normalize_instant(occurred_at)
    with conn:
        before = _task_to_dict(_require_task_row(conn, project, task_id))
        replacements: Dict[str, Any] = {}
        if title is not _UNSET:
            clean_title = str(title or "").strip()
            if not clean_title:
                raise ValueError("title is required")
            replacements["title"] = clean_title
        if description is not _UNSET:
            replacements["description"] = "" if description is None else str(description)
        if labels is not _UNSET:
            replacements["labels"] = _normalize_labels(labels)
        if due_at is not _UNSET:
            replacements["due_at"] = _normalize_due_at(due_at)

        changes: Dict[str, Dict[str, Any]] = {}
        for field, value in replacements.items():
            if before[field] != value:
                changes[field] = {"before": before[field], "after": value}
        if not changes:
            return before

        assignments: List[str] = []
        values: List[Any] = []
        for field in ("title", "description", "labels", "due_at"):
            if field not in changes:
                continue
            assignments.append("%s=?" % field)
            value = changes[field]["after"]
            if field == "labels":
                value = json.dumps(value, separators=(",", ":"))
            values.append(value)
        assignments.append("updated_at=?")
        values.append(when)
        values.extend((task_id, project))
        conn.execute(
            "UPDATE project_tasks SET %s WHERE id=? AND project_path=?"
            % ", ".join(assignments),
            values,
        )
        _append_event(
            conn,
            task_id=task_id,
            project_path=project,
            event_type="updated",
            occurred_at=when,
            from_lane=before["lane"],
            to_lane=before["lane"],
            payload={"changes": changes},
        )
    return get_task(conn, project, task_id)


def move_task(
    conn: sqlite3.Connection,
    project_path: Union[str, os.PathLike],
    task_id: str,
    lane: str,
    *,
    position: Optional[int] = None,
    occurred_at: Optional[Union[str, date, datetime]] = None,
) -> Dict[str, Any]:
    """Move or reorder an active card, keeping both lanes contiguous."""

    project = canonical_project_path(project_path)
    destination_lane = _validate_lane(lane)
    when = _normalize_instant(occurred_at)

    with conn:
        before = _task_to_dict(_require_task_row(conn, project, task_id))
        if before["archived"]:
            raise ValueError("archived tasks cannot be moved")
        source_lane = before["lane"]
        if source_lane == destination_lane and position is None:
            return before

        destination_ids = _lane_task_ids(
            conn, project, destination_lane, excluding=task_id
        )
        destination_position = _normalize_position(position, len(destination_ids))
        destination_ids.insert(destination_position, task_id)

        if (
            source_lane == destination_lane
            and before["position"] == destination_position
        ):
            return before

        # Temporarily take the card out of board ordering, compact its source,
        # then lay out the destination in one transaction.
        conn.execute(
            "UPDATE project_tasks SET position=-1 WHERE id=? AND project_path=?",
            (task_id, project),
        )
        if source_lane != destination_lane:
            source_ids = _lane_task_ids(
                conn, project, source_lane, excluding=task_id
            )
            _write_lane_positions(conn, project, source_lane, source_ids)
            conn.execute(
                "UPDATE project_tasks SET lane=? WHERE id=? AND project_path=?",
                (destination_lane, task_id, project),
            )
        _write_lane_positions(conn, project, destination_lane, destination_ids)
        conn.execute(
            "UPDATE project_tasks SET lane=?, position=?, updated_at=? "
            "WHERE id=? AND project_path=?",
            (destination_lane, destination_position, when, task_id, project),
        )
        _append_event(
            conn,
            task_id=task_id,
            project_path=project,
            event_type="moved",
            occurred_at=when,
            from_lane=source_lane,
            to_lane=destination_lane,
            payload={
                "before_position": before["position"],
                "after_position": destination_position,
            },
        )
    return get_task(conn, project, task_id)


def archive_task(
    conn: sqlite3.Connection,
    project_path: Union[str, os.PathLike],
    task_id: str,
    *,
    occurred_at: Optional[Union[str, date, datetime]] = None,
) -> Dict[str, Any]:
    """Soft-delete a card and retain its full immutable event history."""

    project = canonical_project_path(project_path)
    when = _normalize_instant(occurred_at)
    with conn:
        before = _task_to_dict(_require_task_row(conn, project, task_id))
        if before["archived"]:
            return before
        conn.execute(
            "UPDATE project_tasks "
            "SET position=-1, archived_at=?, updated_at=? "
            "WHERE id=? AND project_path=?",
            (when, when, task_id, project),
        )
        remaining = _lane_task_ids(
            conn, project, before["lane"], excluding=task_id
        )
        _write_lane_positions(conn, project, before["lane"], remaining)
        _append_event(
            conn,
            task_id=task_id,
            project_path=project,
            event_type="archived",
            occurred_at=when,
            from_lane=before["lane"],
            payload={"position": before["position"]},
        )
    return get_task(conn, project, task_id)


def delete_task(
    conn: sqlite3.Connection,
    project_path: Union[str, os.PathLike],
    task_id: str,
    *,
    occurred_at: Optional[Union[str, date, datetime]] = None,
) -> Dict[str, Any]:
    """Archive ``task_id``; task deletion is deliberately non-destructive."""

    return archive_task(
        conn, project_path, task_id, occurred_at=occurred_at
    )


def list_task_events(
    conn: sqlite3.Connection,
    project_path: Union[str, os.PathLike],
    *,
    task_id: Optional[str] = None,
    day: Optional[Union[str, date, datetime]] = None,
    limit: int = 500,
) -> List[Dict[str, Any]]:
    """Return a project's immutable task events in chronological order."""

    project = canonical_project_path(project_path)
    if isinstance(limit, bool) or not isinstance(limit, int) or limit <= 0:
        raise ValueError("limit must be a positive integer")
    clauses = ["project_path=?"]
    params: List[Any] = [project]
    if task_id is not None:
        clauses.append("task_id=?")
        params.append(task_id)
    if day is not None:
        clauses.append("substr(occurred_at,1,10)=?")
        params.append(_normalize_day(day))
    params.append(limit)
    sql = (
        "SELECT %s FROM project_task_events WHERE %s "
        "ORDER BY occurred_at ASC, id ASC LIMIT ?"
        % (", ".join(_EVENT_COLUMNS), " AND ".join(clauses))
    )
    return [_event_to_dict(row) for row in conn.execute(sql, params).fetchall()]

