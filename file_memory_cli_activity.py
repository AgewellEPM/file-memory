#!/usr/bin/env python3
"""CLI handlers for the activity collector + day rollups: activity, days, info.

Leaf module: imports only from library modules, never from
``file_memory_cli``.
"""

from __future__ import annotations

import argparse

from file_memory_activity import (
    activity_status,
    command_event,
    ingest_spool,
    install_bundled_collector,
    install_shell_integration,
    prune_activity,
    record_session_boundary,
    save_activity_settings,
    uninstall_bundled_collector,
    uninstall_shell_integration,
)
from file_memory_config import FILE_MEMORY_VERSION, _resolve_base_dir
from file_memory_storage import ensure_db


def cmd_activity(args: argparse.Namespace) -> None:
    """Manage the evidence collector, privacy policy, and shell bridge."""
    import json as _json

    conn = ensure_db()
    action = args.action
    if action == "status":
        payload = activity_status(conn)
        if args.json:
            print(_json.dumps(payload, ensure_ascii=False, default=str))
        else:
            today = payload["today"]
            print(f"Collector: {today['collector_status']} — {today['collector_message']}")
            print(f"Engaged: {today['engaged_seconds']}s · Session: {today['session_seconds']}s · "
                  f"Coverage: {today['coverage_percent']}% · Unknown: {today['unknown_seconds']}s")
            print(f"Tracking since: {today['tracking_since'] or 'not observed'}")
        return
    if action in {"pause", "resume"}:
        settings = save_activity_settings({"paused": action == "pause"})
        print("Tracking paused." if settings["paused"] else "Tracking resumed.")
        return
    if action in {"session-start", "session-end"}:
        record_session_boundary(
            conn, "start" if action == "session-start" else "end", at=args.at
        )
        print("Work session boundary recorded.")
        return
    if action == "settings":
        updates = {}
        for arg_name, key in (
            ("privacy_mode", "privacy_mode"),
            ("command_capture", "command_capture"),
            ("conversation_capture", "conversation_capture"),
            ("screen_capture", "screen_capture"),
        ):
            value = getattr(args, arg_name, None)
            if value:
                updates[key] = value
        if args.retention_days is not None:
            updates["retention_days"] = args.retention_days
        payload = save_activity_settings(updates) if updates else activity_status(conn)["settings"]
        print(_json.dumps(payload, ensure_ascii=False, indent=2))
        return
    if action == "ingest":
        print(_json.dumps(ingest_spool(conn), ensure_ascii=False))
        return
    if action == "terminal-scan":
        from file_memory_terminal import scan_recent

        report = scan_recent(conn, days=args.days or 1, summarize=not args.no_summarize)
        print(_json.dumps(report, ensure_ascii=False))
        return
    if action == "terminal-install":
        from file_memory_terminal import install_terminal_scan_agent

        path = install_terminal_scan_agent()
        print(f"Terminal-scan scheduled (hourly, local-only): {path}")
        return
    if action == "terminal-uninstall":
        from file_memory_terminal import uninstall_terminal_scan_agent

        removed = uninstall_terminal_scan_agent()
        print("Terminal-scan schedule removed." if removed
              else "Terminal-scan schedule was not installed.")
        return
    if action == "prune":
        print(f"Pruned {prune_activity(conn, retention_days=args.retention_days)} activity events.")
        return
    if action == "install-shell":
        print(f"Shell activity integration installed: {install_shell_integration()}")
        print("Open a new terminal tab to activate it.")
        return
    if action == "install":
        print(f"Native collector installed: {install_bundled_collector()}")
        return
    if action == "uninstall":
        print("Native collector removed." if uninstall_bundled_collector()
              else "Native collector was not installed.")
        return
    if action == "uninstall-shell":
        removed = uninstall_shell_integration()
        print("Shell activity integration removed." if removed else "Shell integration was not installed.")
        return
    if action in {"command-start", "command-end"}:
        command_event(
            conn, "command_start" if action == "command-start" else "command_end",
            command_id=args.id, cwd=args.cwd, command=args.command_text or "",
            exit_status=args.status, pid=args.pid, tty=args.tty or "",
        )
        return
    raise ValueError(f"Unknown activity action: {action}")


