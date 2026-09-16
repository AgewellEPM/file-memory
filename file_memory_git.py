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
import re
import json
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Optional, Union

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


def canonical_git_root(raw: Union[Path, str]) -> Optional[Path]:
    """Resolve a worktree to its Git top level, excluding broad home/root repos."""
    candidate = Path(raw).expanduser()
    if not candidate.exists():
        return None
    if candidate.is_file():
        candidate = candidate.parent
    top = _git(candidate, "rev-parse", "--show-toplevel").strip()
    if not top:
        return None
    try:
        root = Path(top).resolve()
        home = Path.home().resolve()
    except OSError:
        return None
    if root in {Path("/"), home}:
        return None
    return root


def known_repos(limit: int = 128) -> list[Path]:
    """Canonical repos known through config, common roots, or observed activity."""
    candidates: list[Path] = list(registered_repos())
    for raw_parent in _SCAN_PARENTS:
        parent = Path(raw_parent).expanduser()
        if not parent.is_dir():
            continue
        try:
            candidates.extend(
                child for child in parent.iterdir()
                if child.is_dir() and not child.name.startswith(".")
                   and (child / ".git").exists()
            )
        except OSError:
            continue
    try:
        from file_memory_storage import ensure_db

        conn = ensure_db()
        has_events = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='activity_events'"
        ).fetchone()
        if has_events:
            candidates.extend(
                Path(row["project_path"]) for row in conn.execute(
                    """
                    SELECT project_path, MAX(occurred_at) AS last_seen
                    FROM activity_events
                    WHERE project_path IS NOT NULL AND project_path != ''
                    GROUP BY project_path ORDER BY last_seen DESC LIMIT 1200
                    """
                ).fetchall()
            )
    except Exception:
        pass

    repos: list[Path] = []
    seen: set[Path] = set()
    for candidate in candidates:
        root = canonical_git_root(candidate)
        if root is None or root in seen:
            continue
        seen.add(root)
        repos.append(root)
        if len(repos) >= max(1, int(limit)):
            break
    return repos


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


_SCAN_PARENTS = [
    "~", "~/Documents", "~/Projects", "~/Desktop", "~/dev", "~/code", "~/research",
]
_ACTIVE_WINDOW_DAYS = 21

_PROJECT_QUERY_NOISE = {
    "about", "all", "and", "associated", "bunch", "each", "every", "explore",
    "file", "files", "folder", "folders", "for", "from", "give", "had", "have",
    "into", "layout", "list", "me", "our", "project", "projects", "show", "system",
    "systems", "that", "the", "them", "through", "walk", "we", "what", "with",
    "work", "worked", "working",
}
_PROJECT_INTENT_WORDS = {
    "codebase", "codebases", "folder", "folders", "project", "projects", "repo",
    "repos", "repositories", "repository", "system", "systems",
}
_PROJECT_LAYOUT_IGNORES = {
    ".git", ".build", ".cache", ".idea", ".pytest_cache", ".swiftpm", ".venv",
    "__pycache__", "build", "dist", "node_modules", "target", "vendor",
}


def _project_query_terms(query: str) -> list[str]:
    """Meaningful directory-name anchors from a conversational project query."""
    words = re.findall(r"[a-z0-9][a-z0-9_-]*", query.lower())
    return list(dict.fromkeys(
        word for word in words if len(word) >= 3 and word not in _PROJECT_QUERY_NOISE
    ))


