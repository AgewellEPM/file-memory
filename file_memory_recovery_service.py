#!/usr/bin/env python3
from __future__ import annotations

"""Automatic, source-safe recovery checkpoints for active dirty projects."""

import json
import os
import plistlib
import subprocess
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Iterable, Optional

from file_memory_config import _resolve_base_dir
from file_memory_git import (
    canonical_git_root,
    discover_active_projects,
    registered_repos,
)
from file_memory_recovery import checkpoint_project


SERVICE_LABEL = "com.list.memory.recovery"
PROJECT_DIR = Path(__file__).resolve().parent
PYTHON_BIN = "/usr/bin/python3"


def _domain() -> str:
    return f"gui/{os.getuid()}"


def _plist_path() -> Path:
    return Path.home() / "Library" / "LaunchAgents" / f"{SERVICE_LABEL}.plist"


def _heartbeat_path() -> Path:
    return _resolve_base_dir() / "recovery" / "service-status.json"


def _logs_dir() -> Path:
    return _resolve_base_dir() / "logs"


def _now(value: Optional[datetime] = None) -> str:
    return (value or datetime.now().astimezone()).isoformat(timespec="seconds")


def _heartbeat_is_recent(heartbeat: object, max_age_seconds: int = 900) -> bool:
    """Whether an automatic checkpoint pass finished recently enough to be live."""
    if not isinstance(heartbeat, dict):
        return False
    raw = heartbeat.get("completed_at")
    if not isinstance(raw, str) or not raw.strip():
        return False
    try:
        completed = datetime.fromisoformat(raw)
    except ValueError:
        return False
    now = datetime.now().astimezone()
    if completed.tzinfo is None:
        completed = completed.replace(tzinfo=now.tzinfo)
    age = (now - completed.astimezone()).total_seconds()
    return -60 <= age <= max(60, int(max_age_seconds))


def _list_app_pid() -> Optional[int]:
    """Return the native LIST app PID when its five-minute timer is supervising autosave."""
    try:
        result = subprocess.run(
            ["pgrep", "-f", "/List.app/Contents/MacOS/List"],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=5,
            check=False,
        )
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return None
    pids = [int(value) for value in result.stdout.split() if value.isdigit()]
    return pids[0] if result.returncode == 0 and pids else None


