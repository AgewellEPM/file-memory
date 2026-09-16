#!/usr/bin/env python3
"""Read-only project aggregates for LIST's Projects and history surfaces.

This module composes existing evidence instead of creating another project
store.  Git establishes canonical project identity, Captain supplies current
worktree state and structure, and SQLite contributes AI, activity, task, and
recovery evidence when those schemas already exist.  No schema initializer or
ingester is called from this read path.

For a selected date, every count and every timeline source is independently
date-scoped.  A repository with no evidence on that date is omitted from
``list_projects``.  ``project_history`` still returns current branch/head/tree
metadata because those fields describe the worktree now, not historical
activity.
"""

from __future__ import annotations

import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple, Union

import file_memory_git as _git_backend
import file_memory_recovery as _recovery_backend
import file_memory_tasks as _task_backend
from file_memory_git import canonical_git_root, git_project_history, known_repos
from file_memory_project_tree import ProjectTreeError, captain_context


Pathish = Union[str, Path]
_MAX_PROJECTS = 1024
_MAX_TIMELINE = 10_000
_MAX_GIT_DAY_COMMITS = 10_000


def _selected_day(raw: Optional[str]) -> Tuple[Optional[str], Optional[date]]:
    if raw is None:
        return None, None
    text = str(raw).strip()
    try:
        parsed = date.fromisoformat(text)
    except ValueError as exc:
        raise ValueError("day must be an ISO date (YYYY-MM-DD)") from exc
    return parsed.isoformat(), parsed


def _bounded_limit(value: int, maximum: int) -> int:
    if isinstance(value, bool):
        raise ValueError("limit must be a positive integer")
    try:
        parsed = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError("limit must be a positive integer") from exc
    if parsed < 1:
        raise ValueError("limit must be a positive integer")
    return min(parsed, maximum)


def _table_exists(conn: sqlite3.Connection, table: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
    ).fetchone()
    return row is not None


def _rows(
    conn: sqlite3.Connection, sql: str, params: Sequence[Any] = ()
) -> List[Dict[str, Any]]:
    cursor = conn.execute(sql, tuple(params))
    values = cursor.fetchall()
    if values and isinstance(values[0], sqlite3.Row):
        return [dict(row) for row in values]
    names = [column[0] for column in cursor.description or ()]
    return [dict(zip(names, row)) for row in values]


def _one(
    conn: sqlite3.Connection, sql: str, params: Sequence[Any] = ()
) -> Optional[Dict[str, Any]]:
    cursor = conn.execute(sql, tuple(params))
    row = cursor.fetchone()
    if row is None:
        return None
    if isinstance(row, sqlite3.Row):
        return dict(row)
    names = [column[0] for column in cursor.description or ()]
    return dict(zip(names, row))


def _canonical_repo(project: Pathish) -> Path:
    root = canonical_git_root(project)
    if root is None:
        raise ValueError("Not a safe project Git repository: %s" % project)
    return root


def _local_iso(raw: Any) -> str:
    """Normalize heterogeneous evidence clocks to local-naive ISO seconds."""

    text = str(raw or "").strip()
    if not text:
        return ""
    candidate = text[:-1] + "+00:00" if text.endswith(("Z", "z")) else text
    try:
        parsed = datetime.fromisoformat(candidate)
    except ValueError:
        return text
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone().replace(tzinfo=None)
    return parsed.isoformat(timespec="seconds")


def _time_key(raw: Any) -> Tuple[int, str]:
    normalized = _local_iso(raw)
    if not normalized:
        return (0, "")
    try:
        parsed = datetime.fromisoformat(normalized)
        return (1, "%020.6f" % parsed.timestamp())
    except (OSError, OverflowError, ValueError):
        return (1, normalized)


def _latest(values: Iterable[Optional[str]]) -> Optional[str]:
    present = [value for value in values if value]
    return max(present, key=_time_key) if present else None