def _readme_synopsis(repo: Path) -> tuple[str, str]:
    try:
        readmes = sorted(
            (path for path in repo.iterdir()
             if path.is_file() and path.name.lower().startswith("readme")),
            key=lambda path: (path.suffix.lower() not in {".md", ".txt"}, path.name.lower()),
        )
    except OSError:
        return "", ""
    if not readmes:
        return "", ""
    readme = readmes[0]
    try:
        raw = readme.read_text(encoding="utf-8", errors="ignore")[:20000]
    except OSError:
        return "", str(readme)
    paragraphs: list[str] = []
    current: list[str] = []
    in_code = False
    for raw_line in raw.splitlines():
        line = raw_line.strip()
        if line.startswith("```"):
            in_code = not in_code
            continue
        if in_code:
            continue
        if not line:
            if current:
                paragraphs.append(" ".join(current))
                current = []
            continue
        if (line.startswith(("#", "![", "[![", "<", "|", "---"))
                or line.lower().startswith(("license", "table of contents"))):
            continue
        clean = re.sub(r"\[([^]]+)\]\([^)]+\)", r"\1", line)
        clean = re.sub(r"[`*_>]", "", clean).strip()
        if clean:
            current.append(clean)
    if current:
        paragraphs.append(" ".join(current))
    synopsis = next((p for p in paragraphs if len(p) >= 30), "")
    return synopsis[:360], str(readme)


def _project_layout(repo: Path) -> dict:
    try:
        children = sorted(
            (path for path in repo.iterdir()
             if not path.name.startswith(".") and path.name not in _PROJECT_LAYOUT_IGNORES),
            key=lambda path: (not path.is_dir(), path.name.lower()),
        )
    except OSError:
        children = []
    folders = [path.name for path in children if path.is_dir()]
    files = [path.name for path in children if path.is_file()]
    tracked = [line for line in _git(repo, "ls-files").splitlines() if line]
    return {
        "folders": folders[:24],
        "folder_count": len(folders),
        "files": files[:24],
        "top_level_file_count": len(files),
        "tracked_file_count": len(tracked),
    }


def _git_state(repo: Path) -> str:
    marker = repo / ".git"
    if marker.is_dir():
        return "git repository"
    if marker.is_file():
        try:
            pointer = marker.read_text(encoding="utf-8", errors="ignore").strip()
        except OSError:
            return "git worktree metadata unreadable"
        if pointer.lower().startswith("gitdir:"):
            target = Path(pointer.split(":", 1)[1].strip()).expanduser()
            if not target.is_absolute():
                target = repo / target
            return ("git worktree" if target.exists()
                    else "broken git worktree link (metadata target is missing)")
        return "git worktree metadata unreadable"
    return "not a git repository"


def discover_matching_projects(
    query: str, limit: int = 32, roots: Optional[list[Path]] = None,
) -> list[dict]:
    """Inventory local projects whose directory names match a natural query.

    This is deliberately read-only and bounded to one directory level beneath
    the normal development roots. It powers exhaustive project questions in
    Chat without sending the filesystem anywhere.
    """
    query_words = set(re.findall(r"[a-z0-9][a-z0-9_-]*", query.lower()))
    if not query_words.intersection(_PROJECT_INTENT_WORDS):
        return []
    terms = _project_query_terms(query)
    if not terms:
        return []
    if roots is not None:
        parents = roots
    else:
        parents = [Path(raw).expanduser() for raw in _SCAN_PARENTS]
        volumes = Path("/Volumes")
        if volumes.is_dir():
            try:
                for volume in volumes.iterdir():
                    if not volume.is_dir():
                        continue
                    try:
                        if volume.resolve() == Path("/"):
                            continue
                    except OSError:
                        pass
                    parents.append(volume)
            except OSError:
                pass
    seen: set[Path] = set()
    candidates: list[tuple[int, Path]] = []
    for parent in parents:
        if not parent.is_dir():
            continue
        try:
            children = list(parent.iterdir())
        except OSError:
            continue
        for child in children:
            if not child.is_dir() or child.name.startswith("."):
                continue
            try:
                resolved = child.resolve()
            except OSError:
                resolved = child
            if resolved in seen:
                continue
            normalized = re.sub(r"[^a-z0-9]+", "-", child.name.lower())
            matched = [term for term in terms if term in normalized]
            if not matched:
                continue
            seen.add(resolved)
            score = sum(8 if normalized.startswith(term) else 4 for term in matched)
            if (child / ".git").exists():
                score += 2
            candidates.append((score, child))

    candidates.sort(key=lambda item: (-item[0], item[1].name.lower()))
    projects: list[dict] = []
    for _score, repo in candidates[:limit]:
        synopsis, readme_path = _readme_synopsis(repo)
        layout = _project_layout(repo)
        branch = _git(repo, "branch", "--show-current").strip()
        latest = _git(repo, "log", "--all", "-1", "--date=short", "--format=%ad|%s").strip()
        first_lines = _git(
            repo, "log", "--all", "--reverse", "--date=short", "--format=%ad|%s",
        ).splitlines()
        first = first_lines[0].strip() if first_lines else ""
        if not synopsis:
            subject = latest.split("|", 1)[-1] if latest else ""
            synopsis = (f"Local project; latest recorded change: {subject}"
                        if subject else "Local project directory")
        projects.append({
            "name": repo.name,
            "path": str(repo),
            "source_path": readme_path or str(repo),
            "synopsis": synopsis,
            "branch": branch,
            "first": first,
            "latest": latest,
            "git_state": _git_state(repo),
            **layout,
        })
    return projects