def _git_dirty(repo: Path) -> tuple[bool, int]:
    env = os.environ.copy()
    env.update({"GIT_OPTIONAL_LOCKS": "0", "LC_ALL": "C"})
    try:
        result = subprocess.run(
            [
                "git", "-c", "core.fsmonitor=false",
                "-c", "core.untrackedCache=false", "-C", str(repo),
                "status", "--porcelain=v1", "-z", "--untracked-files=all",
                "--ignore-submodules=none",
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env,
            timeout=30,
            check=False,
        )
    except (FileNotFoundError, subprocess.TimeoutExpired) as exc:
        raise RuntimeError(f"Could not inspect {repo}: {exc}") from exc
    if result.returncode != 0:
        detail = result.stderr.decode("utf-8", errors="replace").strip()
        raise RuntimeError(f"Could not inspect {repo}: {detail or 'git status failed'}")
    records = [item for item in result.stdout.split(b"\0") if item]
    return bool(records), len(records)


def _activity_repo_hint(raw: object) -> Optional[Path]:
    """Return a local path hint, never a semantic activity label.

    Older activity rows sometimes used ``project_path`` for inferred topics
    such as ``LinkedIn`` or ``Terminal session``. Recovery only operates on
    local Git worktrees, whose collector values are absolute paths. Filtering
    here keeps those labels out of candidate discovery altogether.
    """
    if not isinstance(raw, (str, os.PathLike)):
        return None
    value = os.fspath(raw).strip()
    if not value:
        return None
    try:
        candidate = Path(value).expanduser()
    except (OSError, RuntimeError, ValueError):
        return None
    return candidate if candidate.is_absolute() else None


def _write_heartbeat(payload: dict) -> None:
    path = _heartbeat_path()
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        path.parent.chmod(0o700)
    except OSError:
        pass
    descriptor, raw_temp = tempfile.mkstemp(
        prefix="service-status.", suffix=".tmp", dir=str(path.parent),
    )
    temp = Path(raw_temp)
    try:
        os.fchmod(descriptor, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, sort_keys=True)
            handle.write("\n")
        temp.replace(path)
        path.chmod(0o600)
    finally:
        try:
            temp.unlink()
        except FileNotFoundError:
            pass


def run_automatic_checkpoints(conn, repos: Optional[Iterable[Path | str]] = None,
                              now: Optional[datetime] = None,
                              supervisor: str = "manual") -> dict:
    """Checkpoint each dirty known worktree without touching its Git state."""
    started_at = _now(now)
    explicit_candidates = repos is not None
    if explicit_candidates:
        candidates = list(repos)
    else:
        # Autosave follows projects that are explicitly registered, recently
        # committed, or recently observed by LIST. It does not snapshot every
        # stale dirty repository anywhere under the home/external drives on
        # each five-minute tick.
        candidates = list(registered_repos())
        try:
            candidates.extend(
                row["path"] for row in discover_active_projects(limit=24)
                if row.get("path")
            )
        except Exception:
            pass
        try:
            has_activity = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='activity_events'"
            ).fetchone()
            if has_activity:
                activity_rows = conn.execute(
                    """
                    SELECT project_path, MAX(occurred_at) AS last_seen
                    FROM activity_events
                    WHERE project_path IS NOT NULL AND project_path != ''
                      AND occurred_at >= datetime('now','-14 days')
                    GROUP BY project_path ORDER BY last_seen DESC LIMIT 48
                    """
                ).fetchall()
                candidates.extend(
                    candidate for row in activity_rows
                    if (candidate := _activity_repo_hint(row["project_path"]))
                    is not None
                )
        except Exception:
            pass
    canonical: list[Path] = []
    seen: set[Path] = set()
    errors: list[dict] = []
    for raw in candidates:
        root = canonical_git_root(raw)
        if root is None:
            # Discovery inputs are hints and may be stale. They are skipped so
            # the heartbeat reflects failures of real worktrees, not harmless
            # history/config noise. Explicit caller inputs remain strict.
            if explicit_candidates:
                errors.append({"project": str(raw), "error": "not a safe Git worktree"})
            continue
        if root in seen:
            continue
        seen.add(root)
        canonical.append(root)

    results: list[dict] = []
    clean = 0
    for repo in canonical:
        try:
            dirty, changed_files = _git_dirty(repo)
            if not dirty:
                clean += 1
                continue
            row = checkpoint_project(
                conn, repo, reason="automatic autosave", occurred_at=started_at,
            )
            results.append({
                "project": str(repo),
                "checkpoint_id": row.get("checkpoint_id"),
                "created": bool(row.get("created")),
                "changed_files": changed_files,
                "tree_oid": row.get("tree_oid"),
                "file_count": row.get("file_count"),
            })
        except Exception as exc:
            errors.append({"project": str(repo), "error": str(exc)})

    payload = {
        "ok": not errors,
        "service": SERVICE_LABEL,
        "supervisor": supervisor,
        "started_at": started_at,
        "completed_at": _now(now),
        "repos_scanned": len(canonical),
        "clean_repos": clean,
        "dirty_repos": len(results),
        "checkpoints_created": sum(1 for row in results if row["created"]),
        "deduplicated": sum(1 for row in results if not row["created"]),
        "results": results,
        "errors": errors,
    }
    _write_heartbeat(payload)
    return payload


def _launchctl(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["launchctl", *args], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, timeout=20, check=False,
    )


