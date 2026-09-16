#!/usr/bin/env python3
"""Read-only, calendar-day VM usage from signed Perslis session seals."""

from __future__ import annotations

import argparse
import json
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Any, Optional


def _instant(raw: Any, local_tz) -> Optional[datetime]:
    if not isinstance(raw, str) or not raw.strip():
        return None
    value = raw.strip()
    if value.endswith("Z"):
        value = value[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=local_tz)
    return parsed.astimezone(local_tz)


def load_vm_usage(day: str, *, root: Optional[Path] = None) -> dict:
    """Aggregate sealed Perslis sessions overlapping one local calendar day."""
    selected = date.fromisoformat(day)
    local_tz = datetime.now().astimezone().tzinfo
    lower = datetime.combine(selected, time.min).replace(tzinfo=local_tz)
    upper = lower + timedelta(days=1)
    seals = root or (Path.home() / ".perslis" / "session-seals")
    sessions = []
    if seals.is_dir():
        for manifest_path in sorted(seals.glob("*/manifest.json")):
            try:
                payload = json.loads(manifest_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            started = _instant(payload.get("started_at"), local_tz)
            ended = _instant(payload.get("ended_at"), local_tz)
            target = str(payload.get("target") or "").strip()
            if not started or not target:
                continue
            effective_end = ended or started
            if started >= upper or effective_end < lower:
                continue
            overlap_start = max(started, lower)
            overlap_end = min(max(effective_end, started), upper)
            seconds = max(0, int((overlap_end - overlap_start).total_seconds()))
            video = payload.get("video") if isinstance(payload.get("video"), dict) else {}
            frames = payload.get("frames") if isinstance(payload.get("frames"), list) else []
            sessions.append({
                "session_id": str(payload.get("session_id") or manifest_path.parent.name),
                "system_id": target,
                "started_at": started.isoformat(),
                "ended_at": ended.isoformat() if ended else None,
                "seconds": seconds,
                "terminal_state": str(payload.get("terminal_state") or "unknown"),
                "frames": len(frames),
                "video_path": str(manifest_path.parent / str(video.get("bundle_path")))
                    if video.get("bundle_path") else None,
                "manifest_path": str(manifest_path),
            })
    sessions.sort(key=lambda item: item["started_at"])

    machines: dict[str, dict] = {}
    for session in sessions:
        key = session["system_id"].lower()
        aggregate = machines.setdefault(key, {
            "system_id": session["system_id"],
            "sessions": 0,
            "seconds": 0,
            "first_seen": session["started_at"],
            "last_seen": session["ended_at"] or session["started_at"],
            "frames": 0,
        })
        aggregate["sessions"] += 1
        aggregate["seconds"] += session["seconds"]
        aggregate["frames"] += session["frames"]
        aggregate["first_seen"] = min(aggregate["first_seen"], session["started_at"])
        aggregate["last_seen"] = max(
            aggregate["last_seen"], session["ended_at"] or session["started_at"]
        )

    machine_rows = sorted(
        machines.values(), key=lambda item: (item["seconds"], item["last_seen"]),
        reverse=True,
    )
    return {
        "date": day,
        "total_sessions": len(sessions),
        "total_seconds": sum(item["seconds"] for item in sessions),
        "machines": machine_rows,
        "sessions": sessions,
    }


def cmd_vm_usage(args: argparse.Namespace) -> None:
    selected = args.date or date.today().isoformat()
    payload = load_vm_usage(selected)
    print(json.dumps(payload, ensure_ascii=False, default=str,
                     indent=None if getattr(args, "json", False) else 2))