def discover_active_projects(limit: int = 8) -> list[dict]:
    """The REAL 'what am I working on right now': git repos (registered +
    auto-found one level under common dev folders) with a commit in the last
    ~3 weeks, ranked by recency. This is what ACTIVE PROJECTS should show —
    not the capture tool's internal buckets."""
    candidates = known_repos(limit=256)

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


def _parse_history_log(raw: str) -> list[dict]:
    commits: list[dict] = []
    for chunk in raw.split("\x1e"):
        lines = [line for line in chunk.strip("\n").splitlines()]
        if not lines or "\x1f" not in lines[0]:
            continue
        fields = lines[0].split("\x1f", 7)
        if len(fields) != 8:
            continue
        (oid, short_oid, authored_at, committed_at, author, refs, parents,
         subject) = fields
        changed = []
        created = modified = deleted = 0
        for line in lines[1:]:
            if not line or "\t" not in line:
                continue
            parts = line.split("\t")
            status = parts[0]
            code = status[:1]
            old_path = parts[1] if len(parts) > 2 and code in {"R", "C"} else None
            path = parts[-1]
            if code == "A":
                created += 1
            elif code == "D":
                deleted += 1
            else:
                modified += 1
            changed.append({
                "status": status,
                "path": path,
                "old_path": old_path,
            })
        commits.append({
            "id": oid,
            "short_id": short_oid,
            # Git's --since/--until day boundary is based on the committer
            # timestamp. Use that same instant for the calendar/timeline while
            # retaining the author timestamp as provenance.
            "time": committed_at[11:16] if len(committed_at) >= 16 else committed_at,
            "occurred_at": committed_at,
            "authored_at": authored_at,
            "committed_at": committed_at,
            "author": author,
            "refs": refs,
            "parents": [value for value in parents.split() if value],
            "subject": subject.strip(),
            "created": created,
            "modified": modified,
            "deleted": deleted,
            "files": changed,
        })
    return commits


def git_project_history(
    raw_repo: Union[Path, str], *, day: Optional[date] = None,
    limit: int = 200,
) -> list[dict]:
    """Commit IDs, provenance, parentage, and per-commit files for a project."""
    repo = canonical_git_root(raw_repo)
    if repo is None:
        raise ValueError(f"Not a safe project Git repository: {raw_repo}")
    args = ["log", "--all", f"--max-count={max(1, int(limit))}"]
    if day is not None:
        lower = datetime.combine(day, datetime.min.time()).isoformat()
        upper = (datetime.combine(day, datetime.min.time()) + timedelta(days=1)).isoformat()
        args += [f"--since={lower}", f"--until={upper}"]
    args += [
        "--date=iso-strict",
        "--pretty=format:%x1e%H%x1f%h%x1f%aI%x1f%cI%x1f%an%x1f%D%x1f%P%x1f%s",
        "--name-status", "--find-renames", "--find-copies",
    ]
    return _parse_history_log(_git(repo, *args))


