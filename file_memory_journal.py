#!/usr/bin/env python3
from __future__ import annotations

"""Daily journal: what your computer saw today, written into the graph.

`journal` synthesizes the day's captured entries into a markdown journal in
<base_dir>/journal/, optionally narrated by the local model, then remembers
the journal itself and links every one of the day's entries to it
(evidence_for) — so the graph accumulates days, not just files, and ask/chat
can recall "what was I doing" at the day level.

This file is the compatibility facade over the split modules:

- ``file_memory_journal_compose``  paths, day collectors, markdown / narrative
- ``file_memory_journal_summary``  build_day_summary + the AI narrative cache

Importers keep using ``file_memory_journal`` unchanged: every leaf name is
re-exported below.  Only the journal writers and the CLI edge live here.
"""


import argparse
import json
import os
import plistlib
import subprocess
import sys
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Optional

from file_memory_config import _resolve_base_dir, parse_datetime

# Deliberate re-exports (the facade contract); several are unused by this file.
from file_memory_journal_compose import (
    IMAGE_EXTS,
    _bar,
    _capsule_ai,
    _clean_fragment,
    _collect_learned,
    _group_label,
    _human_join,
    _journal_dir,
    collect_day_entries,
    collect_terminal_sessions,
    compose_live_narrative,
    compose_markdown,
    journal_path_for,
)
from file_memory_journal_summary import (
    _ai_narrative_prompt,
    _clean_ai_narrative,
    _day_fingerprint,
    ai_narrative_path,
    build_day_summary,
    load_ai_narrative,
    write_ai_narrative,
)

JOURNAL_AGENT_LABEL = "com.filememory.journal"
SCRIBE_AGENT_LABEL = "com.filememory.scribe"


def live_summary_path(day: date) -> Path:
    return _resolve_base_dir() / "live" / f"{day.isoformat()}.json"


def write_live_summary(conn, day: date) -> tuple[Path, dict]:
    payload = build_day_summary(conn, day)
    path = live_summary_path(day)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(path)
    return path, payload


def write_journal(conn, day: date, *, use_ai: bool = True) -> tuple[Path, Optional[int]]:
    """Generate + store the journal; returns (path, entry_id or None)."""
    from file_memory_storage import add_entry_relation, remember_file

    from file_memory_git import collect_git_activity

    rows = collect_day_entries(conn, day)
    learned = _collect_learned(conn, day)
    git_activity = collect_git_activity(day)
    from file_memory_tracker import collect_time

    time_rollup = collect_time(conn, day)
    conversations = conn.execute(
        """
        SELECT COUNT(DISTINCT file_path) AS c FROM entries
        WHERE date(saved_at)=? AND COALESCE(tags,'') LIKE '%conversation%'
        """,
        (day.isoformat(),),
    ).fetchone()["c"]
    # Terminal work must be recorded before we read it, and must feed both the
    # judgment and the written page — otherwise a day spent entirely in the
    # terminal reads as empty.
    try:
        from file_memory_terminal import record_terminal_markers

        record_terminal_markers(conn, day, summarize=False)
    except Exception:
        pass
    terminal_sessions = collect_terminal_sessions(conn, day)
    capsule = (_capsule_ai(day, rows, learned, git_activity, terminal_sessions)
               if (use_ai and (rows or git_activity or terminal_sessions)) else {})
    capsule["_time"] = time_rollup

    path = journal_path_for(day)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        compose_markdown(day, rows, capsule, learned, conversations, git_activity,
                         terminal_sessions),
        encoding="utf-8",
    )

    if not rows:
        return path, None

    # A re-run of the same day supersedes the earlier journal version in the
    # graph instead of accumulating siblings.
    previous = conn.execute(
        "SELECT id FROM entries WHERE file_path=? ORDER BY datetime(saved_at) DESC LIMIT 1",
        (str(path),),
    ).fetchone()

    entry_id = remember_file(
        conn,
        path,
        f"Daily journal {day.isoformat()}: {len(rows)} captures",
        "Auto-generated daily journal of computer activity",
        "journal",
        "file_memory",
        3,
        "journal,daily",
        "",
        supersedes=str(previous["id"]) if previous else None,
        finder_tags=False,
    )
    # Every capture of the day becomes graph evidence for the journal claim,
    # excluding the journal entry itself (it is saved today too).
    for row in rows[:60]:
        if int(row["id"]) == entry_id:
            continue
        try:
            add_entry_relation(
                conn, str(row["id"]), str(entry_id), "evidence_for",
                confidence=3.0, evidence="captured this day",
            )
        except ValueError:
            continue
    conn.commit()
    return path, entry_id