def _plist(interval: int, base_dir: Path) -> dict:
    logs = base_dir / "logs"
    return {
        "Label": SERVICE_LABEL,
        "ProgramArguments": [
            PYTHON_BIN, str(PROJECT_DIR / "file_memory.py"),
            "recovery", "automatic", "--supervisor", "launch_agent", "--json",
        ],
        "RunAtLoad": True,
        "StartInterval": max(60, int(interval)),
        "ProcessType": "Background",
        "EnvironmentVariables": {
            "FILE_MEMORY_BASE_DIR": str(base_dir),
            "PYTHONUNBUFFERED": "1",
        },
        "StandardOutPath": str(logs / "recovery.out.log"),
        "StandardErrorPath": str(logs / "recovery.err.log"),
    }


def install_service(interval: int = 300, base_dir: Optional[str] = None) -> dict:
    base = Path(base_dir).expanduser().resolve() if base_dir else _resolve_base_dir()
    logs = base / "logs"
    logs.mkdir(parents=True, exist_ok=True, mode=0o700)
    path = _plist_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "wb") as handle:
        plistlib.dump(_plist(interval, base), handle)
    _launchctl("bootout", f"{_domain()}/{SERVICE_LABEL}")
    result = _launchctl("bootstrap", _domain(), str(path))
    if result.returncode != 0:
        raise ValueError(f"launchctl bootstrap failed: {result.stdout.strip()}")
    return {
        "ok": True, "installed": True, "loaded": True,
        "label": SERVICE_LABEL, "plist": str(path),
        "interval": max(60, int(interval)),
    }


def uninstall_service() -> dict:
    path = _plist_path()
    result = _launchctl("bootout", f"{_domain()}/{SERVICE_LABEL}")
    existed = path.exists()
    if existed:
        path.unlink()
    return {
        "ok": result.returncode in {0, 3}, "installed": False,
        "removed": existed, "label": SERVICE_LABEL,
    }


def service_status() -> dict:
    path = _plist_path()
    result = _launchctl("print", f"{_domain()}/{SERVICE_LABEL}")
    heartbeat = None
    heartbeat_path = _heartbeat_path()
    if heartbeat_path.is_file():
        try:
            heartbeat = json.loads(heartbeat_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            heartbeat = None
    state = "not_installed" if not path.exists() else "not_loaded"
    pid = None
    if result.returncode == 0:
        state = next(
            (line.split("=", 1)[1].strip() for line in result.stdout.splitlines()
             if line.strip().startswith("state =")),
            "loaded",
        )
        raw_pid = next(
            (line.split("=", 1)[1].strip() for line in result.stdout.splitlines()
             if line.strip().startswith("pid =")),
            None,
        )
        pid = int(raw_pid) if raw_pid and raw_pid.isdigit() else None
    launchd_loaded = result.returncode == 0
    mode = "launch_agent" if launchd_loaded else "inactive"
    if (not launchd_loaded and _heartbeat_is_recent(heartbeat)
            and heartbeat.get("supervisor") == "app_timer"):
        # Ad-hoc development builds can be denied LaunchAgent bootstrap by
        # macOS. A heartbeat explicitly stamped by LIST's five-minute timer is
        # authoritative even where a sandboxed Python cannot enumerate GUI
        # processes through sysmond/pgrep.
        state = "running_in_app"
        pid = _list_app_pid()
        mode = "app_timer"
    effective_running = launchd_loaded or mode == "app_timer"
    heartbeat_ok = not isinstance(heartbeat, dict) or heartbeat.get("ok") is not False
    return {
        "ok": effective_running and heartbeat_ok,
        "label": SERVICE_LABEL,
        "installed": path.exists(),
        "loaded": launchd_loaded,
        "state": state,
        "pid": pid,
        "mode": mode,
        "plist": str(path),
        "heartbeat": heartbeat,
    }


__all__ = [
    "SERVICE_LABEL",
    "install_service",
    "run_automatic_checkpoints",
    "service_status",
    "uninstall_service",
]
