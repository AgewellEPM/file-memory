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

JOURNAL_AGENT_LABEL = "com.filememory.journal"


def _journal_dir() -> Path:
    return _resolve_base_dir() / "journal"


def journal_path_for(day: date) -> Path:
    return _journal_dir() / f"{day.isoformat()}.md"


def collect_day_entries(conn, day: date) -> list:
    start = datetime.combine(day, datetime.min.time())
    end = start + timedelta(days=1)
    base = str(_resolve_base_dir())
    rows = conn.execute(
        """
        SELECT id, file_path, summary, why, linked_to, origin, importance, tags, saved_at
        FROM entries
        WHERE datetime(saved_at) >= datetime(?) AND datetime(saved_at) < datetime(?)
        ORDER BY datetime(saved_at) ASC
        """,
        (start.isoformat(), end.isoformat()),
    ).fetchall()
    # The capsule reports the user's files; the memory system's own
    # artifacts (previous journal versions, conversation logs) are meta.
    return [r for r in rows if not str(r["file_path"]).startswith(base)]


def _group_label(row) -> str:
    linked = (row["linked_to"] or "").strip()
    if linked:
        return linked
    tags = (row["tags"] or "").split(",")
    return tags[0].strip() if tags and tags[0].strip() else "misc"


IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".heic", ".webp", ".tiff", ".bmp"}


def _bar(share: float, width: int = 18) -> str:
    filled = max(1, round(share * width)) if share > 0 else 0
    return "\u2588" * filled + "\u2591" * (width - filled)


def _collect_learned(conn, day: date) -> list:
    rows = conn.execute(
        """
        SELECT label FROM memory_nodes
        WHERE node_type='context' AND status='active' AND date(created_at)=?
        ORDER BY datetime(created_at) ASC
        """,
        (day.isoformat(),),
    ).fetchall()
    return [r["label"] for r in rows]


def _capsule_ai(day: date, rows: list, learned: list, git_activity: list) -> dict:
    """One model call -> {theme, mission, status, decisions[], next[], lessons[]}.
    Sections are skipped honestly when no provider answers."""
    from file_memory_providers import complete_text
    from file_memory_ai import _extract_json

    lines = [
        f"- {(r['saved_at'] or '')[11:16]} {Path(r['file_path']).name} "
        f"[{_group_label(r)}]: {r['summary'] or ''}"
        + (f" (why: {r['why']})" if r["why"] else "")
        for r in rows[:60]
    ]
    prompt = (
        f"You are compiling the user's private DAY CAPSULE for {day.isoformat()}. "
        "Below: every file captured today (time, project, what, why) and facts "
        "learned from conversations. Return ONLY a JSON object with keys:\n"
        '  "theme": short punchy title for the day (max 6 words),\n'
        '  "mission": one sentence, what the day was driving at,\n'
        '  "status": one of "productive", "exploratory", "quiet", "grinding",\n'
        '  "decisions": array of short decision statements evident from the data (max 4, [] if none),\n'
        '  "next": array of up to 3 concrete next priorities implied by the data,\n'
        '  "lessons": array of up to 3 short lessons (may echo learned facts).\n'
        "Be direct and specific to the data. No markdown.\n\nCAPTURES:\n"
        + "\n".join(lines)
        + ("\n\nLEARNED:\n" + "\n".join(f"- {l}" for l in learned) if learned else "")
        + (
            "\n\nGIT COMMITS TODAY:\n" + "\n".join(
                f"- {c['time']} [{repo['name']}] {c['subject']}"
                for repo in git_activity for c in repo["commits"][:20]
            )
            if git_activity else ""
        )
    )
    text, _used = complete_text(prompt)
    data = _extract_json(text) if text else None
    return data if isinstance(data, dict) else {}


