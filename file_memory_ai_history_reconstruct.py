#!/usr/bin/env python3
from __future__ import annotations

"""Point-in-time reconstruction (the "Time Machine restore").

Split from the former ``file_memory_ai_history`` monolith without behavior
change.  Reconstructs the exact content of one file as it was at any past
instant, replayed on demand from the Claude Code transcripts rather than
stored.  It reads transcripts through the adapter helpers in
``file_memory_ai_history_sources`` and never touches the database.
"""

import json
import re
from pathlib import Path
from typing import Optional

from file_memory_ai_history_sources import (
    _claude_projects_dir,
    _iso_to_local_naive,
    _result_is_truncated,
    _result_text,
    _tool_result_failed,
)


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