def _committer_times(repo: Path, commit_ids: Sequence[str]) -> Dict[str, str]:
    """Fetch Git committer time for rows whose history API exposes author time.

    Git's ``--since``/``--until`` selection is based on committer time, while
    :func:`git_project_history` currently formats ``%ad``.  Replacing the
    display/sort timestamp with ``%cI`` keeps selected-day results internally
    truthful.  Calls are chunked to keep argv bounded.
    """

    result: Dict[str, str] = {}
    for start in range(0, len(commit_ids), 200):
        chunk = list(commit_ids[start:start + 200])
        if not chunk:
            continue
        raw = _git_backend._git(
            repo, "show", "-s", "--format=%H%x1f%cI", *chunk
        )
        for line in raw.splitlines():
            if "\x1f" not in line:
                continue
            oid, occurred_at = line.split("\x1f", 1)
            if oid and occurred_at:
                result[oid] = _local_iso(occurred_at)
    return result


def _git_commits(
    repo: Path, *, selected: Optional[date], limit: int
) -> List[Dict[str, Any]]:
    commits = git_project_history(repo, day=selected, limit=max(1, limit))
    times = _committer_times(repo, [str(row.get("id") or "") for row in commits])
    normalized: List[Dict[str, Any]] = []
    for source in commits:
        row = dict(source)
        row["files"] = [dict(item) for item in source.get("files") or []]
        occurred_at = times.get(str(row.get("id") or "")) \
            or _local_iso(row.get("occurred_at"))
        row["occurred_at"] = occurred_at
        row["time"] = occurred_at[11:16] if len(occurred_at) >= 16 else occurred_at
        if selected is not None and not occurred_at.startswith(selected.isoformat()):
            # Fail closed if Git selected a commit whose displayed timestamp
            # cannot be reconciled with the requested local calendar day.
            continue
        normalized.append(row)
    return normalized


def _git_commit_count(repo: Path, selected: Optional[date]) -> int:
    arguments = ["rev-list", "--count", "--all"]
    if selected is not None:
        lower = datetime.combine(selected, datetime.min.time())
        upper = lower + timedelta(days=1)
        arguments.extend((
            "--since=%s" % lower.isoformat(),
            "--until=%s" % upper.isoformat(),
        ))
    raw = _git_backend._git(repo, *arguments).strip()
    return int(raw) if raw.isdigit() else 0


def _worktree_observed_on_day(repo: Path, selected: date) -> bool:
    """Whether a currently dirty path carries filesystem evidence for a day.

    A dirty repo can stay dirty for months, so current status alone must not
    make it appear on every visit to today's calendar.  Porcelain ``-z`` is
    filename-safe; existing paths use their mtime and deleted paths use the
    nearest surviving parent directory as bounded evidence.
    """
    raw = _git_backend._git(
        repo, "status", "--porcelain=v1", "-z", "--untracked-files=normal",
    )
    tokens = [token for token in raw.split("\0") if token]
    paths: List[str] = []
    index = 0
    while index < len(tokens):
        token = tokens[index]
        index += 1
        if len(token) < 4:
            continue
        code = token[:2]
        paths.append(token[3:])
        if ("R" in code or "C" in code) and index < len(tokens):
            paths.append(tokens[index])
            index += 1
    for raw_path in paths:
        relative = Path(raw_path)
        if relative.is_absolute() or ".." in relative.parts:
            continue
        candidate = repo.joinpath(*relative.parts)
        while candidate != repo and not candidate.exists() and not candidate.is_symlink():
            candidate = candidate.parent
        try:
            observed = datetime.fromtimestamp(candidate.lstat().st_mtime).date()
        except OSError:
            continue
        if observed == selected:
            return True
    return False


