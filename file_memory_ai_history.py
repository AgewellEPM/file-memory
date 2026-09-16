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

# ---------------------------------------------------------------------------
# Sources & coverage
# ---------------------------------------------------------------------------

SOURCE_CLAUDE = "claude-code"
SOURCE_KIST = "kist"
SOURCE_PERSLIS = "perslis"

# Honest per-source completeness, shown in the UI so a shallow source is never
# read as a full history.
COVERAGE = {
    SOURCE_CLAUDE: "full",       # exact before/after for every edit
    SOURCE_KIST: "partial",      # rotating undo stack; prior-snapshot only
    SOURCE_PERSLIS: "receipts",  # build/artifact events, not source diffs
}

_EDIT_TOOLS = {"Edit", "Write", "MultiEdit", "NotebookEdit"}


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


# ---------------------------------------------------------------------------
# Diff helpers
# ---------------------------------------------------------------------------

def _unified(before: str, after: str, path: str) -> tuple[str, int, int]:
    """Unified diff of two texts plus (added, removed) line counts."""
    before = before or ""
    after = after or ""
    b_lines = before.splitlines(keepends=True)
    a_lines = after.splitlines(keepends=True)
    name = Path(path).name if path else "file"
    diff_lines = list(difflib.unified_diff(
        b_lines, a_lines, fromfile=f"a/{name}", tofile=f"b/{name}", lineterm=""))
    added = sum(1 for ln in diff_lines
                if ln.startswith("+") and not ln.startswith("+++"))
    removed = sum(1 for ln in diff_lines
                  if ln.startswith("-") and not ln.startswith("---"))
    return "\n".join(diff_lines), added, removed


def _uid(*parts) -> str:
    return hashlib.sha256("\x1f".join(str(p) for p in parts).encode("utf-8")).hexdigest()[:24]


def _norm_ts(value) -> str:
    """Normalize a timestamp to LOCAL-NAIVE ISO8601 so heterogeneous sources
    (kist epoch, Claude UTC "…Z", already-local ISO) sort/bucket/compare together.

    - epoch seconds (int/float/numeric str) -> local naive (datetime.fromtimestamp)
    - ISO strings carrying a UTC offset / trailing Z -> converted to local naive
    - already-naive ISO strings -> returned unchanged
    Keeping every source on ONE clock is required: a mixed tz makes the lexical
    sort, the substr() hour buckets, and the --at comparisons all wrong."""
    if value is None:
        return ""
    if isinstance(value, (int, float)):
        try:
            return datetime.fromtimestamp(float(value)).isoformat()
        except (OverflowError, OSError, ValueError):
            return ""
    text = str(value).strip()
    if not text:
        return ""
    # Bare epoch seconds serialized as a string (e.g. "1783886724.15").
    try:
        return datetime.fromtimestamp(float(text)).isoformat()
    except (ValueError, OverflowError, OSError):
        pass
    # ISO string — if it carries a UTC "Z" or an explicit offset, re-base it onto
    # the local clock (naive) so it lines up with the epoch-derived timestamps.
    return _iso_to_local_naive(text)


