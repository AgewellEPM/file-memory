#!/usr/bin/env python3
from __future__ import annotations

"""Per-agent source adapters and the normalization they feed.

Split from the former ``file_memory_ai_history`` monolith without behavior
change.  This module owns the honest source/coverage constants, the
normalizers that turn a raw agent record into an ``ai_edits`` row shape
(``_unified``, ``_uid``, ``_norm_ts``, ``_iso_to_local_naive``, the project
resolvers), and the three adapters themselves: ``iter_claude_edits``,
``iter_kist_edits``, ``iter_perslis_edits``.

It reads agent transcripts and receipts; it never touches the database.
``_result_text`` lives here because the Claude adapter needs it, and the
reconstruction layer imports it back from here.
"""

import difflib
import hashlib
import json
from datetime import datetime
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



def _result_text(block: dict) -> str:
    rc = block.get("content")
    if isinstance(rc, str):
        return rc
    if isinstance(rc, list):
        return "\n".join(b.get("text", "") for b in rc if isinstance(b, dict))
    return ""