def _current_state(repo: Path, *, include_tree: bool) -> Dict[str, Any]:
    if not include_tree:
        raw_status = _git_backend._git(
            repo, "status", "--porcelain=v1", "-z", "--untracked-files=normal",
        )
        tokens = [token for token in raw_status.split("\0") if token]
        change_count = 0
        index = 0
        while index < len(tokens):
            token = tokens[index]
            index += 1
            if len(token) < 4:
                continue
            change_count += 1
            if ("R" in token[:2] or "C" in token[:2]) and index < len(tokens):
                index += 1
        return {
            "branch": _git_backend._git(
                repo, "symbolic-ref", "--quiet", "--short", "HEAD",
            ).strip() or None,
            "head": _git_backend._git(
                repo, "rev-parse", "--verify", "HEAD",
            ).strip() or None,
            "dirty": change_count > 0,
            "changes": change_count,
            "status_changes": [],
            "tree": {},
        }
    tree_limit = 120 if include_tree else 1
    status_limit = 120 if include_tree else 1
    try:
        context = captain_context(
            repo, tree_limit=tree_limit, status_limit=status_limit
        )
        git = context.get("git") or {}
        full_head = _git_backend._git(
            repo, "rev-parse", "--verify", "HEAD"
        ).strip()
        return {
            "branch": git.get("branch"),
            "head": full_head or git.get("head"),
            "dirty": bool(git.get("dirty")),
            "changes": int(git.get("total_changes") or 0),
            "status_changes": list(git.get("changes") or []),
            "tree": context.get("tree") or {},
        }
    except ProjectTreeError:
        # Canonicalization has already proven the repository.  If the bounded
        # tree/status inspection races with removal, preserve a usable project
        # record without pretending the missing status is dirty.
        return {
            "branch": _git_backend._git(repo, "branch", "--show-current").strip() or None,
            "head": _git_backend._git(repo, "rev-parse", "--verify", "HEAD").strip() or None,
            "dirty": False,
            "changes": 0,
            "status_changes": [],
            "tree": {},
        }


def _database_project_paths(
    conn: sqlite3.Connection, selected_day: Optional[str]
) -> List[str]:
    """Read project identities already present in optional evidence schemas."""

    discovered: List[str] = []
    queries: List[Tuple[bool, str, Tuple[Any, ...]]] = []
    if _table_exists(conn, "activity_events"):
        where = "AND substr(occurred_at,1,10)=?" if selected_day else ""
        params: Tuple[Any, ...] = (selected_day,) if selected_day else ()
        queries.append((True, """
            SELECT DISTINCT project_path AS path FROM activity_events
            WHERE project_path IS NOT NULL AND project_path != '' %s
        """ % where, params))
    if _table_exists(conn, "ai_edits"):
        where = "AND substr(occurred_at,1,10)=?" if selected_day else ""
        params = (selected_day,) if selected_day else ()
        queries.append((True, """
            SELECT DISTINCT project AS path FROM ai_edits
            WHERE project IS NOT NULL AND project != '' %s
        """ % where, params))
    if _table_exists(conn, "project_tasks"):
        if selected_day and _table_exists(conn, "project_task_events"):
            queries.append((True, """
                SELECT DISTINCT t.project_path AS path
                FROM project_tasks t
                JOIN project_task_events e
                  ON e.task_id=t.id AND e.project_path=t.project_path
                WHERE substr(e.occurred_at,1,10)=?
            """, (selected_day,)))
        elif not selected_day:
            queries.append((True,
                "SELECT DISTINCT project_path AS path FROM project_tasks", ()))
    if (_table_exists(conn, "recovery_projects")
            and _table_exists(conn, "recovery_checkpoints")):
        if selected_day:
            queries.append((True, """
                SELECT DISTINCT p.project_path AS path
                FROM recovery_projects p
                JOIN recovery_checkpoints c ON c.project_id=p.project_id
                WHERE substr(c.started_at,1,10)=?
            """, (selected_day,)))
        else:
            queries.append((True,
                "SELECT DISTINCT project_path AS path FROM recovery_projects", ()))

    for _enabled, sql, params in queries:
        try:
            discovered.extend(
                str(row["path"]) for row in _rows(conn, sql, params) if row.get("path")
            )
        except sqlite3.OperationalError:
            # Optional/older partial schemas are absence of evidence, not a
            # reason for the entire Projects surface to fail.
            continue
    return discovered


def _candidate_repos(
    conn: sqlite3.Connection, selected_day: Optional[str], limit: int
) -> List[Path]:
    scan_limit = min(_MAX_PROJECTS, max(128, limit * 8))
    candidates: List[Tuple[Any, bool]] = []
    try:
        candidates.extend((path, True) for path in known_repos(limit=scan_limit))
    except Exception:
        pass
    candidates.extend(
        (path, False) for path in _database_project_paths(conn, selected_day)
    )

    repos: List[Path] = []
    seen = set()
    for raw, trusted_relative in candidates:
        path = Path(str(raw)).expanduser()
        if not trusted_relative and not path.is_absolute():
            # ``ai_edits.project_name`` and free-form activity labels must not
            # accidentally resolve against LIST's own working directory.
            continue
        root = canonical_git_root(path)
        if root is None or root in seen:
            continue
        seen.add(root)
        repos.append(root)
    return repos