def _journal_plist(hour: int, minute: int) -> dict:
    project_dir = Path(__file__).resolve().parent
    log_dir = _resolve_base_dir() / "logs"
    return {
        "Label": JOURNAL_AGENT_LABEL,
        "ProgramArguments": [
            "/usr/bin/python3", str(project_dir / "file_memory.py"), "journal",
        ],
        "StartCalendarInterval": {"Hour": hour, "Minute": minute},
        "EnvironmentVariables": {"PYTHONUNBUFFERED": "1"},
        "StandardOutPath": str(log_dir / "journal.out.log"),
        "StandardErrorPath": str(log_dir / "journal.err.log"),
    }


def _scribe_plist(interval: int = 300) -> dict:
    project_dir = Path(__file__).resolve().parent
    log_dir = _resolve_base_dir() / "logs"
    return {
        "Label": SCRIBE_AGENT_LABEL,
        "ProgramArguments": [
            "/usr/bin/python3", str(project_dir / "file_memory.py"),
            "day-summary", "--write",
        ],
        "RunAtLoad": True,
        "StartInterval": max(60, int(interval)),
        "ProcessType": "Background",
        "LowPriorityIO": True,
        "EnvironmentVariables": {"PYTHONUNBUFFERED": "1"},
        "StandardOutPath": str(log_dir / "scribe.out.log"),
        "StandardErrorPath": str(log_dir / "scribe.err.log"),
    }


def cmd_day_summary(args: argparse.Namespace) -> None:
    from file_memory_storage import ensure_db, open_readonly_db

    target = date.today()
    if getattr(args, "date", None):
        parsed = parse_datetime(args.date)
        target = parsed.date() if parsed else target
    refresh = bool(getattr(args, "ai", False) or getattr(args, "write", False))
    conn = ensure_db() if refresh else open_readonly_db()
    ai_error = None
    if getattr(args, "ai", False):
        try:
            write_ai_narrative(conn, target)
        except ValueError as exc:
            # Emit the payload regardless — the UI must keep working — but
            # carry the failure honestly instead of pretending a refresh.
            ai_error = str(exc)
    if getattr(args, "write", False):
        path, payload = write_live_summary(conn, target)
    else:
        path = live_summary_path(target)
        payload = build_day_summary(conn, target, refresh_evidence=refresh)
    if ai_error:
        payload["narrative_ai_error"] = ai_error
    if getattr(args, "json", False):
        print(json.dumps(payload, ensure_ascii=False, default=str))
    else:
        print(f"Live day summary refreshed: {path}")
        print(payload["narrative"])


