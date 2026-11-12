#!/usr/bin/env python3
from __future__ import annotations

"""Silent activity tracker: which app, which document, for how long.

Samples the frontmost app every 15s (permission-free via `lsappinfo`),
attempts the window title (needs the standard Accessibility grant — same
consent every time tracker asks for; degrades loudly to app-only without
it), detects idle via IOKit, coalesces samples into sessions, and links
sessions to remembered files by matching document names in titles.

The result: hours per project/case, per file, per app — the lawyer's
"map my entire case history with hours" — stored locally in
activity_sessions and surfaced through `hours`, the Day Capsule's TIME
section, and stats. Nothing ever leaves the machine.
"""

import argparse
import ctypes
import ctypes.util
import os
import plistlib
import re
import subprocess
import sys
import time
import uuid
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Optional

from file_memory_config import _resolve_base_dir, iso_now

TRACKER_AGENT_LABEL = "com.filememory.tracker"
SAMPLE_INTERVAL = 5.0
IDLE_LIMIT_SECONDS = 150.0
_warned_no_titles = False


# ---------------------------------------------------------------------------
# Sampling primitives (all permission-free except window titles)

def _run(cmd: list, timeout: float = 5.0) -> str:
    try:
        proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                              text=True, timeout=timeout)
    except (subprocess.TimeoutExpired, FileNotFoundError):
        return ""
    return proc.stdout if proc.returncode == 0 else ""


def frontmost_app() -> Optional[str]:
    asn = _run(["lsappinfo", "front"]).strip()
    if not asn:
        return None
    info = _run(["lsappinfo", "info", "-only", "name", asn])
    match = re.search(r'"LSDisplayName"\s*=\s*"([^"]+)"', info) or \
        re.search(r'"name"\s*=\s*"([^"]+)"', info)
    return match.group(1) if match else None


@dataclass
class FrontmostContext:
    app: Optional[str]
    title: Optional[str]
    bundle_id: Optional[str] = None
    process_id: Optional[int] = None
    doc_path: Optional[str] = None


def frontmost_context() -> FrontmostContext:
    """Capture app and window from one System Events transaction.

    A single request prevents the old race where the active application was
    sampled before a switch and its title after the switch.  When
    Accessibility is unavailable, fall back to app-only evidence.
    """
    global _warned_no_titles
    script = """
tell application "System Events"
    set p to first application process whose frontmost is true
    set appName to name of p
    set appPID to unix id of p
    set bundleID to ""
    set windowName to ""
    set documentPath to ""
    try
        set bundleID to bundle identifier of p
    end try
    try
        set w to front window of p
        set windowName to name of w
        try
            set documentPath to value of attribute "AXDocument" of w
        end try
    end try
    return appName & tab & appPID & tab & bundleID & tab & windowName & tab & documentPath
end tell
"""
    out = _run(["osascript", "-e", script], timeout=4.0).rstrip("\n")
    if out:
        parts = out.split("\t", 4)
        parts += [""] * (5 - len(parts))
        try:
            pid = int(parts[1])
        except (TypeError, ValueError):
            pid = None
        return FrontmostContext(
            app=parts[0] or None, process_id=pid, bundle_id=parts[2] or None,
            title=parts[3] or None, doc_path=parts[4] or None,
        )
    if not _warned_no_titles:
        _warned_no_titles = True
        print(
            "[file_memory] Accessibility unavailable; recording app-level "
            "evidence and marking document permission false.", file=sys.stderr,
        )
    return FrontmostContext(app=frontmost_app(), title=None)


def frontmost_window_title() -> Optional[str]:
    """Window title via System Events — requires Accessibility/Automation.
    Returns None (loudly, once) when the grant is missing."""
    global _warned_no_titles
    out = _run([
        "osascript", "-e",
        'tell application "System Events" to get name of front window of '
        '(first process whose frontmost is true)',
    ], timeout=4.0).strip()
    if out:
        return out
    if not _warned_no_titles:
        _warned_no_titles = True
        print(
            "[file_memory] window titles unavailable (Accessibility not granted "
            "to the tracker) — tracking app-level time only. Grant in System "
            "Settings > Privacy & Security > Accessibility for per-document hours.",
            file=sys.stderr,
        )
    return None


def idle_seconds() -> float:
    """Seconds since any session input using CoreGraphics' public API."""
    try:
        path = ctypes.util.find_library("CoreGraphics") or \
            "/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics"
        core_graphics = ctypes.CDLL(path)
        function = core_graphics.CGEventSourceSecondsSinceLastEventType
        function.argtypes = [ctypes.c_int32, ctypes.c_uint32]
        function.restype = ctypes.c_double
        # kCGEventSourceStateCombinedSessionState, kCGAnyInputEventType
        value = float(function(0, 0xFFFFFFFF))
        if value >= 0:
            return value
    except (AttributeError, OSError, TypeError, ValueError):
        pass
    return 0.0