def _ai_summary(
    conn: sqlite3.Connection, project: str, selected_day: Optional[str]
) -> Tuple[int, Optional[str]]:
    if not _table_exists(conn, "ai_edits"):
        return 0, None
    where = "project=?"
    params: List[Any] = [project]
    if selected_day:
        where += " AND substr(occurred_at,1,10)=?"
        params.append(selected_day)
    try:
        row = _one(
            conn,
            "SELECT COUNT(*) AS count, MAX(occurred_at) AS last_at "
            "FROM ai_edits WHERE " + where,
            params,
        )
    except sqlite3.OperationalError:
        return 0, None
    return (int(row["count"] or 0), row.get("last_at")) if row else (0, None)


def _activity_summary(
    conn: sqlite3.Connection, project: str, selected_day: Optional[str]
) -> Tuple[int, Optional[str]]:
    if not _table_exists(conn, "activity_events"):
        return 0, None
    where = "project_path=?"
    params: List[Any] = [project]
    if selected_day:
        where += " AND substr(occurred_at,1,10)=?"
        params.append(selected_day)
    try:
        row = _one(
            conn,
            "SELECT COUNT(*) AS count, MAX(occurred_at) AS last_at "
            "FROM activity_events WHERE " + where,
            params,
        )
    except sqlite3.OperationalError:
        return 0, None
    return (int(row["count"] or 0), row.get("last_at")) if row else (0, None)


def _checkpoint_summary(
    conn: sqlite3.Connection, project: str, selected_day: Optional[str]
) -> Tuple[int, Optional[str]]:
    if not (_table_exists(conn, "recovery_projects")
            and _table_exists(conn, "recovery_checkpoints")):
        return 0, None
    where = "p.project_path=?"
    params: List[Any] = [project]
    if selected_day:
        where += " AND substr(c.started_at,1,10)=?"
        params.append(selected_day)
    try:
        row = _one(conn, """
            SELECT COUNT(*) AS count, MAX(c.started_at) AS last_at
            FROM recovery_checkpoints c
            JOIN recovery_projects p ON p.project_id=c.project_id
            WHERE %s
        """ % where, params)
    except sqlite3.OperationalError:
        return 0, None
    return (int(row["count"] or 0), row.get("last_at")) if row else (0, None)


def _checkpoint_rows(
    conn: sqlite3.Connection,
    project: str,
    selected_day: Optional[str],
    limit: int,
) -> List[Dict[str, Any]]:
    if not (_table_exists(conn, "recovery_projects")
            and _table_exists(conn, "recovery_checkpoints")):
        return []
    where = "p.project_path=?"
    params: List[Any] = [project]
    if selected_day:
        where += " AND substr(c.started_at,1,10)=?"
        params.append(selected_day)
    params.append(limit)
    try:
        # Reuse recovery's row adapter and schema contract without calling its
        # schema-installing list API from this read-only path.
        rows = _recovery_backend._fetchall(conn, """
            SELECT c.*, p.project_path, p.shadow_git_dir
            FROM recovery_checkpoints c
            JOIN recovery_projects p ON p.project_id=c.project_id
            WHERE %s
            ORDER BY c.started_at DESC, c.rowid DESC LIMIT ?
        """ % where, tuple(params))
    except (sqlite3.OperationalError, _recovery_backend.RecoveryError):
        return []
    for row in rows:
        row.setdefault("id", row.get("checkpoint_id"))
        row.setdefault("created_at", row.get("started_at"))
    return rows


