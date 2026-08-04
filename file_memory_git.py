#!/usr/bin/env python3
from __future__ import annotations

"""Git activity collector: what you BUILT today, per repo.

Registered repos (config.json "git_repos", managed via `journal
--add-repo/--remove-repo/--list-repos`) are scanned for the day's commits
and per-file change counts, feeding the Day Capsule's BUILT section, the
timeline, and the output stats — the mockup's "42 modified / 6 created"
made real from actual git history.
"""

import subprocess
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

from file_memory_config import load_config, save_config_value


def _git(repo: Path, *args: str) -> str:
    try:
        proc = subprocess.run(
            ["git", "-C", str(repo), *args],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=20,
        )
    except (subprocess.TimeoutExpired, FileNotFoundError) as exc:
        print(f"[file_memory] git failed in {repo}: {exc}", file=sys.stderr)
        return ""
    if proc.returncode != 0:
        return ""
    return proc.stdout


def registered_repos() -> list[Path]:
    return [Path(p) for p in load_config().get("git_repos", [])]


def add_repo(raw: str) -> Path:
    repo = Path(raw).expanduser().resolve()
    if not (repo / ".git").exists():
        raise ValueError(f"Not a git repository: {repo}")
    repos = [str(p) for p in registered_repos()]
    if str(repo) not in repos:
        repos.append(str(repo))
        save_config_value("git_repos", repos)
    return repo


def remove_repo(raw: str) -> None:
    repo = str(Path(raw).expanduser().resolve())
    repos = [str(p) for p in registered_repos() if str(p) != repo]
    save_config_value("git_repos", repos)


_SCAN_PARENTS = ["~", "~/Documents", "~/Projects", "~/Desktop", "~/dev", "~/code"]
_ACTIVE_WINDOW_DAYS = 21


def discover_active_projects(limit: int = 8) -> list[dict]:
    """The REAL 'what am I working on right now': git repos (registered +
    auto-found one level under common dev folders) with a commit in the last
    ~3 weeks, ranked by recency. This is what ACTIVE PROJECTS should show —
    not the capture tool's internal buckets."""
    seen: set = set()
    candidates: list[Path] = []
    for reg in registered_repos():
        if reg not in seen:
            seen.add(reg)
            candidates.append(reg)
    for raw_parent in _SCAN_PARENTS:
        parent = Path(raw_parent).expanduser()
        if not parent.is_dir():
            continue
        try:
            for child in parent.iterdir():
                if (child.is_dir() and not child.name.startswith(".")
                        and (child / ".git").exists() and child not in seen):
                    seen.add(child)
                    candidates.append(child)
        except OSError:
            continue

    cutoff = datetime.now() - timedelta(days=_ACTIVE_WINDOW_DAYS)
    active = []
    for repo in candidates:
        last = _git(repo, "log", "-1", "--format=%cI").strip()
        if not last:
            continue
        try:
            last_dt = datetime.fromisoformat(last.replace("Z", "+00:00")).replace(tzinfo=None)
        except ValueError:
            continue
        if last_dt < cutoff:
            continue
        count = _git(
            repo, "rev-list", "--count", "--all",
            f"--since={cutoff.isoformat()}",
        ).strip() or "0"
        active.append({
            "name": repo.name,
            "path": str(repo),
            "last": last_dt.isoformat(timespec="seconds"),
            "commits": int(count) if count.isdigit() else 0,
        })
    active.sort(key=lambda p: p["last"], reverse=True)
    return active[:limit]


def collect_git_activity(day: date) -> list[dict]:
    """Per-repo day summary: commits (time+subject) and A/M/D file counts."""
    since = datetime.combine(day, datetime.min.time()).isoformat()
    until = (datetime.combine(day, datetime.min.time()) + timedelta(days=1)).isoformat()
    activity = []
    for repo in registered_repos():
        if not (repo / ".git").exists():
            print(f"[file_memory] registered repo missing: {repo}", file=sys.stderr)
            continue
        log = _git(
            repo, "log", "--all", f"--since={since}", f"--until={until}",
            "--date=format:%H:%M", "--pretty=%ad|%s",
        )
        commits = []
        for line in log.splitlines():
            if "|" in line:
                time_part, subject = line.split("|", 1)
                commits.append({"time": time_part, "subject": subject.strip()})
        if not commits:
            continue
        commits.reverse()  # chronological

        status_out = _git(
            repo, "log", "--all", f"--since={since}", f"--until={until}",
            "--name-status", "--pretty=format:",
        )
        modified: set = set()
        created: set = set()
        deleted: set = set()
        for line in status_out.splitlines():
            if not line or "\t" not in line:
                continue
            status, *paths = line.split("\t")
            target = paths[-1] if paths else ""
            code = status[:1]
            if code == "A":
                created.add(target)
            elif code == "D":
                deleted.add(target)
            elif code in {"M", "R", "C"}:
                modified.add(target)
        activity.append({
            "repo": str(repo),
            "name": repo.name,
            "commits": commits,
            "modified": len(modified - created),
            "created": len(created),
            "deleted": len(deleted),
            "files": sorted(modified | created)[:80],
        })
    return activity
