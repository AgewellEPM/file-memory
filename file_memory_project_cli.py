#!/usr/bin/env python3
from __future__ import annotations

"""CLI edge for project history, recovery, boards, and Captain structure.

The implementation APIs deliberately live in separate modules so the native
LIST client and tests share the same safety boundaries.  This file only
normalizes argparse input and emits stable JSON payloads.
"""

import json
from argparse import Namespace
from pathlib import Path
from typing import Any

from file_memory_storage import ensure_db


def _print(payload: Any) -> None:
    print(json.dumps(payload, ensure_ascii=False, default=str))


def _required(args: Namespace, name: str) -> str:
    value = str(getattr(args, name, None) or "").strip()
    if not value:
        raise ValueError(f"--{name.replace('_', '-')} is required for {args.action}")
    return value


def cmd_projects(args: Namespace) -> None:
    from file_memory_projects import list_projects

    _print(list_projects(ensure_db(), day=args.date or None, limit=args.limit))


def cmd_project_history(args: Namespace) -> None:
    from file_memory_projects import project_history

    _print(project_history(
        ensure_db(), args.project, day=args.date or None, limit=args.limit,
    ))


def cmd_project_tree(args: Namespace) -> None:
    from file_memory_project_tree import captain_context, list_project_tree

    if args.captain:
        payload = captain_context(
            args.project, tree_limit=args.limit, status_limit=args.status_limit,
        )
    else:
        payload = list_project_tree(
            args.project, relative_path=args.relative or "", limit=args.limit,
        )
    _print(payload)


def cmd_tasks(args: Namespace) -> None:
    from file_memory_tasks import (
        LANES,
        archive_task,
        create_task,
        ensure_tasks_schema,
        list_task_events,
        list_tasks,
        move_task,
        update_task,
    )

    conn = ensure_db()
    ensure_tasks_schema(conn)
    project = args.project
    action = args.action
    if action == "list":
        tasks = list_tasks(
            conn, project, lane=args.lane or None,
            include_archived=args.include_archived, day=args.date or None,
        )
        _print({"project": str(Path(project).expanduser().resolve()),
                "date": args.date or None, "lanes": list(LANES), "tasks": tasks})
        return
    if action == "events":
        events = list_task_events(
            conn, project, task_id=args.task or None, day=args.date or None,
            limit=args.limit,
        )
        _print({"project": str(Path(project).expanduser().resolve()),
                "date": args.date or None, "events": events})
        return
    if action == "create":
        task = create_task(
            conn, project, _required(args, "title"),
            description=args.description or "", lane=args.lane or "backlog",
            position=args.position,
            labels=[item.strip() for item in (args.labels or "").split(",") if item.strip()],
            due_at=args.due or None,
        )
    elif action == "move":
        task = move_task(
            conn, project, _required(args, "task"),
            _required(args, "lane"), position=args.position,
        )
    elif action == "update":
        task_id = _required(args, "task")
        updates: dict[str, Any] = {}
        if args.title is not None:
            updates["title"] = args.title
        if args.description is not None:
            updates["description"] = args.description
        if args.labels is not None:
            updates["labels"] = [
                item.strip() for item in args.labels.split(",") if item.strip()
            ]
        if args.due is not None:
            updates["due_at"] = args.due or None
        if not updates:
            raise ValueError("update requires --title, --description, --labels, or --due")
        task = update_task(conn, project, task_id, **updates)
    elif action == "archive":
        task = archive_task(conn, project, _required(args, "task"))
    else:
        raise ValueError(f"Unknown task action: {action}")
    _print({"ok": True, "task": task})


def _checkpoint_payload(row: dict) -> dict:
    payload = dict(row)
    payload.setdefault("id", payload.get("checkpoint_id"))
    payload.setdefault("created_at", payload.get("completed_at"))
    return payload


def cmd_recovery(args: Namespace) -> None:
    from file_memory_recovery import (
        checkpoint_files,
        checkpoint_project,
        diff_checkpoints,
        list_checkpoints,
        list_projects,
        materialize_checkpoint,
        register_project,
        verify_checkpoint,
    )

    action = args.action
    if action in {"automatic", "install", "uninstall", "status"}:
        from file_memory_recovery_service import (
            install_service,
            run_automatic_checkpoints,
            service_status,
            uninstall_service,
        )
        if action == "automatic":
            _print(run_automatic_checkpoints(
                ensure_db(), supervisor=args.supervisor,
            ))
        elif action == "install":
            _print(install_service(interval=args.interval, base_dir=args.base_dir))
        elif action == "uninstall":
            _print(uninstall_service())
        else:
            _print(service_status())
        return

    conn = ensure_db()
    if action == "projects":
        _print({"projects": list_projects(conn)})
        return
    if action == "register":
        _print({"ok": True, "project": register_project(
            conn, _required(args, "project"),
        )})
        return
    if action == "list":
        rows = list_checkpoints(
            conn, args.project or None, limit=args.limit,
        )
        _print({"project": args.project or None,
                "checkpoints": [_checkpoint_payload(row) for row in rows]})
        return
    if action == "create":
        row = checkpoint_project(
            conn, _required(args, "project"), reason=args.reason or "manual",
        )
        _print({"ok": True, "checkpoint": _checkpoint_payload(row)})
        return

    checkpoint_id = _required(args, "checkpoint")
    if action == "files":
        _print({"checkpoint": checkpoint_id,
                "files": checkpoint_files(conn, checkpoint_id)})
    elif action == "diff":
        _print(diff_checkpoints(
            conn, checkpoint_id, against_checkpoint_id=args.against or None,
            include_patch=not args.no_patch,
        ))
    elif action == "verify":
        _print(verify_checkpoint(conn, checkpoint_id))
    elif action == "materialize":
        _print(materialize_checkpoint(
            conn, checkpoint_id, _required(args, "destination"),
        ))
    else:
        raise ValueError(f"Unknown recovery action: {action}")


__all__ = [
    "cmd_project_history",
    "cmd_project_tree",
    "cmd_projects",
    "cmd_recovery",
    "cmd_tasks",
]