def _task_data(
    conn: sqlite3.Connection,
    project: str,
    selected_day: Optional[str],
    event_limit: int,
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    if not _table_exists(conn, "project_tasks"):
        return [], []
    if selected_day and not _table_exists(conn, "project_task_events"):
        return [], []
    try:
        visible = _task_backend.list_tasks(
            conn,
            project,
            include_archived=bool(selected_day),
            day=selected_day,
        )
        events = []
        if _table_exists(conn, "project_task_events"):
            events = _task_backend.list_task_events(
                conn,
                project,
                day=selected_day,
                limit=min(10_000, max(event_limit, 500)),
            )
        return visible, events
    except (sqlite3.OperationalError, ValueError):
        return [], []


def _project_summary(
    conn: sqlite3.Connection,
    repo: Path,
    selected_day: Optional[str],
    selected_date: Optional[date],
    *,
    commit_count_hint: Optional[int] = None,
    live_today_hint: Optional[bool] = None,
    state_hint: Optional[Dict[str, Any]] = None,
    commits_hint: Optional[List[Dict[str, Any]]] = None,
) -> Tuple[Dict[str, Any], int]:
    state = state_hint if state_hint is not None else _current_state(
        repo, include_tree=False
    )
    if selected_date is None:
        commits = _git_commits(repo, selected=None, limit=1)
        commit_count = _git_commit_count(repo, None)
        files_changed = state["changes"]
    else:
        selected_count = (commit_count_hint if commit_count_hint is not None
                          else _git_commit_count(repo, selected_date))
        if commits_hint is not None:
            commits = commits_hint
        else:
            commits = (_git_commits(
                repo,
                selected=selected_date,
                limit=min(_MAX_GIT_DAY_COMMITS, max(1, selected_count)),
            ) if selected_count else [])
        # Count the same normalized, fail-closed set that feeds the timeline.
        # This avoids an inclusive Git boundary or malformed timestamp making
        # the aggregate claim evidence that the selected-day view cannot show.
        commit_count = len(commits)
        files_changed = len({
            str(change.get("path") or "")
            for commit in commits
            for change in commit.get("files") or []
            if change.get("path")
        })

    ai_count, ai_last = _ai_summary(conn, str(repo), selected_day)
    activity_count, activity_last = _activity_summary(
        conn, str(repo), selected_day
    )
    checkpoint_count, checkpoint_last = _checkpoint_summary(
        conn, str(repo), selected_day
    )
    task_rows, task_events = _task_data(
        conn, str(repo), selected_day, event_limit=1
    )
    task_last = _latest(event.get("occurred_at") for event in task_events)
    git_last = _latest(commit.get("occurred_at") for commit in commits)
    last_activity_raw = _latest((
        git_last, ai_last, activity_last, checkpoint_last, task_last,
    ))
    # A dirty worktree observed right now is valid evidence for today's view,
    # even before the collector has ingested its first filesystem event. It is
    # never projected backward into a historical date.
    observed_live_today = bool(
        selected_date is not None
        and selected_date == date.today()
        and state["dirty"]
        and (live_today_hint if live_today_hint is not None
             else _worktree_observed_on_day(repo, selected_date))
    )
    if observed_live_today:
        files_changed = max(files_changed, int(state["changes"] or 0))
        last_activity_raw = _latest((
            last_activity_raw, datetime.now().astimezone().isoformat(timespec="seconds"),
        ))
    last_activity = _local_iso(last_activity_raw) if last_activity_raw else None
    evidence_count = (
        commit_count + ai_count + activity_count + checkpoint_count
        + len(task_rows) + (1 if observed_live_today else 0)
    )
    return ({
        "path": str(repo),
        "name": repo.name,
        "branch": state["branch"],
        "head": state["head"],
        "dirty": state["dirty"],
        "commits": commit_count,
        "files_changed": files_changed,
        "ai_edits": ai_count,
        "checkpoints": checkpoint_count,
        "tasks": len(task_rows),
        "last_activity": last_activity,
    }, evidence_count)


def list_projects(
    conn: sqlite3.Connection,
    day: Optional[str] = None,
    limit: int = 128,
) -> Dict[str, Any]:
    """Return current project state plus date-scoped evidence counts.

    With no date, known repositories may be returned even if LIST has not yet
    captured activity for them.  ``files_changed`` then describes the current
    worktree.  With a date, it is the distinct set of files in that day's Git
    commits and projects with zero evidence from every source are omitted.
    """

    selected_day, selected_date = _selected_day(day)
    limit = _bounded_limit(limit, _MAX_PROJECTS)
    projects: List[Dict[str, Any]] = []
    candidates = _candidate_repos(conn, selected_day, limit)
    probe_hints: Dict[Path, Dict[str, Any]] = {}
    if selected_date is not None:
        # Captain context is intentionally thorough (tree ignore checks plus a
        # complete status scan). Running it for every known repository made a
        # day click wait tens of seconds. First use one cheap Git probe and the
        # already date-filtered DB identities, then fully inspect only projects
        # that can actually appear on the selected day.
        evidence_paths: set[str] = set()
        for raw in _database_project_paths(conn, selected_day):
            root = canonical_git_root(raw) if Path(raw).is_absolute() else None
            if root is not None:
                evidence_paths.add(str(root))
        today = selected_date == date.today()
        def probe(repo: Path) -> Tuple[Path, bool, Dict[str, Any]]:
            try:
                commit_count = _git_commit_count(repo, selected_date)
                live_today = bool(today and _worktree_observed_on_day(
                    repo, selected_date
                ))
                has_evidence = (str(repo) in evidence_paths
                                or commit_count > 0 or live_today)
                commits = (_git_commits(
                    repo, selected=selected_date,
                    limit=min(_MAX_GIT_DAY_COMMITS, max(1, commit_count)),
                ) if commit_count else [])
                state = _current_state(repo, include_tree=False) if has_evidence else None
                return repo, has_evidence, {
                    "commit_count": commit_count,
                    "live_today": live_today,
                    "commits": commits,
                    "state": state,
                }
            except Exception:
                return repo, str(repo) in evidence_paths, {}

        # Each probe is a read-only Git subprocess and independent of SQLite.
        # Parallelizing bounded probes keeps a calendar click responsive even
        # when LIST knows about projects on slower external volumes.
        with ThreadPoolExecutor(max_workers=min(24, max(1, len(candidates)))) as pool:
            probed = list(pool.map(probe, candidates))
        candidates = [repo for repo, keep, _hint in probed if keep]
        probe_hints = {repo: hint for repo, keep, hint in probed if keep}
    for repo in candidates:
        try:
            hint = probe_hints.get(repo)
            item, evidence_count = _project_summary(
                conn, repo, selected_day, selected_date,
                commit_count_hint=hint.get("commit_count") if hint else None,
                live_today_hint=hint.get("live_today") if hint else None,
                state_hint=hint.get("state") if hint else None,
                commits_hint=hint.get("commits") if hint else None,
            )
        except (OSError, ValueError):
            continue
        if selected_day and evidence_count == 0:
            continue
        projects.append(item)

    # Stable name order breaks ties; the second stable sort ranks real recent
    # evidence first and keeps never-observed known repos at the bottom.
    projects.sort(key=lambda item: (item["name"].casefold(), item["path"]))
    projects.sort(
        key=lambda item: _time_key(item.get("last_activity")), reverse=True
    )
    return {"date": selected_day, "projects": projects[:limit]}


def _timeline_item(
    *,
    at: Any,
    kind: str,
    title: Any,
    detail: Any = None,
    file_path: Any = None,
    status: Any = None,
    oid: Any = None,
) -> Dict[str, Any]:
    return {
        "at": _local_iso(at),
        "kind": str(kind),
        "title": str(title or ""),
        "detail": None if detail in (None, "") else str(detail),
        "file_path": None if file_path in (None, "") else str(file_path),
        "status": None if status in (None, "") else str(status),
        "oid": None if oid in (None, "") else str(oid),
    }


def _git_timeline(commits: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    timeline: List[Dict[str, Any]] = []
    verbs = {
        "A": "Created",
        "D": "Deleted",
        "M": "Modified",
        "R": "Renamed",
        "C": "Copied",
        "T": "Changed type of",
        "U": "Conflicted",
    }
    for commit in commits:
        count = len(commit.get("files") or [])
        timeline.append(_timeline_item(
            at=commit.get("occurred_at"),
            kind="git_commit",
            title=commit.get("subject") or "Git commit",
            detail=(
                "%d file%s: %d created, %d modified, %d deleted"
                % (
                    count,
                    "" if count == 1 else "s",
                    int(commit.get("created") or 0),
                    int(commit.get("modified") or 0),
                    int(commit.get("deleted") or 0),
                )
            ),
            oid=commit.get("id"),
        ))
        for change in commit.get("files") or []:
            status = str(change.get("status") or "")
            code = status[:1]
            path = str(change.get("path") or "")
            old_path = change.get("old_path")
            detail = commit.get("subject")
            if old_path:
                detail = "%s → %s · %s" % (
                    old_path, path, commit.get("subject") or "Git change"
                )
            timeline.append(_timeline_item(
                at=commit.get("occurred_at"),
                kind="git_file",
                title="%s %s" % (verbs.get(code, "Changed"), path),
                detail=detail,
                file_path=path,
                status=status,
                oid=commit.get("id"),
            ))
    return timeline


def _ai_timeline(
    conn: sqlite3.Connection,
    project: str,
    selected_day: Optional[str],
    limit: int,
) -> List[Dict[str, Any]]:
    if not _table_exists(conn, "ai_edits"):
        return []
    where = "project=?"
    params: List[Any] = [project]
    if selected_day:
        where += " AND substr(occurred_at,1,10)=?"
        params.append(selected_day)
    params.append(limit)
    try:
        rows = _rows(conn, """
            SELECT edit_uid, source, coverage, session_id, agent, tool,
                   file_path, change_kind, occurred_at, added, removed, summary
            FROM ai_edits WHERE %s
            ORDER BY occurred_at DESC, seq DESC LIMIT ?
        """ % where, params)
    except sqlite3.OperationalError:
        return []
    result = []
    for row in rows:
        file_path = row.get("file_path")
        title = row.get("summary") or "AI %s: %s" % (
            row.get("change_kind") or "edit",
            Path(str(file_path)).name if file_path else "project",
        )
        detail_parts = [
            str(value) for value in (row.get("source"), row.get("agent"), row.get("tool"))
            if value
        ]
        added, removed = int(row.get("added") or 0), int(row.get("removed") or 0)
        if added or removed:
            detail_parts.append("+%d/-%d" % (added, removed))
        result.append(_timeline_item(
            at=row.get("occurred_at"),
            kind="ai_edit",
            title=title,
            detail=" · ".join(detail_parts),
            file_path=file_path,
            status=row.get("change_kind"),
            oid=row.get("edit_uid"),
        ))
    return result


def _activity_timeline(
    conn: sqlite3.Connection,
    project: str,
    selected_day: Optional[str],
    limit: int,
) -> List[Dict[str, Any]]:
    if not _table_exists(conn, "activity_events"):
        return []
    where = "project_path=?"
    params: List[Any] = [project]
    if selected_day:
        where += " AND substr(occurred_at,1,10)=?"
        params.append(selected_day)
    params.append(limit)
    try:
        rows = _rows(conn, """
            SELECT event_uuid, source, event_type, occurred_at, app,
                   window_title, doc_path, payload
            FROM activity_events WHERE %s
            ORDER BY occurred_at DESC, id DESC LIMIT ?
        """ % where, params)
    except sqlite3.OperationalError:
        return []
    result = []
    for row in rows:
        event_type = str(row.get("event_type") or "activity")
        doc_path = row.get("doc_path")
        if event_type == "file_changed" and doc_path:
            title = "File changed: %s" % Path(str(doc_path)).name
        else:
            title = row.get("window_title") or event_type.replace("_", " ").title()
        detail_parts = [str(value) for value in (row.get("app"), row.get("source")) if value]
        try:
            payload = json.loads(row.get("payload") or "{}")
        except (TypeError, ValueError):
            payload = {}
        payload_summary = payload.get("summary") if isinstance(payload, dict) else None
        if payload_summary:
            detail_parts.append(str(payload_summary))
        result.append(_timeline_item(
            at=row.get("occurred_at"),
            kind="activity",
            title=title,
            detail=" · ".join(detail_parts),
            file_path=doc_path,
            status=event_type,
            oid=row.get("event_uuid"),
        ))
    return result


def _checkpoint_timeline(
    checkpoints: Sequence[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    result = []
    for row in checkpoints:
        detail = "%d files; +%d ~%d -%d" % (
            int(row.get("file_count") or 0),
            int(row.get("added_count") or 0),
            int(row.get("modified_count") or 0),
            int(row.get("deleted_count") or 0),
        )
        result.append(_timeline_item(
            at=row.get("started_at") or row.get("completed_at"),
            kind="checkpoint",
            title=row.get("reason") or "Recovery checkpoint",
            detail=detail,
            status="captured",
            oid=row.get("commit_oid") or row.get("checkpoint_id"),
        ))
    return result


def _task_timeline(
    conn: sqlite3.Connection,
    project: str,
    selected_day: Optional[str],
    tasks: Sequence[Dict[str, Any]],
    events: Sequence[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    by_id = {str(row.get("id")): row for row in tasks}
    missing = {str(event.get("task_id")) for event in events} - set(by_id)
    for task_id in missing:
        try:
            by_id[task_id] = _task_backend.get_task(
                conn, project, task_id, include_archived=True
            )
        except (_task_backend.TaskNotFoundError, sqlite3.OperationalError):
            pass
    result = []
    for event in events:
        event_type = str(event.get("event_type") or "updated")
        task = by_id.get(str(event.get("task_id"))) or {}
        title = "%s task: %s" % (
            event_type.replace("_", " ").title(),
            task.get("title") or event.get("task_id") or "Task",
        )
        from_lane, to_lane = event.get("from_lane"), event.get("to_lane")
        detail = None
        if from_lane and to_lane and from_lane != to_lane:
            detail = "%s → %s" % (from_lane, to_lane)
        elif to_lane:
            detail = str(to_lane)
        elif from_lane:
            detail = str(from_lane)
        result.append(_timeline_item(
            at=event.get("occurred_at"),
            kind="task",
            title=title,
            detail=detail,
            status=event_type,
            oid=event.get("event_uuid"),
        ))
    return result


def project_history(
    conn: sqlite3.Connection,
    project: Pathish,
    day: Optional[str] = None,
    limit: int = 300,
) -> Dict[str, Any]:
    """Merge a project's Git, AI, activity, recovery, and task history."""

    selected_day, selected_date = _selected_day(day)
    limit = _bounded_limit(limit, _MAX_TIMELINE)
    repo = _canonical_repo(project)
    state = _current_state(repo, include_tree=True)

    commits = _git_commits(repo, selected=selected_date, limit=limit)
    checkpoints = _checkpoint_rows(conn, str(repo), selected_day, limit)
    task_rows, task_events = _task_data(conn, str(repo), selected_day, limit)

    timeline: List[Dict[str, Any]] = []
    timeline.extend(_git_timeline(commits))
    timeline.extend(_ai_timeline(conn, str(repo), selected_day, limit))
    timeline.extend(_activity_timeline(conn, str(repo), selected_day, limit))
    timeline.extend(_checkpoint_timeline(checkpoints))
    timeline.extend(_task_timeline(
        conn, str(repo), selected_day, task_rows, task_events
    ))
    if (selected_date == date.today() and state["dirty"]
            and _worktree_observed_on_day(repo, selected_date)):
        observed_at = datetime.now().astimezone().isoformat(timespec="seconds")
        for change in state.get("status_changes") or []:
            path = str(change.get("path") or "")
            status = str(change.get("state") or "changed")
            timeline.append(_timeline_item(
                at=observed_at,
                kind="worktree_file",
                title="Currently %s: %s" % (status, path),
                detail="Uncommitted worktree state observed by LIST",
                file_path=path,
                status=str(change.get("code") or status),
            ))
    if selected_day:
        # Every producer is date-filtered independently; this final guard makes
        # malformed or offset-bearing evidence fail closed at the public edge.
        timeline = [
            item for item in timeline if item["at"].startswith(selected_day)
        ]

    # Retain the newest bounded window but return it chronologically for the
    # scrubber/timeline UI.  The secondary keys make equal-second events stable.
    timeline.sort(key=lambda item: (
        _time_key(item.get("at")), item["kind"], item.get("oid") or ""
    ))
    if len(timeline) > limit:
        timeline = timeline[-limit:]

    return {
        "date": selected_day,
        "project": {
            "path": str(repo),
            "name": repo.name,
            "branch": state["branch"],
            "head": state["head"],
            "dirty": state["dirty"],
        },
        "timeline": timeline,
        "checkpoints": checkpoints,
        "tasks": task_rows,
        "tree": state["tree"],
    }


__all__ = ["list_projects", "project_history"]