def compose_markdown(day: date, rows: list, capsule: dict, learned: list, conversations: int, git_activity: list) -> str:
    status_icon = {"productive": "\U0001F7E2", "exploratory": "\U0001F50E",
                   "quiet": "\U0001F319", "grinding": "\U0001F9F1"}
    parts = [
        f"# \U0001F4C5 DAY CAPSULE \u2014 {day.isoformat()} ({day.strftime('%A')})",
        "",
    ]
    if capsule.get("theme"):
        parts.append(f"**Theme:** {capsule['theme']}")
    if capsule.get("mission"):
        parts.append(f"**Mission:** {capsule['mission']}")
    if capsule.get("status"):
        icon = status_icon.get(str(capsule["status"]).lower(), "")
        parts.append(f"**Status:** {icon} {str(capsule['status']).title()}")
    parts.append("")

    groups: dict = defaultdict(list)
    for row in rows:
        groups[_group_label(row)].append(row)
    total = max(1, len(rows))

    if not rows and not git_activity:
        parts.append("No files were created or captured on this day, and no commits landed.")
        parts.append("")
        return "\n".join(parts)

    if rows:
        parts.append("## \U0001F4C2 PROJECTS")
        for label in sorted(groups, key=lambda k: -len(groups[k])):
            share = len(groups[label]) / total
            parts.append(f"### {label}  {_bar(share)}  {len(groups[label])} item(s)")
            for row in groups[label]:
                time_part = (row["saved_at"] or "")[11:16]
                parts.append(f"- {time_part} \u2014 **{Path(row['file_path']).name}**: {row['summary'] or ''}")
                if row["why"]:
                    parts.append(f"  - why: {row['why']}")
            parts.append("")

    captured = [r for r in rows if Path(r["file_path"]).suffix.lower() in IMAGE_EXTS]
    if captured:
        parts.append("## \U0001F4F8 CAPTURED")
        for row in captured:
            time_part = (row["saved_at"] or "")[11:16]
            parts.append(f"- {time_part} \u2014 **{Path(row['file_path']).name}**: {row['summary'] or ''}")
            if row["why"]:
                parts.append(f"  - why: {row['why']}")
            parts.append(f"![capture]({row['file_path']})")
        parts.append("")

    time_rollup = capsule.get("_time") or {}
    if time_rollup.get("total_seconds"):
        from file_memory_tracker import _fmt_hours

        parts.append("## \u23F1 TIME (tracked)")
        parts.append(f"Active: {_fmt_hours(time_rollup['total_seconds'])}")
        for project, secs in time_rollup.get("projects", [])[:6]:
            parts.append(f"- {_fmt_hours(secs)} \u2014 {project}")
        for file_path, secs in time_rollup.get("files", [])[:6]:
            parts.append(f"- {_fmt_hours(secs)} \u2014 {Path(file_path).name}")
        parts.append("")

    if git_activity:
        parts.append("## \U0001F528 BUILT (git)")
        for repo in git_activity:
            parts.append(
                f"### {repo['name']}  \u00b7  {len(repo['commits'])} commit(s)  \u00b7  "
                f"{repo['modified']} modified / {repo['created']} created / {repo['deleted']} deleted"
            )
            for commit in repo["commits"]:
                parts.append(f"- {commit['time']} \u2014 {commit['subject']}")
            parts.append("")

    if capsule.get("decisions"):
        parts.append("## \U0001F9E0 DECISIONS")
        for item in capsule["decisions"][:4]:
            parts.append(f"- \u2713 {item}")
        parts.append("")

    lessons = capsule.get("lessons") or []
    if learned or lessons:
        parts.append("## \U0001F9E0 LEARNED TODAY")
        for fact in learned:
            parts.append(f"- {fact}")
        for lesson in lessons[:3]:
            if lesson not in learned:
                parts.append(f"- {lesson}")
        parts.append("")

    parts.append("## \U0001F552 TIMELINE")
    events = [
        ((row["saved_at"] or "")[11:16], f"{Path(row['file_path']).name}  [{_group_label(row)}]")
        for row in rows
    ]
    for repo in git_activity:
        for commit in repo["commits"]:
            events.append((commit["time"], f"\u2325 commit: {commit['subject']}  [{repo['name']}]"))
    for time_part, label in sorted(events, key=lambda e: e[0]):
        parts.append(f"- {time_part}  {label}")
    parts.append("")

    parts.append("## \U0001F4CA OUTPUT")
    total_commits = sum(len(r["commits"]) for r in git_activity)
    total_modified = sum(r["modified"] for r in git_activity)
    total_created = sum(r["created"] for r in git_activity)
    total_deleted = sum(r["deleted"] for r in git_activity)
    parts.append(
        f"Captures: {len(rows)} \u00b7 Projects: {len(groups)} \u00b7 "
        f"Screenshots: {len(captured)} \u00b7 Conversations: {conversations} \u00b7 "
        f"Learned: {len(learned)}"
    )
    if total_commits:
        parts.append(
            f"Commits: {total_commits} \u00b7 Files modified: {total_modified} \u00b7 "
            f"Created: {total_created} \u00b7 Deleted: {total_deleted}"
        )
    parts.append("")

    if capsule.get("next"):
        parts.append("## \U0001F3AF NEXT")
        for idx, item in enumerate(capsule["next"][:3], 1):
            parts.append(f"{idx}. {item}")
        parts.append("")

    return "\n".join(parts)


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
    capsule = _capsule_ai(day, rows, learned, git_activity) if (use_ai and (rows or git_activity)) else {}
    capsule["_time"] = time_rollup

    path = journal_path_for(day)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        compose_markdown(day, rows, capsule, learned, conversations, git_activity),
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
    path, entry_id = write_journal(conn, day, use_ai=not getattr(args, "no_ai", False))
    if entry_id is None:
        print(f"No captures on {day.isoformat()} — wrote empty journal {path}")
    else:
        print(f"Journal written and remembered (entry {entry_id}): {path}")
        print(path.read_text()[:600])