# ---------------------------------------------------------------------------
# Session coalescing (pure logic, fully testable)

@dataclass
class Sample:
    at: datetime
    app: Optional[str]
    title: Optional[str]
    idle: float


class Coalescer:
    """Turns a sample stream into (app, title, started, ended, seconds)
    sessions. A session ends when focus changes or the user goes idle."""

    def __init__(self, interval: float = SAMPLE_INTERVAL,
                 idle_limit: float = IDLE_LIMIT_SECONDS):
        self.interval = interval
        self.idle_limit = idle_limit
        self.current: Optional[dict] = None
        self.closed: list = []

    def feed(self, sample: Sample) -> None:
        active = sample.app is not None and sample.idle < self.idle_limit
        same = (
            self.current is not None and active
            and self.current["app"] == sample.app
            and self.current["title"] == sample.title
        )
        if same:
            self.current["ended"] = sample.at
            self.current["seconds"] += self.interval
            return
        self.flush()
        if active:
            self.current = {
                "app": sample.app, "title": sample.title,
                "started": sample.at, "ended": sample.at,
                "seconds": self.interval,
            }

    def flush(self) -> None:
        if self.current is not None:
            self.closed.append(self.current)
            self.current = None

    def drain(self) -> list:
        done, self.closed = self.closed, []
        return done


def match_doc_path(conn, title: Optional[str]) -> Optional[str]:
    """Map a window title to a remembered/indexed file by basename."""
    if not title:
        return None
    candidates = []
    for part in re.split(r"\s+[—–-]\s+|\s+\|\s+", title):
        part = part.strip().lstrip("•").strip()
        if "." in part and 3 < len(part) < 120:
            candidates.append(part)
    for candidate in candidates:
        row = conn.execute(
            "SELECT file_path FROM entries WHERE file_path LIKE ? "
            "ORDER BY datetime(saved_at) DESC LIMIT 1",
            (f"%/{candidate}",),
        ).fetchone() or conn.execute(
            "SELECT file_path FROM files WHERE file_path LIKE ? LIMIT 1",
            (f"%/{candidate}",),
        ).fetchone()
        if row:
            return row["file_path"]
    return None


def store_sessions(conn, sessions: list) -> int:
    stored = 0
    for session in sessions:
        conn.execute(
            """
            INSERT INTO activity_sessions(app, window_title, doc_path,
                                          started_at, ended_at, seconds)
            VALUES(?, ?, ?, ?, ?, ?)
            """,
            (
                session["app"], session["title"],
                match_doc_path(conn, session["title"]),
                session["started"].isoformat(timespec="seconds"),
                session["ended"].isoformat(timespec="seconds"),
                int(session["seconds"]),
            ),
        )
        stored += 1
    if stored:
        conn.commit()
    return stored


# ---------------------------------------------------------------------------
# Rollups

def _fmt_hours(seconds: int) -> str:
    hours, remainder = divmod(int(seconds), 3600)
    minutes = remainder // 60
    return f"{hours}h {minutes:02d}m" if hours else f"{minutes}m"


def collect_time(conn, day: date, *, ingest: bool = True) -> dict:
    """Day rollup from immutable evidence, with legacy rows as fallback."""
    from file_memory_activity import activity_rollup

    return activity_rollup(conn, day, ingest=ingest)


def cmd_hours(args: argparse.Namespace) -> None:
    from file_memory_config import parse_datetime
    from file_memory_storage import ensure_db

    conn = ensure_db()
    day = date.today()
    if getattr(args, "date", None):
        parsed = parse_datetime(args.date)
        day = parsed.date() if parsed else day
    rollup = collect_time(conn, day)

    if getattr(args, "json", False):
        import json as _json

        print(_json.dumps({
            "date": day.isoformat(),
            "total_seconds": rollup["total_seconds"],
            "apps": [{"name": a, "seconds": s} for a, s in rollup["apps"]],
            "projects": [{"name": p, "seconds": s} for p, s in rollup["projects"]],
            "files": [{"path": f, "seconds": s} for f, s in rollup["files"]],
        }, ensure_ascii=False))
        return

    print(f"Tracked time — {day.isoformat()}: {_fmt_hours(rollup['total_seconds'])} active")
    if rollup["projects"]:
        print("\nBy project:")
        for project, secs in rollup["projects"][:10]:
            print(f"  {_fmt_hours(secs):>8}  {project}")
    if rollup["apps"]:
        print("\nBy app:")
        for app, secs in rollup["apps"][:10]:
            print(f"  {_fmt_hours(secs):>8}  {app}")
    if rollup["files"]:
        print("\nTop files:")
        for path, secs in rollup["files"][:10]:
            print(f"  {_fmt_hours(secs):>8}  {Path(path).name}")
    if not rollup["total_seconds"]:
        print("No sessions recorded. Arm the tracker: file_memory.py track --install")