def git_file_history(
    raw_repo: Union[Path, str], raw_file: Union[Path, str], *,
    limit: int = 200,
) -> list[dict]:
    """Follow one project-relative file through renames with full commit IDs."""
    repo = canonical_git_root(raw_repo)
    if repo is None:
        raise ValueError(f"Not a safe project Git repository: {raw_repo}")
    candidate = Path(raw_file)
    if candidate.is_absolute():
        try:
            relative = candidate.resolve().relative_to(repo)
        except (OSError, ValueError):
            raise ValueError("file is outside the project")
    else:
        relative = candidate
    if not relative.parts or ".." in relative.parts:
        raise ValueError("file path must stay inside the project")
    raw = _git(
        repo, "log", "--follow", f"--max-count={max(1, int(limit))}",
        "--date=iso-strict",
        "--pretty=format:%x1e%H%x1f%h%x1f%aI%x1f%cI%x1f%an%x1f%D%x1f%P%x1f%s",
        "--name-status", "--find-renames", "--", str(relative),
    )
    return _parse_history_log(raw)


def cmd_git_history(args) -> None:
    repo = canonical_git_root(args.project)
    if repo is None:
        raise ValueError(f"Not a safe project Git repository: {args.project}")
    selected_day = date.fromisoformat(args.date) if getattr(args, "date", None) else None
    if getattr(args, "file", None):
        commits = git_file_history(repo, args.file, limit=args.limit)
    else:
        commits = git_project_history(repo, day=selected_day, limit=args.limit)
    payload = {
        "project": str(repo),
        "name": repo.name,
        "branch": _git(repo, "branch", "--show-current").strip(),
        "head": _git(repo, "rev-parse", "HEAD").strip(),
        "date": args.date or None,
        "file": args.file or None,
        "commits": commits,
    }
    print(json.dumps(payload, ensure_ascii=False,
                     indent=None if getattr(args, "json", False) else 2))


def collect_git_activity(day: date) -> list[dict]:
    """Per-repo day summary: commits (time+subject) and A/M/D file counts."""
    since = datetime.combine(day, datetime.min.time()).isoformat()
    until = (datetime.combine(day, datetime.min.time()) + timedelta(days=1)).isoformat()
    activity = []
    for repo in known_repos():
        if not (repo / ".git").exists():
            print(f"[file_memory] registered repo missing: {repo}", file=sys.stderr)
            continue
        commits = list(reversed(git_project_history(repo, day=day, limit=500)))
        if not commits:
            continue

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
            "files": sorted(modified | created | deleted)[:80],
            "deleted_files": sorted(deleted)[:80],
        })
    return activity


def collect_worktree_activity() -> list[dict]:
    """Live, uncommitted work in registered repositories.

    Commits describe what finished; the worktree describes what is being
    worked on right now. The live daily scribe uses both so the journal does
    not go blank during a long implementation session before the commit.
    """
    activity = []
    for repo in known_repos():
        if not (repo / ".git").exists():
            continue
        lines = [line for line in _git(repo, "status", "--short").splitlines() if line]
        if not lines:
            continue
        created = 0
        modified = 0
        deleted = 0
        files = []
        for line in lines:
            code = line[:2]
            raw_path = line[3:].strip() if len(line) > 3 else ""
            # Renames are shown as old -> new; the destination is what the
            # day summary should name.
            path = raw_path.split(" -> ")[-1]
            if path:
                files.append(path)
            if code == "??" or "A" in code:
                created += 1
            elif "D" in code:
                deleted += 1
            else:
                modified += 1
        activity.append({
            "repo": str(repo),
            "name": repo.name,
            "changes": len(lines),
            "modified": modified,
            "created": created,
            "deleted": deleted,
            "files": files[:40],
        })
    return activity
