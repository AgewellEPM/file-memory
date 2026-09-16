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
    if action == "remote-receive":
        from file_memory_activity_remote import receive_from_stream

        receipt = receive_from_stream(
            args.machine_id, args.machine_name or args.machine_id, args.platform
        )
        print(_json.dumps(receipt, ensure_ascii=False, sort_keys=True))
        return
    if action == "windows-serve-install":
        from file_memory_activity_install import serve_windows_install

        payload = serve_windows_install(
            args.machine_id, args.machine_name or args.machine_id,
            port=args.install_port, timeout=args.timeout,
        )
        print(_json.dumps(payload, ensure_ascii=False, sort_keys=True))
        return
    if action.startswith("bridge-") or action == "windows-bundle":
        from file_memory_activity_bridge import (
            bridge_status, build_windows_bundle, install_bridge_agent,
            prepare_bridge_machine, start_bridge, stop_bridge, uninstall_bridge_agent,
        )

        keywords = {"port": args.port}
        if action == "bridge-status":
            payload = bridge_status(**keywords)
        elif action == "bridge-prepare":
            payload = prepare_bridge_machine(
                args.machine_id, args.machine_name or args.machine_id, **keywords
            )
        elif action == "bridge-start":
            payload = start_bridge(**keywords)
        elif action == "bridge-stop":
            payload = stop_bridge(**keywords)
        elif action == "bridge-install":
            payload = {"launch_agent": str(install_bridge_agent(**keywords))}
        elif action == "bridge-uninstall":
            payload = {"removed": uninstall_bridge_agent(**keywords)}
        else:
            payload = {"bundle": str(build_windows_bundle(
                args.machine_id, args.machine_name or args.machine_id, **keywords
            ))}
        print(_json.dumps(payload, ensure_ascii=False, sort_keys=True))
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
    """Per-day capture counts for the Logs calendar + day-card list."""
    import json as _json
    from datetime import date as _date, timedelta as _td

    conn = ensure_db()
    rows = conn.execute(
        """
        SELECT date(saved_at) AS day, COUNT(*) AS count
        FROM entries
        WHERE saved_at >= date('now', '-60 days')
        GROUP BY date(saved_at)
        """
    ).fetchall()
    counts = {r["day"]: r["count"] for r in rows}
    journal_dir = _resolve_base_dir() / "journal"
    have_journal = set()
    if journal_dir.is_dir():
        have_journal = {p.stem for p in journal_dir.glob("*.md")}

    today = _date.today()
    days = []
    for offset in range(0, 45):
        d = today - _td(days=offset)
        iso = d.isoformat()
        count = counts.get(iso, 0)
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