def _iso_to_local_naive(text: str) -> str:
    """Convert an ISO8601 string that may carry a trailing 'Z' or a numeric UTC
    offset into a LOCAL-NAIVE ISO string. A naive input (no tz) is returned
    unchanged — it is already assumed to be on the local clock (matching how
    datetime.fromtimestamp renders epochs). This is what aligns Claude's
    "2026-08-22T10:00:00Z" (UTC) with kist's local-naive epoch output."""
    if not text:
        return ""
    candidate = text
    # datetime.fromisoformat on 3.9 does not accept a trailing 'Z'; normalize it
    # to the explicit "+00:00" UTC offset it does understand.
    if candidate.endswith("Z") or candidate.endswith("z"):
        candidate = candidate[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(candidate)
    except ValueError:
        return text  # not parseable as ISO — leave it as-is (honest, no guessing)
    if dt.tzinfo is None:
        return text  # already naive/local — keep byte-identical to the source
    # Aware -> convert to the local zone, then drop tzinfo to get local naive.
    return dt.astimezone().replace(tzinfo=None).isoformat()


def _project_name(project: str) -> str:
    return Path(project).name if project else ""


def _git_project_for_file(file_path: str) -> Optional[str]:
    """Nearest Git/worktree root for a file, excluding root and the user home."""
    if not file_path:
        return None
    candidate = Path(file_path).expanduser()
    # Some adapters report a logical artifact label in ``file_path`` (for
    # example a Perslis build receipt whose target is "Diablo II").  Resolving
    # that label against LIST's own cwd would falsely attribute the event to
    # the file_memory repository.  Only filesystem-absolute evidence is safe
    # to re-root without an explicit project base.
    if not candidate.is_absolute():
        return None
    current = candidate if candidate.is_dir() else candidate.parent
    try:
        home = Path.home().resolve()
    except OSError:
        home = Path.home()
    for parent in (current, *current.parents):
        if not (parent / ".git").exists():
            continue
        try:
            resolved = parent.resolve()
        except OSError:
            resolved = parent
        if resolved not in {Path("/"), home}:
            return str(resolved)
    return None


def _normalized_edit_project(edit: dict) -> tuple[Optional[str], str]:
    rooted = _git_project_for_file(str(edit.get("file_path") or ""))
    if rooted:
        return rooted, Path(rooted).name
    project = str(edit.get("project") or "")
    try:
        broad = Path(project).expanduser().resolve() in {Path("/"), Path.home().resolve()}
    except OSError:
        broad = project in {"/", str(Path.home())}
    if broad:
        return None, "Unscoped AI edits"
    return (project or None), str(edit.get("project_name") or _project_name(project))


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
# Adapter: Claude Code  (COMPLETE)
# ---------------------------------------------------------------------------

def _claude_projects_dir() -> Path:
    return Path.home() / ".claude" / "projects"


def _decode_claude_project_dir(dir_name: str) -> str:
    """Claude encodes a project path as its slug (dashes for slashes). Recover a
    best-effort absolute path; falls back to the slug when ambiguous.

    NOTE: this decode is LOSSY (a real dash in a dir name is indistinguishable
    from a path separator), so callers should prefer a transcript record's
    top-level "cwd" and use this only as a fallback."""
    if not dir_name.startswith("-"):
        return dir_name
    return "/" + dir_name[1:].replace("-", "/")


# Markers Claude appends when a tool result was truncated for size/line caps.
# A Read that hit the ~2000-line / size cap is NOT a whole-file snapshot; using
# it as a reconstruction base would let 'restore --write' overwrite a large file
# with only its prefix.
_TRUNCATION_MARKERS = (
    "results truncated",
    "output truncated",
    "truncated because",
    "file content truncated",
    "(truncated)",
    "has been truncated",
    "showing only",
)


def _tool_result_failed(block: dict) -> bool:
    """True when a tool_result indicates the tool did NOT successfully run — an
    explicit is_error flag, or content that reads as a denial/failure. A denied
    or errored Edit/Write must never be recorded as an applied edit."""
    if not isinstance(block, dict):
        return True
    if block.get("is_error"):
        return True
    text = _result_text(block).strip().lower()
    if not text:
        return False
    # Common denial / failure phrasings emitted in place of a tool result.
    for needle in ("user rejected", "user doesn't want", "operation was aborted",
                   "operation was cancelled", "tool use was rejected",
                   "the user chose not to", "permission denied for this edit"):
        if needle in text:
            return True
    return False


def _result_is_truncated(block: dict) -> bool:
    """True when a Read tool_result carries a truncation marker (the content is
    only a prefix of the real file)."""
    text = _result_text(block).lower()
    if not text:
        return False
    return any(marker in text for marker in _TRUNCATION_MARKERS)


def iter_claude_edits(scan_state: Optional[dict] = None,
                      stats: Optional[dict] = None) -> Iterator[dict]:
    """Yield normalized Claude Code edits from every transcript.

    Incremental scan: when `scan_state` is given (path -> (mtime, size) from the
    last scan), a transcript whose mtime AND size are unchanged is SKIPPED
    without being reparsed. `stats`, when given, is populated in place with:
      - "scanned": count of transcripts actually reparsed,
      - "skipped": count skipped as unchanged,
      - "state":   the fresh path -> (mtime, size) map to persist.
    Passing neither preserves the original behavior (reparse everything)."""
    root = _claude_projects_dir()
    if not root.exists():
        return
    if stats is not None:
        stats.setdefault("scanned", 0)
        stats.setdefault("skipped", 0)
        stats.setdefault("state", {})
    for jsonl in sorted(root.glob("*/*.jsonl")):
        try:
            st = jsonl.stat()
            fingerprint = (st.st_mtime, st.st_size)
        except OSError:
            continue
        if scan_state is not None and scan_state.get(str(jsonl)) == fingerprint:
            # Unchanged since last scan — skip the reparse entirely.
            if stats is not None:
                stats["skipped"] += 1
                stats["state"][str(jsonl)] = fingerprint
            continue
        if stats is not None:
            stats["scanned"] += 1
            stats["state"][str(jsonl)] = fingerprint
        session_id = jsonl.stem
        # Slug decode is lossy (dashes-for-slashes cannot be reversed for
        # hyphenated/underscored dirs); the transcript's own "cwd" is the real
        # absolute path. Prefer it (set below from the first record that has it),
        # falling back to the slug only when no record carries a cwd.
        slug_project = _decode_claude_project_dir(jsonl.parent.name)
        project = slug_project
        project_locked = False  # True once we've adopted a transcript cwd
        seq = 0
        # An Edit/Write/MultiEdit tool_use is only a REAL applied edit if its
        # matching tool_result (same tool_use_id, in a LATER message) did not
        # error. Buffer emitted edits by id; flush on a clean result, drop on an
        # error result, and drop anything still pending at end-of-transcript
        # (no result == not applied — a denied/aborted call).
        pending: dict = {}  # tool_use_id -> list[edit dict ready to yield]
        try:
            with open(jsonl, "r", encoding="utf-8", errors="ignore") as handle:
                for line in handle:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        obj = json.loads(line)
                    except ValueError:
                        continue
                    # Adopt the transcript's real working directory as the project
                    # path the first time we see it (top-level "cwd" key).
                    if not project_locked:
                        cwd = obj.get("cwd")
                        if isinstance(cwd, str) and cwd:
                            project = cwd
                            project_locked = True
                    ts = _iso_to_local_naive(obj.get("timestamp") or "")
                    agent = ""
                    msg = obj.get("message")
                    content = msg.get("content") if isinstance(msg, dict) else None
                    if isinstance(msg, dict):
                        agent = msg.get("model") or ""
                    if not isinstance(content, list):
                        continue
                    for block in content:
                        if not isinstance(block, dict):
                            continue
                        btype = block.get("type")
                        if btype == "tool_use":
                            tool = block.get("name") or ""
                            if tool not in _EDIT_TOOLS:
                                continue
                            tid = block.get("id")
                            staged = []
                            for edit in _claude_edits_from_toolcall(
                                    tool, block.get("input") or {}):
                                seq += 1
                                edit.update({
                                    "source": SOURCE_CLAUDE,
                                    "coverage": COVERAGE[SOURCE_CLAUDE],
                                    "session_id": session_id,
                                    "project": project,
                                    "project_name": _project_name(project),
                                    "agent": agent,
                                    "occurred_at": ts,
                                    "seq": seq,
                                })
                                staged.append(edit)
                            if tid is None:
                                # No id to correlate a result against — emit as
                                # before (can't prove it was denied).
                                for edit in staged:
                                    yield edit
                            elif staged:
                                pending[tid] = staged
                        elif btype == "tool_result":
                            tid = block.get("tool_use_id")
                            staged = pending.pop(tid, None)
                            if staged and not _tool_result_failed(block):
                                for edit in staged:
                                    yield edit
                            # errored (or unknown) result -> drop the staged edits
        except OSError:
            continue
        # Any tool_use with no result by end-of-transcript never applied.


def _claude_edits_from_toolcall(tool: str, inp: dict) -> Iterator[dict]:
    """Expand one tool call into one-or-more normalized edits (MultiEdit fans
    out to one row per sub-edit for a granular per-change history)."""
    path = inp.get("file_path") or inp.get("notebook_path") or ""
    if tool == "Write":
        after = inp.get("content") or ""
        diff, added, removed = _unified("", after, path)
        yield _edit_row(tool, path, "create", "", after, diff, added, removed,
                        f"Wrote {Path(path).name}")
    elif tool == "Edit":
        before = inp.get("old_string") or ""
        after = inp.get("new_string") or ""
        diff, added, removed = _unified(before, after, path)
        yield _edit_row(tool, path, "modify", before, after, diff, added, removed,
                        f"Edited {Path(path).name}")
    elif tool == "NotebookEdit":
        after = inp.get("new_source") or ""
        diff, added, removed = _unified("", after, path)
        yield _edit_row(tool, path, "modify", "", after, diff, added, removed,
                        f"Edited cell in {Path(path).name}")
    elif tool == "MultiEdit":
        for sub in inp.get("edits") or []:
            if not isinstance(sub, dict):
                continue
            before = sub.get("old_string") or ""
            after = sub.get("new_string") or ""
            diff, added, removed = _unified(before, after, path)
            yield _edit_row("Edit", path, "modify", before, after, diff, added,
                            removed, f"Edited {Path(path).name}")


def _edit_row(tool, path, kind, before, after, diff, added, removed, summary) -> dict:
    return {
        "tool": tool, "file_path": path, "change_kind": kind,
        "before_text": before, "after_text": after, "diff_text": diff,
        "added": added, "removed": removed, "summary": summary,
    }


# ---------------------------------------------------------------------------
# Adapter: kist  (PARTIAL — rotating undo stack)
# ---------------------------------------------------------------------------

def _kist_undo_path() -> Path:
    return Path.home() / ".kist" / "undo" / "stack.jsonl"


def iter_kist_edits() -> Iterator[dict]:
    path = _kist_undo_path()
    if not path.exists():
        return
    try:
        with open(path, "r", encoding="utf-8", errors="ignore") as handle:
            for line in handle:
                line = line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except ValueError:
                    continue
                file_path = obj.get("path") or ""
                op = obj.get("op") or "overwrite"
                # The undo stack stores the PRIOR snapshot (what to restore to);
                # we don't have the resulting content, so treat it as before-only
                # evidence that a change happened. Honest: no synthetic "after".
                before = obj.get("snapshot") or ""
                kind = "create" if not obj.get("priorExisted", True) else (
                    "delete" if op == "delete" else "overwrite")
                diff, added, removed = _unified(before, "", file_path)
                yield {
                    "source": SOURCE_KIST,
                    "coverage": COVERAGE[SOURCE_KIST],
                    "session_id": str(obj.get("batch") or ""),
                    "project": "",
                    "project_name": _kist_project_of(file_path),
                    "agent": obj.get("tool") or "kist",
                    "tool": obj.get("tool") or "kist",
                    "file_path": file_path,
                    "change_kind": kind,
                    "occurred_at": _norm_ts(obj.get("at")),
                    "before_text": before,
                    "after_text": "",
                    "diff_text": diff,
                    "added": added,
                    "removed": removed,
                    "summary": f"kist {op} {Path(file_path).name}",
                    "seq": int(obj.get("seq") or 0),
                }
    except OSError:
        return


def _kist_project_of(file_path: str) -> str:
    parts = Path(file_path).parts
    for anchor in ("kist-loops", "kist-consolidation", "kist"):
        if anchor in parts:
            return anchor
    return Path(file_path).parent.name if file_path else "kist"


# ---------------------------------------------------------------------------
# Adapter: Perslis  (RECEIPTS ONLY — build events, not source diffs)
# ---------------------------------------------------------------------------

def _perslis_receipts_index() -> Path:
    return Path.home() / ".perslis" / "receipts" / "index.jsonl"


def iter_perslis_edits() -> Iterator[dict]:
    path = _perslis_receipts_index()
    if not path.exists():
        return
    try:
        with open(path, "r", encoding="utf-8", errors="ignore") as handle:
            seq = 0
            for line in handle:
                line = line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except ValueError:
                    continue
                seq += 1
                # Perslis receipts are legacy build/ingest events (app, toolchain,
                # sha256), not source diffs — surfaced honestly as build events.
                target = (obj.get("app") or obj.get("artifact") or obj.get("target")
                          or obj.get("path") or obj.get("id") or "")
                toolchain = obj.get("toolchain") or ""
                sha = (obj.get("sha256") or "")[:12]
                detail = f" [{toolchain}]" if toolchain else ""
                yield {
                    "source": SOURCE_PERSLIS,
                    "coverage": COVERAGE[SOURCE_PERSLIS],
                    "session_id": sha or str(obj.get("job") or ""),
                    "project": "",
                    "project_name": "Perslis",
                    "agent": "perslis",
                    "tool": "build",
                    "file_path": str(target),
                    "change_kind": "build",
                    "occurred_at": _norm_ts(obj.get("at") or obj.get("timestamp")),
                    "before_text": "",
                    "after_text": "",
                    "diff_text": "",
                    "added": 0,
                    "removed": 0,
                    "summary": f"Perslis build: {target}{detail}"[:180],
                    "seq": seq,
                }
    except OSError:
        return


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
# Point-in-time reconstruction (the "Time Machine restore")
# ---------------------------------------------------------------------------
#
# Reconstruct the exact content of a file as it was at any past instant, from
# the Claude Code transcripts. Done ON DEMAND for one file (not bulk-stored —
# persisting every Read's full content would bloat the catalog enormously). The
# method: gather this file's Write snapshots (authoritative full content), Read
# snapshots (the file as Claude saw it — a free base for pre-existing files),
# and Edit fragments; take the latest snapshot at/before T as the base, then
# replay the fragment edits after it. Honest: reports 'exact' only when nothing
# drifted, and never invents content it can't derive.

_READ_LINE_PREFIX = re.compile(r"^\s*\d+[\t→]")  # "123\t…" or "123→…"


def _strip_read_numbering(text: str) -> str:
    """Recover raw file content from a cat -n style Read tool result."""
    out = []
    for line in text.split("\n"):
        out.append(_READ_LINE_PREFIX.sub("", line, count=1))
    return "\n".join(out)


def _stage_edit(events: list, pending_edits: dict, tid, event) -> None:
    """Buffer an Edit/Write/MultiEdit-derived event under its tool_use_id so it
    is only committed once a clean (non-error) tool_result arrives. A tool_use
    with NO id can't be correlated to a result, so it's committed immediately
    (we can't prove it was denied)."""
    if tid is None:
        events.append(event)
    else:
        pending_edits.setdefault(tid, []).append(event)


def _collect_file_events(file_path: str) -> list:
    """Every Write/Read/Edit event for one file across all Claude transcripts,
    time-ordered.

    Events are 4-tuples: (ts, kind, payload, meta). `kind` is "snapshot" (a
    whole-file base) or "edit" (an old->new fragment). `meta` carries origin
    flags — notably meta["truncated"] on a Read snapshot whose result hit the
    Read output cap (so it is only a PREFIX of the file, unsafe to restore from).

    Two correlations by tool_use_id (results live in a LATER message):
    - Read results are matched to their Read call so we can strip the cat -n
      numbering AND detect a truncation marker.
    - Edit/Write/MultiEdit tool_uses are only committed once a NON-error result
      arrives; a denied/errored call (or one with no result at all) never
      applied, so it must not corrupt the reconstruction."""
    root = _claude_projects_dir()
    events: list = []
    if not root.exists():
        return events
    for jsonl in root.glob("*/*.jsonl"):
        # tool_use_id -> is_full_read (bool): a Read of our file, full or partial.
        pending_reads: dict = {}
        # tool_use_id -> list[event tuple] staged, awaiting a clean result.
        pending_edits: dict = {}
        try:
            with open(jsonl, "r", encoding="utf-8", errors="ignore") as handle:
                for line in handle:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        obj = json.loads(line)
                    except ValueError:
                        continue
                    ts = _iso_to_local_naive(obj.get("timestamp") or "")
                    msg = obj.get("message")
                    content = msg.get("content") if isinstance(msg, dict) else None
                    if not isinstance(content, list):
                        continue
                    for block in content:
                        if not isinstance(block, dict):
                            continue
                        btype = block.get("type")
                        if btype == "tool_use":
                            name = block.get("name") or ""
                            inp = block.get("input") or {}
                            tid = block.get("id")
                            if (inp.get("file_path") or inp.get("notebook_path")) != file_path \
                                    and name != "Read":
                                continue
                            if name == "Read" and inp.get("file_path") == file_path:
                                # Only a FULL read (no offset/limit) is a candidate
                                # whole-file snapshot; a partial read would anchor
                                # reconstruction on a truncated base. Even a full
                                # read may be truncated — checked on the result.
                                pending_reads[tid] = not (
                                    inp.get("offset") or inp.get("limit"))
                            elif name == "Write" and inp.get("file_path") == file_path:
                                _stage_edit(events, pending_edits, tid,
                                            (ts, "snapshot", inp.get("content") or "", {}))
                            elif name == "Edit" and inp.get("file_path") == file_path:
                                _stage_edit(events, pending_edits, tid,
                                            (ts, "edit", (inp.get("old_string") or "",
                                             inp.get("new_string") or "",
                                             bool(inp.get("replace_all"))), {}))
                            elif name == "MultiEdit" and inp.get("file_path") == file_path:
                                for sub in inp.get("edits") or []:
                                    if isinstance(sub, dict):
                                        _stage_edit(events, pending_edits, tid,
                                                    (ts, "edit", (sub.get("old_string") or "",
                                                     sub.get("new_string") or "",
                                                     bool(sub.get("replace_all"))), {}))
                        elif btype == "tool_result":
                            tid = block.get("tool_use_id")
                            if tid in pending_reads:
                                is_full = pending_reads.pop(tid)
                                if is_full:
                                    events.append((
                                        ts, "snapshot",
                                        _strip_read_numbering(_result_text(block)),
                                        {"origin": "read",
                                         "truncated": _result_is_truncated(block)}))
                            elif tid in pending_edits:
                                staged = pending_edits.pop(tid)
                                if not _tool_result_failed(block):
                                    events.extend(staged)
                                # errored/denied result -> drop the staged edits
        except OSError:
            continue
    events.sort(key=lambda e: e[0])
    return events


def _result_text(block: dict) -> str:
    rc = block.get("content")
    if isinstance(rc, str):
        return rc
    if isinstance(rc, list):
        return "\n".join(b.get("text", "") for b in rc if isinstance(b, dict))
    return ""


def reconstruct_file(file_path: str, at: Optional[str] = None) -> dict:
    """Reconstruct `file_path` as it was at instant `at` (ISO; default = latest).

    Returns a dict with the reconstructed `content` (or None) and honest
    metadata: base_origin, base_at, applied/skipped edit counts, confidence
    ('exact' | 'approximate' | 'unavailable'), and warnings for any edit whose
    old_string no longer matched (a drift point)."""
    events = _collect_file_events(file_path)
    # Event timestamps are local-naive (see _iso_to_local_naive); normalize the
    # caller's --at the same way so a UTC "…Z" query and a local --at both line
    # up with the stored timeline instead of comparing across time zones.
    at_cmp = _iso_to_local_naive(at) if at else None
    if at_cmp:
        events = [e for e in events if e[0] and e[0] <= at_cmp]
    if not events:
        return {"file_path": file_path, "at": at, "content": None,
                "confidence": "unavailable",
                "warnings": ["No Claude Code Write/Read/Edit history for this file"
                             + (" at or before that time." if at else ".")]}

    # Latest full snapshot at/before T is the base; edits after it replay.
    base_idx = None
    for i, event in enumerate(events):
        if event[1] == "snapshot":
            base_idx = i
    if base_idx is None:
        return {"file_path": file_path, "at": at, "content": None,
                "confidence": "unavailable", "applied": 0,
                "warnings": ["Only fragment edits are recorded (no full Write/Read "
                             "snapshot to anchor on), so exact content can't be "
                             "reconstructed for this file."]}

    base_ts, _kind, base_content, base_meta = events[base_idx]
    # A Write snapshot is authoritative/exact. A Read snapshot that hit the Read
    # output cap is only a PREFIX of the file — restoring from it would truncate
    # a large file to its head. Mark it and refuse a non-forced --write.
    base_truncated = bool(base_meta.get("truncated"))
    content = base_content
    applied = skipped = 0
    warnings: list = []
    if base_truncated:
        warnings.append("Reconstruction base is a Read whose output was TRUNCATED "
                        "(only the file's prefix was captured); the reconstruction "
                        "is approximate and 'restore --write' is refused unless "
                        "forced (--force) to avoid overwriting a large file with "
                        "only its head.")
    for event in events[base_idx + 1:]:
        ts, kind, payload = event[0], event[1], event[2]
        if kind != "edit":
            continue
        old, new, replace_all = payload
        if old and old in content:
            content = content.replace(old, new) if replace_all else content.replace(old, new, 1)
            applied += 1
        elif old == "" and new:
            content = content + new
            applied += 1
        else:
            skipped += 1
            warnings.append(f"Edit at {ts[:19]} could not be applied (text not found — "
                            "history diverged here); reconstruction is approximate.")

    # Honest cross-check: does the reconstruction equal what's on disk now? This
    # is only meaningful when reconstructing the LATEST state (at is None). For a
    # PAST state (--at given) differing from the current file is EXPECTED, so we
    # skip the check and its warning rather than falsely disparage a valid
    # historical reconstruction.
    matches_disk = None
    if at is None and content is not None:
        try:
            target = Path(file_path)
            if target.exists():
                matches_disk = (content == target.read_text(encoding="utf-8", errors="ignore"))
        except OSError:
            matches_disk = None
        if matches_disk is False and not warnings:
            warnings.append("Reconstruction replayed all captured AI edits cleanly, but "
                            "does not match the current file on disk — some changes were "
                            "made outside the captured Claude history (manual edits or an "
                            "uncaptured session).")

    confidence = "exact"
    if skipped or base_truncated:
        confidence = "approximate"
    return {
        "file_path": file_path,
        "at": at or (events[-1][0] if events else None),
        "content": content,
        "base_origin": "read snapshot" if base_meta.get("origin") == "read" else "write snapshot",
        "base_at": base_ts,
        "base_truncated": base_truncated,
        "applied": applied,
        "skipped": skipped,
        "confidence": confidence,
        "matches_current_disk": matches_disk,
        "warnings": warnings,
        "line_count": content.count("\n") + 1 if content else 0,
    }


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