def cmd_scribe(args: argparse.Namespace) -> None:
    action = getattr(args, "action", "status")
    domain = f"gui/{os.getuid()}"
    plist_path = Path.home() / "Library" / "LaunchAgents" / f"{SCRIBE_AGENT_LABEL}.plist"
    if action == "install":
        (_resolve_base_dir() / "logs").mkdir(parents=True, exist_ok=True)
        plist_path.parent.mkdir(parents=True, exist_ok=True)
        with open(plist_path, "wb") as handle:
            plistlib.dump(_scribe_plist(getattr(args, "interval", 300)), handle)
        subprocess.run(
            ["launchctl", "bootout", f"{domain}/{SCRIBE_AGENT_LABEL}"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15,
        )
        result = subprocess.run(
            ["launchctl", "bootstrap", domain, str(plist_path)],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=15,
        )
        if result.returncode != 0:
            raise ValueError(f"launchctl bootstrap failed: {result.stdout.strip()}")
        print(f"Live scribe armed: refreshes every {max(60, int(args.interval))} seconds")
        print(f"Draft: {_resolve_base_dir() / 'live' / 'YYYY-MM-DD.json'}")
        return
    if action == "uninstall":
        subprocess.run(
            ["launchctl", "bootout", f"{domain}/{SCRIBE_AGENT_LABEL}"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15,
        )
        if plist_path.exists():
            plist_path.unlink()
        print("Live scribe disarmed.")
        return

    result = subprocess.run(
        ["launchctl", "print", f"{domain}/{SCRIBE_AGENT_LABEL}"],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=15,
    )
    if not plist_path.exists():
        print("Live scribe is not installed. Run: file_memory.py scribe install")
    elif result.returncode == 0:
        state = "running" if "state = running" in result.stdout else "waiting between refreshes"
        print(f"Live scribe installed: {state}")
        print(f"Plist: {plist_path}")
    else:
        print("Live scribe is installed but not loaded. Re-run: file_memory.py scribe install")


def cmd_journal(args: argparse.Namespace) -> None:
    import os

    from file_memory_git import add_repo, registered_repos, remove_repo

    if getattr(args, "add_repo", None):
        repo = add_repo(args.add_repo)
        print(f"Registered git repo for daily capsules: {repo}")
        return
    if getattr(args, "remove_repo", None):
        remove_repo(args.remove_repo)
        print("Removed.")
        return
    if getattr(args, "list_repos", False):
        repos = registered_repos()
        if not repos:
            print("No git repos registered. Add one: journal --add-repo <path>")
        for repo in repos:
            print(f"  {repo}")
        return

    if getattr(args, "install_daily", False):
        plist_path = Path.home() / "Library" / "LaunchAgents" / f"{JOURNAL_AGENT_LABEL}.plist"
        plist_path.parent.mkdir(parents=True, exist_ok=True)
        (_resolve_base_dir() / "logs").mkdir(parents=True, exist_ok=True)
        with open(plist_path, "wb") as handle:
            plistlib.dump(_journal_plist(args.at_hour, args.at_minute), handle)
        domain = f"gui/{os.getuid()}"
        subprocess.run(["launchctl", "bootout", f"{domain}/{JOURNAL_AGENT_LABEL}"],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15)
        result = subprocess.run(["launchctl", "bootstrap", domain, str(plist_path)],
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                text=True, timeout=15)
        if result.returncode != 0:
            raise ValueError(f"launchctl bootstrap failed: {result.stdout.strip()}")
        print(f"Daily journal armed: writes every day at "
              f"{args.at_hour:02d}:{args.at_minute:02d} ({plist_path})")
        return

    if getattr(args, "uninstall_daily", False):
        plist_path = Path.home() / "Library" / "LaunchAgents" / f"{JOURNAL_AGENT_LABEL}.plist"
        subprocess.run(["launchctl", "bootout", f"gui/{os.getuid()}/{JOURNAL_AGENT_LABEL}"],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15)
        if plist_path.exists():
            plist_path.unlink()
        print("Daily journal disarmed.")
        return

    from file_memory_storage import ensure_db

    day = date.today()
    if getattr(args, "date", None):
        parsed = parse_datetime(args.date)
        day = parsed.date() if parsed else day

    conn = ensure_db()
    use_ai = not getattr(args, "no_ai", False)
    path, entry_id = write_journal(conn, day, use_ai=use_ai)
    if entry_id is None:
        print(f"No captures on {day.isoformat()} — wrote empty journal {path}")
    else:
        print(f"Journal written and remembered (entry {entry_id}): {path}")
        print(path.read_text()[:600])
    if use_ai and entry_id is not None:
        # Close the day with its model-authored narrative so the Days UI
        # never shows the boilerplate template for a finished day.
        try:
            record = write_ai_narrative(conn, day)
            print(f"Day narrative written by {record['provider']}.")
        except ValueError as exc:
            print(f"Day narrative not refreshed: {exc}")
