#!/usr/bin/env python3
from __future__ import annotations

"""Read recorded Git anchors without discovering or spawning repositories."""

import json
from datetime import date, datetime, timedelta
from pathlib import Path


def recorded_git_activity(conn, day: date) -> list:
    lower = datetime.combine(day, datetime.min.time())
    upper = lower + timedelta(days=1)
    rows = conn.execute(
        """SELECT project_path, occurred_at, payload FROM activity_events
           WHERE source='list-reconstruction' AND app='Git'
             AND occurred_at >= ? AND occurred_at < ?
             AND datetime(occurred_at) >= datetime(?)
             AND datetime(occurred_at) < datetime(?)
           ORDER BY occurred_at, id""",
        ((lower - timedelta(days=1)).date().isoformat(),
         (upper + timedelta(days=1)).date().isoformat(),
         lower.isoformat(), upper.isoformat()),
    ).fetchall()
    projects = {}
    seen = set()
    for row in rows:
        try:
            payload = json.loads(row["payload"] or "{}")
        except (TypeError, ValueError):
            continue
        if not isinstance(payload, dict):
            continue
        repo = row["project_path"] or ""
        commit = payload.get("commit")
        if not repo or not commit or (repo, commit) in seen:
            continue
        seen.add((repo, commit))
        project = projects.setdefault(repo, {
            "repo": repo, "name": Path(repo).name, "commits": [],
            "created": 0, "modified": 0, "deleted": 0, "files": [],
        })
        project["commits"].append({
            "hash": commit, "time": str(row["occurred_at"] or "")[11:16],
            "subject": str(payload.get("subject") or "Recorded Git commit"),
        })
    return list(projects.values())
