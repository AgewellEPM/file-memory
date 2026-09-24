#!/usr/bin/env python3
from __future__ import annotations

"""launchd supervision, heartbeat, and status for the local video processor.

Split from the former ``file_memory_video`` monolith without behavior change.
Installs / uninstalls the per-user LaunchAgent that runs ``videos run`` on an
interval against the external archive root, writes the redacted heartbeat the
native pane reads, and reports whether the processor is running under launchd,
inside List.app's timer, or not at all.
"""

import json
import os
import plistlib
import sqlite3
import subprocess
from pathlib import Path
from typing import Optional

from file_memory_config import _resolve_base_dir
from file_memory_video_redact import redact_secrets
from file_memory_video_schema import (
    ARCHIVE_ENV,
    DEFAULT_VISION_MODEL,
    PROJECT_DIR,
    PYTHON_BIN,
    SERVICE_LABEL,
    VISION_MODEL_ENV,
    ensure_video_schema,
)
from file_memory_video_sidecars import _atomic_write


def _domain() -> str:
    return f"gui/{os.getuid()}"


def _list_app_pid() -> Optional[int]:
    try:
        result = subprocess.run(
            ["pgrep", "-f", "/List.app/Contents/MacOS/List"],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            text=True, timeout=5, check=False,
        )
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return None
    pids = [int(value) for value in result.stdout.split() if value.isdigit()]
    return pids[0] if result.returncode == 0 and pids else None


def _plist_path() -> Path:
    return Path.home() / "Library" / "LaunchAgents" / f"{SERVICE_LABEL}.plist"


def _heartbeat_path() -> Path:
    return _resolve_base_dir() / "video-processor-status.json"


def _write_heartbeat(payload: dict) -> None:
    _atomic_write(
        _heartbeat_path(),
        json.dumps(redact_secrets(payload), ensure_ascii=False, indent=2, sort_keys=True) + "\n",
    )


def _launchctl(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["launchctl", *args], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, timeout=30, check=False,
    )


def _service_plist(root: Path, interval: int) -> dict:
    base = _resolve_base_dir()
    logs = base / "logs"
    return {
        "Label": SERVICE_LABEL,
        "ProgramArguments": [
            PYTHON_BIN, str(PROJECT_DIR / "file_memory.py"),
            "videos", "run", "--archive-root", str(root), "--limit", "1",
            "--supervisor", "launch_agent", "--json",
        ],
        "RunAtLoad": True,
        "StartInterval": max(60, int(interval)),
        "ProcessType": "Background",
        "LowPriorityIO": True,
        "EnvironmentVariables": {
            "FILE_MEMORY_BASE_DIR": str(base),
            ARCHIVE_ENV: str(root),
            VISION_MODEL_ENV: os.environ.get(VISION_MODEL_ENV, DEFAULT_VISION_MODEL),
            "PYTHONUNBUFFERED": "1",
        },
        "StandardOutPath": str(logs / "video-archive.out.log"),
        "StandardErrorPath": str(logs / "video-archive.err.log"),
    }


def install_service(root: Path, interval: int = 60) -> dict:
    if not root.is_dir():
        raise FileNotFoundError(f"External TinkyStream archive is unavailable: {root}")
    base = _resolve_base_dir()
    (base / "logs").mkdir(parents=True, exist_ok=True, mode=0o700)
    path = _plist_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "wb") as handle:
        plistlib.dump(_service_plist(root, interval), handle)
    try:
        path.chmod(0o600)
    except OSError:
        pass
    _launchctl("bootout", f"{_domain()}/{SERVICE_LABEL}")
    result = _launchctl("bootstrap", _domain(), str(path))
    if result.returncode != 0:
        raise ValueError(f"launchctl bootstrap failed: {result.stdout.strip()}")
    return {
        "ok": True, "installed": True, "loaded": True,
        "label": SERVICE_LABEL, "plist": str(path), "archive_root": str(root),
        "interval": max(60, int(interval)),
    }


def uninstall_service() -> dict:
    result = _launchctl("bootout", f"{_domain()}/{SERVICE_LABEL}")
    path = _plist_path()
    if path.exists():
        path.unlink()
    return {"ok": result.returncode in {0, 3}, "installed": False, "loaded": False}


def service_status(conn: sqlite3.Connection, root: Path) -> dict:
    ensure_video_schema(conn)
    counts = {
        str(row["status"]): int(row["count"])
        for row in conn.execute(
            "SELECT status, COUNT(*) AS count FROM video_archives GROUP BY status"
        ).fetchall()
    }
    launch = _launchctl("print", f"{_domain()}/{SERVICE_LABEL}")
    heartbeat = {}
    if _heartbeat_path().is_file():
        try:
            heartbeat = json.loads(_heartbeat_path().read_text(encoding="utf-8"))
        except (OSError, ValueError):
            heartbeat = {}
    app_pid = _list_app_pid()
    mode = str(heartbeat.get("supervisor") or "")
    running_in_app = bool(app_pid and mode == "app_timer")
    return {
        "ok": root.is_dir(),
        "archive_root": str(root),
        "archive_available": root.is_dir(),
        "external_drive": str(root).startswith("/Volumes/"),
        "installed": _plist_path().is_file(),
        "loaded": launch.returncode == 0,
        "state": "running_in_app" if running_in_app else (
            "running_launch_agent" if launch.returncode == 0 else "not_running"
        ),
        "mode": "app_timer" if running_in_app else (
            "launch_agent" if launch.returncode == 0 else None
        ),
        "pid": app_pid if running_in_app else None,
        "service_label": SERVICE_LABEL,
        "counts": counts,
        "total": sum(counts.values()),
        "heartbeat": heartbeat,
    }