# ---------------------------------------------------------------------------
# Daemon + launchd

def _tracker_plist() -> dict:
    project_dir = Path(__file__).resolve().parent
    log_dir = _resolve_base_dir() / "logs"
    return {
        "Label": TRACKER_AGENT_LABEL,
        "ProgramArguments": [
            "/usr/bin/python3", str(project_dir / "file_memory.py"), "track",
        ],
        "RunAtLoad": True,
        "KeepAlive": True,
        "ProcessType": "Background",
        "EnvironmentVariables": {"PYTHONUNBUFFERED": "1"},
        "StandardOutPath": str(log_dir / "tracker.out.log"),
        "StandardErrorPath": str(log_dir / "tracker.err.log"),
    }


def cmd_track(args: argparse.Namespace) -> None:
    domain = f"gui/{os.getuid()}"
    plist_path = Path.home() / "Library" / "LaunchAgents" / f"{TRACKER_AGENT_LABEL}.plist"

    if getattr(args, "install", False):
        (_resolve_base_dir() / "logs").mkdir(parents=True, exist_ok=True)
        plist_path.parent.mkdir(parents=True, exist_ok=True)
        with open(plist_path, "wb") as handle:
            plistlib.dump(_tracker_plist(), handle)
        subprocess.run(["launchctl", "bootout", f"{domain}/{TRACKER_AGENT_LABEL}"],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15)
        result = subprocess.run(["launchctl", "bootstrap", domain, str(plist_path)],
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                text=True, timeout=15)
        if result.returncode != 0:
            raise ValueError(f"launchctl bootstrap failed: {result.stdout.strip()}")
        print(f"Tracker armed (silent, local-only): {plist_path}")
        print("Per-document hours need Accessibility for python3 (System Settings).")
        return

    if getattr(args, "uninstall", False):
        subprocess.run(["launchctl", "bootout", f"{domain}/{TRACKER_AGENT_LABEL}"],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15)
        if plist_path.exists():
            plist_path.unlink()
        print("Tracker disarmed.")
        return

    # Foreground sampling loop (what launchd runs).
    from file_memory_storage import ensure_db

    conn = ensure_db()
    coalescer = Coalescer()
    from file_memory_activity import PYTHON_SOURCE, record_event, record_heartbeat

    instance_id = str(uuid.uuid4())
    started_at = datetime.now()
    samples_since_checkpoint = 0
    print(f"[file_memory] tracker sampling every {int(SAMPLE_INTERVAL)}s "
          f"(idle cutoff {int(IDLE_LIMIT_SECONDS)}s)")
    try:
        while True:
            sampled_at = datetime.now()
            context = frontmost_context()
            idle = idle_seconds()
            record_event(
                conn, "snapshot", source=PYTHON_SOURCE, instance_id=instance_id,
                occurred_at=sampled_at, monotonic_seconds=time.monotonic(),
                app=context.app, bundle_id=context.bundle_id,
                process_id=context.process_id, window_title=context.title,
                doc_path=context.doc_path, idle_seconds=idle,
                confidence=1.0 if context.title else 0.65,
                payload={"accessibility": bool(context.title)}, commit=False,
            )
            record_heartbeat(
                conn, source=PYTHON_SOURCE, instance_id=instance_id,
                started_at=started_at, observed_at=sampled_at,
                monotonic_seconds=time.monotonic(), status="running",
                permissions={"accessibility": bool(context.title),
                             "input": True, "screen_recording": False},
                details={"sample_interval": SAMPLE_INTERVAL}, commit=False,
            )
            conn.commit()
            coalescer.feed(Sample(at=sampled_at, app=context.app,
                                  title=context.title, idle=idle))
            samples_since_checkpoint += 1
            # Persist long uninterrupted sessions while they are still in
            # progress. Without this checkpoint, a user staying in one editor
            # for hours would appear as zero active time until focus changed.
            if samples_since_checkpoint >= 4:
                coalescer.flush()
                samples_since_checkpoint = 0
            done = coalescer.drain()
            if done:
                stored = store_sessions(conn, done)
                if stored:
                    print(f"[file_memory] {iso_now()} stored {stored} session(s)")
            time.sleep(SAMPLE_INTERVAL)
    except KeyboardInterrupt:
        coalescer.flush()
        store_sessions(conn, coalescer.drain())
        print("\n[file_memory] tracker stopped; open sessions flushed.")