def cmd_days(args: argparse.Namespace) -> None:
    """Per-day evidence counts for the shared calendar + day-card list."""
    import json as _json
    from datetime import date as _date, timedelta as _td

    conn = ensure_db()
    # The native collector writes an append-only spool. Calendar refresh is a
    # user-visible synchronization boundary, so ingest it before computing
    # badges instead of waiting for a separate status/day-summary command.
    ingest_spool(conn)
    rows = conn.execute(
        """
        SELECT date(saved_at) AS day, COUNT(DISTINCT file_path) AS count
        FROM entries
        WHERE saved_at >= date('now', '-60 days')
        GROUP BY date(saved_at)
        """
    ).fetchall()
    counts = {r["day"]: int(r["count"] or 0) for r in rows if r["day"]}

    def table_exists(name: str) -> bool:
        return conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
        ).fetchone() is not None

    def add_counts(query: str) -> None:
        for row in conn.execute(query).fetchall():
            if row["day"]:
                counts[row["day"]] = counts.get(row["day"], 0) + int(row["count"] or 0)

    if table_exists("activity_events"):
        add_counts(
            """
            SELECT substr(occurred_at,1,10) AS day,
                   COUNT(DISTINCT CASE
                       WHEN event_type = 'file_changed'
                           THEN 'project-files:' || COALESCE(
                               NULLIF(project_path,''), NULLIF(source,''),
                               NULLIF(app,''), 'unscoped'
                           )
                       WHEN doc_path IS NOT NULL AND doc_path != ''
                           THEN 'file:' || doc_path
                       WHEN project_path IS NOT NULL AND project_path != ''
                           THEN 'project:' || project_path
                       WHEN event_type LIKE 'vm_%'
                           THEN 'vm:' || COALESCE(NULLIF(window_title,''), payload, event_uuid)
                       ELSE event_type || ':' || COALESCE(NULLIF(app,''), source)
                   END) AS count
            FROM activity_events
            WHERE occurred_at IS NOT NULL AND occurred_at != ''
              AND event_type IN ('file_changed','command_start','command_end',
                                 'screen_capture','vm_opened','vm_viewed',
                                 'vm_controlled','vm_stopped')
            GROUP BY substr(occurred_at,1,10)
            """
        )
    if table_exists("notes"):
        add_counts(
            """
            SELECT day, COUNT(*) AS count FROM (
                SELECT id, substr(created_at,1,10) AS day FROM notes
                UNION
                SELECT id, substr(updated_at,1,10) AS day FROM notes
            ) WHERE day IS NOT NULL AND day != '' GROUP BY day
            """
        )
    if table_exists("ai_edits"):
        add_counts(
            """
            SELECT substr(occurred_at,1,10) AS day,
                   COUNT(DISTINCT COALESCE(
                       NULLIF(project,''), NULLIF(project_name,''), file_path
                   )) AS count
            FROM ai_edits
            WHERE occurred_at IS NOT NULL AND occurred_at != ''
            GROUP BY substr(occurred_at,1,10)
            """
        )
    if table_exists("recovery_checkpoints"):
        add_counts(
            """
            SELECT substr(completed_at,1,10) AS day,
                   COUNT(DISTINCT project_id) AS count
            FROM recovery_checkpoints GROUP BY substr(completed_at,1,10)
            """
        )
    if table_exists("project_task_events"):
        add_counts(
            """
            SELECT substr(occurred_at,1,10) AS day,
                   COUNT(DISTINCT task_id) AS count
            FROM project_task_events GROUP BY substr(occurred_at,1,10)
            """
        )
    journal_dir = _resolve_base_dir() / "journal"
    have_journal = set()
    if journal_dir.is_dir():
        have_journal = {p.stem for p in journal_dir.glob("*.md")}
    conversation_dir = _resolve_base_dir() / "conversations"
    have_conversation = set()
    if conversation_dir.is_dir():
        have_conversation = {p.stem for p in conversation_dir.glob("*.md")}

    today = _date.today()
    days = []
    for offset in range(0, 90):
        d = today - _td(days=offset)
        iso = d.isoformat()
        count = counts.get(iso, 0) + (1 if iso in have_conversation else 0)
        if count == 0 and iso not in have_journal and offset > 0:
            continue  # only surface days that actually have activity
        days.append({
            "date": iso,
            "weekday": d.strftime("%A"),
            "label": "Today" if offset == 0 else ("Yesterday" if offset == 1 else d.strftime("%A")),
            "pretty": d.strftime("%b %-d, %Y"),
            "count": count,
            "has_journal": iso in have_journal,
        })
    print(_json.dumps({"days": days, "today": today.isoformat()}, ensure_ascii=False))


def cmd_info(args: argparse.Namespace) -> None:
    import json as _json

    print(_json.dumps({
        "version": FILE_MEMORY_VERSION,
        "base_dir": str(_resolve_base_dir()),
    }))
