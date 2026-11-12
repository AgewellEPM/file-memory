#!/usr/bin/env python3
from __future__ import annotations

"""AI build history — "Time Machine meets GitHub" for AI-driven file edits.

When an AI (Claude Code, kist, Perslis) works on a project it edits files. This
module reconstructs, per project and per file, EVERY change an AI made — the
tool used, the timestamp, the session, and the actual before/after diff — so the
work is reviewable as a GitHub-style change history and scrubbable as a
timeline.

Design is a pluggable ADAPTER layer over a normalized `ai_edits` row, because
the three agents record their work very differently and with very different
completeness. We never pretend a shallow source is complete:

- claude-code : COMPLETE. `~/.claude/projects/**/*.jsonl` records each Edit /
  Write / MultiEdit / NotebookEdit tool call with full inputs (exact diff).
- kist        : PARTIAL. `~/.kist/undo/stack.jsonl` is a rotating undo stack
  (path, op, timestamp, prior snapshot) — real but shallow; many kist edits run
  *through* Claude Code and are already captured there.
- perslis     : RECEIPTS ONLY. `~/.perslis/receipts/*` are build/artifact
  receipts, not source-file diffs (Perslis edits spec-not-source). Surfaced as
  build events, explicitly not file diffs.

Each row carries a `coverage` label so the UI can be honest about what it knows.

Ingestion is idempotent (stable `edit_uid`), so `scan` can run repeatedly (a
watcher, a LaunchAgent) without duplicating history.
"""

import difflib
import hashlib
import json
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator, Optional

# This file is the compatibility facade over the split modules:
#
# - ``file_memory_ai_history_sources``      constants, normalization, adapters
# - ``file_memory_ai_history_reconstruct``  point-in-time file reconstruction
#
# Importers keep using ``file_memory_ai_history`` unchanged: every leaf name is
# re-exported below.  Schema, reprojection, ingest/scan, the query API and the
# CLI edge stay here.
from file_memory_ai_history_sources import (
    COVERAGE,
    SOURCE_CLAUDE,
    SOURCE_KIST,
    SOURCE_PERSLIS,
    _EDIT_TOOLS,
    _TRUNCATION_MARKERS,
    _claude_edits_from_toolcall,
    _claude_projects_dir,
    _decode_claude_project_dir,
    _edit_row,
    _git_project_for_file,
    _iso_to_local_naive,
    _kist_project_of,
    _kist_undo_path,
    _norm_ts,
    _normalized_edit_project,
    _perslis_receipts_index,
    _project_name,
    _result_is_truncated,
    _result_text,
    _tool_result_failed,
    _uid,
    _unified,
    iter_claude_edits,
    iter_kist_edits,
    iter_perslis_edits,
)
from file_memory_ai_history_reconstruct import (
    _READ_LINE_PREFIX,
    _collect_file_events,
    _stage_edit,
    _strip_read_numbering,
    reconstruct_file,
)

# ---------------------------------------------------------------------------
# Schema
# ---------------------------------------------------------------------------

