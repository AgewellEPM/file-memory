#!/usr/bin/env python3
from __future__ import annotations

"""Daily journal: what your computer saw today, written into the graph.

`journal` synthesizes the day's captured entries into a markdown journal in
<base_dir>/journal/, optionally narrated by the local model, then remembers
the journal itself and links every one of the day's entries to it
(evidence_for) — so the graph accumulates days, not just files, and ask/chat
can recall "what was I doing" at the day level.
"""

import argparse
import plistlib
import subprocess
import sys
from collections import defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Optional

from file_memory_config import _resolve_base_dir, parse_datetime
from file_memory_providers import chat_complete

JOURNAL_AGENT_LABEL = "com.filememory.journal"


def _journal_dir() -> Path:
    return _resolve_base_dir() / "journal"


def journal_path_for(day: date) -> Path:
    return _journal_dir() / f"{day.isoformat()}.md"


def collect_day_entries(conn, day: date) -> list:
    start = datetime.combine(day, datetime.min.time())
    end = start + timedelta(days=1)
    return conn.execute(
        """
        SELECT id, file_path, summary, why, linked_to, origin, importance, tags, saved_at
        FROM entries
        WHERE datetime(saved_at) >= datetime(?) AND datetime(saved_at) < datetime(?)
        ORDER BY datetime(saved_at) ASC
        """,
        (start.isoformat(), end.isoformat()),
    ).fetchall()


def _group_label(row) -> str:
    linked = (row["linked_to"] or "").strip()
    if linked:
        return linked
    tags = (row["tags"] or "").split(",")
    return tags[0].strip() if tags and tags[0].strip() else "misc"


def _narrative(day: date, rows: list) -> Optional[str]:
    lines = [
        f"- {Path(r['file_path']).name}: {r['summary'] or ''}"
        + (f" (why: {r['why']})" if r["why"] else "")
        for r in rows[:60]
    ]
    prompt = (
        "You are writing the user's private daily journal from their computer "
        f"activity on {day.isoformat()}. Below are the files captured today with "
        "what they are and why they mattered. Write 2 short first-person "
        "paragraphs: what I worked on and looked into today, and the themes "
        "connecting it. Plain, warm, specific. No headings, no bullet lists.\n\n"
        + "\n".join(lines)
    )
    reply, _used = chat_complete([{"role": "user", "content": prompt}])
    return reply


def compose_markdown(day: date, rows: list, narrative: Optional[str]) -> str:
    parts = [f"# Journal — {day.isoformat()}", ""]
    if narrative:
        parts += [narrative, ""]
    parts.append(f"**Captured:** {len(rows)} item(s)")
    important = [r for r in rows if (r["importance"] or 0) >= 4]
    if important:
        parts.append(f"**High importance:** {len(important)}")
    parts.append("")

    groups: dict = defaultdict(list)
    for row in rows:
        groups[_group_label(row)].append(row)
    for label in sorted(groups, key=lambda k: -len(groups[k])):
        parts.append(f"## {label}")
        for row in groups[label]:
            time_part = (row["saved_at"] or "")[11:16]
            line = f"- {time_part} — **{Path(row['file_path']).name}**: {row['summary'] or ''}"
            if row["why"]:
                line += f"\n  - why: {row['why']}"
            parts.append(line)
        parts.append("")
    return "\n".join(parts)


def write_journal(conn, day: date, *, use_ai: bool = True) -> tuple[Path, Optional[int]]:
    """Generate + store the journal; returns (path, entry_id or None)."""
    from file_memory_storage import add_entry_relation, remember_file

    rows = collect_day_entries(conn, day)
    narrative = _narrative(day, rows) if (use_ai and rows) else None

    path = journal_path_for(day)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(compose_markdown(day, rows, narrative), encoding="utf-8")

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


def cmd_journal(args: argparse.Namespace) -> None:
    import os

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
    path, entry_id = write_journal(conn, day, use_ai=not getattr(args, "no_ai", False))
    if entry_id is None:
        print(f"No captures on {day.isoformat()} — wrote empty journal {path}")
    else:
        print(f"Journal written and remembered (entry {entry_id}): {path}")
        print(path.read_text()[:600])