def ensure_ai_history_schema(conn: sqlite3.Connection) -> None:
    """Create the ai_edits table + indexes if absent. Safe to call repeatedly."""
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS ai_edits (
            edit_uid     TEXT PRIMARY KEY,   -- stable dedupe id
            source       TEXT NOT NULL,      -- claude-code | kist | perslis
            coverage     TEXT NOT NULL,      -- full | partial | receipts
            session_id   TEXT,               -- transcript / run / job id
            project      TEXT,               -- absolute project path when known
            project_name TEXT,               -- display name
            agent        TEXT,               -- model / agent label when known
            tool         TEXT,               -- Edit | Write | build | ...
            file_path    TEXT,               -- file the change targets
            change_kind  TEXT,               -- create | modify | overwrite | delete | build
            occurred_at  TEXT NOT NULL,      -- ISO8601
            before_text  TEXT,               -- prior content / fragment
            after_text   TEXT,               -- new content / fragment
            diff_text    TEXT,               -- unified diff
            added        INTEGER DEFAULT 0,  -- lines added
            removed      INTEGER DEFAULT 0,  -- lines removed
            summary      TEXT,               -- one-line human description
            seq          INTEGER DEFAULT 0   -- order within a session
        );
        CREATE INDEX IF NOT EXISTS idx_ai_edits_project ON ai_edits(project, occurred_at);
        CREATE INDEX IF NOT EXISTS idx_ai_edits_file ON ai_edits(file_path, occurred_at);
        CREATE INDEX IF NOT EXISTS idx_ai_edits_session ON ai_edits(session_id, seq);
        CREATE INDEX IF NOT EXISTS idx_ai_edits_time ON ai_edits(occurred_at);

        -- Per-transcript scan progress so repeated scans (the pane rescans on
        -- every open) skip unchanged files instead of reparsing all history.
        -- A file is unchanged iff BOTH its mtime and size match the last scan.
        CREATE TABLE IF NOT EXISTS ai_scan_state (
            path  TEXT PRIMARY KEY,   -- absolute transcript path
            mtime REAL NOT NULL,      -- st_mtime at last scan
            size  INTEGER NOT NULL    -- st_size at last scan
        );
        """
    )
    conn.commit()



def reproject_ai_history(conn: sqlite3.Connection) -> int:
    """Move broad transcript-cwd rows under the actual Git root of each file."""
    changed = 0
    rows = conn.execute(
        "SELECT DISTINCT file_path, project, project_name FROM ai_edits"
    ).fetchall()
    for row in rows:
        normalized, name = _normalized_edit_project(dict(row))
        if normalized == row["project"] and name == (row["project_name"] or ""):
            continue
        changed += conn.execute(
            "UPDATE ai_edits SET project=?, project_name=? WHERE file_path=?",
            (normalized, name, row["file_path"]),
        ).rowcount
    return changed



# ---------------------------------------------------------------------------
# Ingest (idempotent)
# ---------------------------------------------------------------------------

def _ingest_edit(conn: sqlite3.Connection, edit: dict) -> int:
    """INSERT OR IGNORE one normalized edit. Returns 1 if a new row was inserted,
    0 if it was a dedup no-op or the edit lacked the required keys."""
    if not (edit.get("occurred_at") and edit.get("file_path")):
        return 0
    project, project_name = _normalized_edit_project(edit)
    edit["project"] = project
    edit["project_name"] = project_name
    src = edit["source"]
    uid = _uid(src, edit.get("session_id"), edit.get("file_path"),
               edit.get("occurred_at"), edit.get("seq"),
               (edit.get("diff_text") or "")[:64])
    cur = conn.execute(
        """
        INSERT OR IGNORE INTO ai_edits(
            edit_uid, source, coverage, session_id, project, project_name,
            agent, tool, file_path, change_kind, occurred_at, before_text,
            after_text, diff_text, added, removed, summary, seq
        ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        """,
        (
            uid, src, edit["coverage"], edit.get("session_id"),
            edit.get("project"), edit.get("project_name"), edit.get("agent"),
            edit.get("tool"), edit["file_path"], edit.get("change_kind"),
            edit["occurred_at"], edit.get("before_text"), edit.get("after_text"),
            edit.get("diff_text"), int(edit.get("added") or 0),
            int(edit.get("removed") or 0), edit.get("summary"),
            int(edit.get("seq") or 0),
        ),
    )
    return 1 if cur.rowcount else 0


def _load_scan_state(conn: sqlite3.Connection) -> dict:
    """path -> (mtime, size) from the last scan."""
    rows = conn.execute("SELECT path, mtime, size FROM ai_scan_state").fetchall()
    return {r["path"]: (r["mtime"], r["size"]) for r in rows}


def _save_scan_state(conn: sqlite3.Connection, state: dict) -> None:
    """Persist the fresh path -> (mtime, size) map (upsert per path)."""
    for path, (mtime, size) in state.items():
        conn.execute(
            "INSERT OR REPLACE INTO ai_scan_state(path, mtime, size) VALUES(?,?,?)",
            (path, float(mtime), int(size)),
        )


def scan_ai_history(conn: sqlite3.Connection, *, sources: Optional[set] = None,
                    rebuild: bool = False) -> dict:
    """Ingest all adapters into ai_edits. Idempotent via a stable edit_uid.

    Incremental: the Claude adapter (by far the largest, reparsed on every pane
    open) skips transcripts whose mtime+size are unchanged since the last scan,
    tracked in ai_scan_state. Pass rebuild=True to ignore that state and reparse
    everything (used by `restore --rebuild`, which also clears the rows first).

    Returns per-source counts of newly inserted rows plus a top-level
    "scanned_files"/"skipped_files" count so callers can prove the second scan
    of unchanged history did no reparse work."""
    ensure_ai_history_schema(conn)
    inserted = {SOURCE_CLAUDE: 0, SOURCE_KIST: 0, SOURCE_PERSLIS: 0}

    # Claude adapter — state-aware incremental scan.
    claude_stats: dict = {}
    prior_state = None if rebuild else _load_scan_state(conn)
    if sources is None or SOURCE_CLAUDE in sources:
        for edit in iter_claude_edits(scan_state=prior_state, stats=claude_stats):
            inserted[SOURCE_CLAUDE] += _ingest_edit(conn, edit)
        _save_scan_state(conn, claude_stats.get("state", {}))

    # kist + perslis — small single-file sources, always fully scanned.
    for adapter, src_name in ((iter_kist_edits, SOURCE_KIST),
                              (iter_perslis_edits, SOURCE_PERSLIS)):
        if sources and src_name not in sources:
            continue
        for edit in adapter():
            inserted[edit["source"]] += _ingest_edit(conn, edit)

    reproject_ai_history(conn)
    conn.commit()
    inserted["scanned_files"] = claude_stats.get("scanned", 0)
    inserted["skipped_files"] = claude_stats.get("skipped", 0)
    return inserted


# ---------------------------------------------------------------------------
# Query API (feeds the CLI/JSON the Swift view consumes)
# ---------------------------------------------------------------------------

def history_projects(
    conn: sqlite3.Connection, limit: int = 100,
    day: Optional[str] = None,
) -> list:
    """Projects an AI has touched, most-recently-active first."""
    ensure_ai_history_schema(conn)
    where = "WHERE substr(occurred_at,1,10) = ?" if day else ""
    params: list = [day] if day else []
    params.append(max(1, int(limit)))
    rows = conn.execute(
        f"""
        SELECT COALESCE(NULLIF(project,''), project_name) AS project,
               project_name,
               COUNT(*) AS edits,
               COUNT(DISTINCT file_path) AS files,
               COUNT(DISTINCT session_id) AS sessions,
               GROUP_CONCAT(DISTINCT source) AS sources,
               MAX(occurred_at) AS last_edit,
               MIN(occurred_at) AS first_edit
        FROM ai_edits
        {where}
        GROUP BY COALESCE(NULLIF(project,''), project_name)
        ORDER BY last_edit DESC
        LIMIT ?
        """,
        tuple(params),
    ).fetchall()
    return [dict(r) for r in rows]


def history_files(
    conn: sqlite3.Connection, project: str, limit: int = 500,
    day: Optional[str] = None,
) -> list:
    """Files edited within a project, most-recently-changed first."""
    ensure_ai_history_schema(conn)
    where = "COALESCE(NULLIF(project,''), project_name) = ?"
    params: list = [project]
    if day:
        where += " AND substr(occurred_at,1,10) = ?"
        params.append(day)
    params.append(max(1, int(limit)))
    rows = conn.execute(
        f"""
        SELECT file_path,
               COUNT(*) AS changes,
               SUM(added) AS added,
               SUM(removed) AS removed,
               GROUP_CONCAT(DISTINCT source) AS sources,
               MAX(occurred_at) AS last_edit
        FROM ai_edits
        WHERE {where}
        GROUP BY file_path
        ORDER BY last_edit DESC
        LIMIT ?
        """,
        tuple(params),
    ).fetchall()
    return [dict(r) for r in rows]


def file_timeline(
    conn: sqlite3.Connection, file_path: str, limit: int = 500,
    day: Optional[str] = None,
) -> list:
    """Every change to one file, oldest-first — the GitHub-style change log."""
    ensure_ai_history_schema(conn)
    where = "file_path = ?"
    params: list = [file_path]
    if day:
        where += " AND substr(occurred_at,1,10) = ?"
        params.append(day)
    params.append(max(1, int(limit)))
    rows = conn.execute(
        f"""
        SELECT source, coverage, session_id, agent, tool, change_kind,
               occurred_at, added, removed, summary, diff_text
        FROM ai_edits
        WHERE {where}
        ORDER BY occurred_at ASC, seq ASC
        LIMIT ?
        """,
        tuple(params),
    ).fetchall()
    return [dict(r) for r in rows]


def project_timeline(conn: sqlite3.Connection, project: str, limit: int = 1000,
                     hour: Optional[str] = None,
                     day: Optional[str] = None) -> list:
    """Chronological edit stream for a project — the Time-Machine scrub feed.

    `hour` (a 13-char "YYYY-MM-DDTHH" prefix) drills into one hour of the day so
    the timeline is filtered to exactly what the AI did in that window."""
    ensure_ai_history_schema(conn)
    where = "COALESCE(NULLIF(project,''), project_name) = ?"
    params: list = [project]
    if day:
        where += " AND substr(occurred_at,1,10) = ?"
        params.append(day)
    if hour:
        where += " AND substr(occurred_at,1,13) = ?"
        params.append(hour[:13])
    params.append(max(1, int(limit)))
    rows = conn.execute(
        f"""
        SELECT source, coverage, session_id, agent, tool, file_path,
               change_kind, occurred_at, added, removed, summary, diff_text
        FROM ai_edits
        WHERE {where}
        ORDER BY occurred_at ASC, seq ASC
        LIMIT ?
        """,
        tuple(params),
    ).fetchall()
    return [dict(r) for r in rows]


def history_buckets(conn: sqlite3.Connection, project: Optional[str] = None,
                    granularity: str = "hour", limit: int = 500,
                    day: Optional[str] = None) -> list:
    """Activity binned by time-of-day — the drill-down index.

    granularity: "hour" (YYYY-MM-DDTHH) or "day" (YYYY-MM-DD). Each bucket
    reports edit/file counts and +/- so you can see, at a glance, which hours
    the AI was busiest, then click in for the second-by-second timeline."""
    ensure_ai_history_schema(conn)
    width = 13 if granularity == "hour" else 10
    clauses: list = []
    params: list = [width]
    if project:
        clauses.append("COALESCE(NULLIF(project,''), project_name) = ?")
        params.append(project)
    if day:
        clauses.append("substr(occurred_at,1,10) = ?")
        params.append(day)
    where = "WHERE " + " AND ".join(clauses) if clauses else ""
    params.append(max(1, int(limit)))
    rows = conn.execute(
        f"""
        SELECT substr(occurred_at,1,?) AS bucket,
               COUNT(*) AS edits,
               COUNT(DISTINCT file_path) AS files,
               SUM(added) AS added,
               SUM(removed) AS removed,
               GROUP_CONCAT(DISTINCT source) AS sources
        FROM ai_edits
        {where}
        GROUP BY bucket
        ORDER BY bucket DESC
        LIMIT ?
        """,
        tuple(params),
    ).fetchall()
    return [dict(r) for r in rows]



# ---------------------------------------------------------------------------
# CLI edge
# ---------------------------------------------------------------------------

def cmd_ai_history(args) -> None:
    """`ai-history <action>` — scan and query the AI build history."""
    from file_memory_storage import ensure_db

    conn = ensure_db()
    ensure_ai_history_schema(conn)
    action = getattr(args, "action", "scan")
    as_json = getattr(args, "json", False)

    def emit(payload) -> None:
        if as_json:
            print(json.dumps(payload, ensure_ascii=False))
        else:
            print(json.dumps(payload, ensure_ascii=False, indent=2))

    if action == "scan":
        rebuild = bool(getattr(args, "rebuild", False))
        if rebuild:
            # Full rebuild: drop rows AND the per-transcript scan state so every
            # transcript is reparsed from scratch.
            conn.execute("DELETE FROM ai_edits")
            conn.execute("DELETE FROM ai_scan_state")
            conn.commit()
        counts = scan_ai_history(conn, rebuild=rebuild)
        # Row inserts only — the *_files entries are scan telemetry, not edits.
        inserted_by_source = {k: v for k, v in counts.items()
                              if k in (SOURCE_CLAUDE, SOURCE_KIST, SOURCE_PERSLIS)}
        total = sum(inserted_by_source.values())
        if as_json:
            emit({"inserted": inserted_by_source, "total": total,
                  "scanned_files": counts.get("scanned_files", 0),
                  "skipped_files": counts.get("skipped_files", 0)})
        else:
            print(f"Ingested {total} AI edits: "
                  + ", ".join(f"{k}={v}" for k, v in inserted_by_source.items()))
    elif action == "projects":
        emit(history_projects(
            conn, limit=(getattr(args, "limit", 0) or 100),
            day=(getattr(args, "date", "") or None),
        ))
    elif action == "files":
        emit(history_files(
            conn, args.target, limit=(getattr(args, "limit", 0) or 500),
            day=(getattr(args, "date", "") or None),
        ))
    elif action == "file":
        emit(file_timeline(
            conn, args.target, limit=(getattr(args, "limit", 0) or 500),
            day=(getattr(args, "date", "") or None),
        ))
    elif action == "timeline":
        emit(project_timeline(conn, args.target,
                              limit=(getattr(args, "limit", 0) or 1000),
                              hour=(getattr(args, "hour", "") or None),
                              day=(getattr(args, "date", "") or None)))
    elif action == "buckets":
        emit(history_buckets(conn, project=(args.target or None),
                             granularity=(getattr(args, "granularity", "hour") or "hour"),
                             limit=(getattr(args, "limit", 0) or 500),
                             day=(getattr(args, "date", "") or None)))
    elif action == "restore":
        result = reconstruct_file(args.target, at=(getattr(args, "at", "") or None))
        do_write = getattr(args, "write", False)
        force = getattr(args, "force", False)
        if do_write and result.get("content") is not None:
            # Refuse to overwrite from a possibly-truncated Read base unless the
            # caller explicitly forces it — otherwise 'restore --write' could
            # replace a large file with only its captured prefix.
            if result.get("base_truncated") and not force:
                result["written"] = {
                    "ok": False,
                    "error": "refused: reconstruction base is a truncated Read "
                             "(prefix only); pass --force to overwrite anyway.",
                    "backup": None,
                }
            else:
                result["written"] = _restore_to_disk(args.target, result["content"])
        if as_json:
            emit(result)
        else:
            _print_restore(result, do_write)
    else:
        raise ValueError(f"unknown ai-history action: {action}")


def _restore_to_disk(file_path: str, content: str) -> dict:
    """Write reconstructed content back, backing up the current file first.
    Destructive but reversible — the prior content is always saved to a .bak."""
    from file_memory_config import iso_now

    target = Path(file_path)
    backup = None
    try:
        if target.exists():
            stamp = iso_now().replace(":", "").replace("-", "")[:15]
            backup = target.with_suffix(target.suffix + f".list-bak-{stamp}")
            backup.write_text(target.read_text(encoding="utf-8", errors="ignore"),
                              encoding="utf-8")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        return {"ok": True, "backup": str(backup) if backup else None}
    except OSError as exc:
        return {"ok": False, "error": str(exc), "backup": str(backup) if backup else None}


def _print_restore(result: dict, wrote: bool) -> None:
    conf = result.get("confidence")
    if result.get("content") is None:
        print(f"Cannot reconstruct: {'; '.join(result.get('warnings') or ['unknown'])}")
        return
    print(f"Reconstructed {result['file_path']}")
    print(f"  as of: {result.get('at')}  ·  base: {str(result.get('base_at'))[:19]}")
    print(f"  edits applied: {result.get('applied')}  skipped: {result.get('skipped')}  "
          f"·  confidence: {conf}  ·  {result.get('line_count')} lines")
    for w in result.get("warnings") or []:
        print(f"  ! {w}")
    if wrote:
        written = result.get("written") or {}
        if written.get("ok"):
            print(f"  ✓ written to disk (backup: {written.get('backup')})")
        else:
            print(f"  ✗ write failed: {written.get('error')}")
    else:
        print("  (view only — pass --write to restore to disk, backing up current first)")
