#!/usr/bin/env python3
from __future__ import annotations

"""Evidence-preserving transcript rendering and atomic sidecar writes.

Split from the former ``file_memory_video`` monolith without behavior change.
Renders the Markdown visual transcript, writes the ``.transcript.md`` and
``.analysis.json`` sidecars beside the immutable MP4 through an fsync'd 0600
temp-file replace, and removes only the reproducible per-minute contact sheets
from a validated work folder.
"""

import json
import os
import re
import sqlite3
import tempfile
from pathlib import Path

from file_memory_config import _resolve_base_dir, iso_now
from file_memory_video_redact import (
    _clean_text,
    _confidence,
    _string_list,
    redact_secrets,
)
from file_memory_video_schema import MINUTE_SAMPLE_SECONDS, VIDEO_SCHEMA_VERSION


def render_transcript(archive: sqlite3.Row, minutes: list[dict], activity: list[dict],
                      analysis: dict) -> str:
    lines = [
        f"# {analysis.get('title') or archive['id']}", "",
        f"- Video: `{archive['video_path']}`",
        f"- Start: {archive['started_at']}",
        f"- End: {archive['ended_at']}",
        f"- Duration: {float(archive['duration_seconds']):.0f} seconds",
        f"- Frames: {archive['frame_count']} at {archive['fps']} FPS",
        "- Transcript type: visual activity transcript (the TinkyStream source has no microphone audio)",
        "- Actor attribution: unconfirmed; visual/focus evidence does not prove who caused an action",
        "- Privacy: likely credentials are replaced with `[REDACTED SECRET]`", "",
        "## Summary", "", str(analysis.get("summary") or ""), "",
        "## In-depth description", "", str(analysis.get("detailed_description") or ""), "",
    ]
    goal = analysis.get("overall_goal") if isinstance(analysis.get("overall_goal"), dict) else {}
    lines.extend(["## Possible overall goal", ""])
    if goal.get("value"):
        lines.append(
            f"{goal['value']} — inference, confidence {_confidence(goal.get('confidence')):.0%}."
        )
        if goal.get("evidence"):
            lines.append("Evidence: " + "; ".join(_string_list(goal.get("evidence"), 20)))
    else:
        lines.append("No overall goal was established by the available evidence.")
    lines.extend(["", "## Connected action chain", ""])
    for index, step in enumerate(analysis.get("action_chain", []), 1):
        marker = "inferred" if step.get("inferred", True) else "observed"
        lines.append(
            f"{index}. **+{float(step.get('start_offset_seconds', 0)):.0f}s–"
            f"+{float(step.get('end_offset_seconds', 0)):.0f}s ({marker}, "
            f"{_confidence(step.get('confidence')):.0%})** — {_clean_text(step.get('action'), 1200)}"
        )
        if step.get("intent"):
            lines.append(f"   - Possible intent: {_clean_text(step.get('intent'), 800)}")
        if step.get("outcome"):
            lines.append(f"   - Outcome: {_clean_text(step.get('outcome'), 800)}")
        if step.get("evidence"):
            lines.append("   - Evidence: " + "; ".join(_string_list(step.get("evidence"), 24)))
    lines.extend(["", "## Time-aligned visual observations", ""])
    for minute in minutes:
        lines.append(f"### Minute {minute.get('minute')}")
        lines.append("")
        lines.append(_clean_text(minute.get("minute_summary"), 1400))
        lines.append("")
        for observation in minute.get("observations", []):
            offset = float(observation.get("offset_seconds", 0))
            marker = "inferred" if observation.get("inferred") else "observed"
            lines.append(
                f"- **+{offset:.0f}s** ({marker}, "
                f"{_confidence(observation.get('confidence')):.0%}) "
                f"{_clean_text(observation.get('factual_description'), 1200)}"
            )
            visible = _string_list(observation.get("visible_text"), 6)
            if visible:
                lines.append("  - Visible text: " + "; ".join(visible))
        lines.append("")
    lines.extend(["## Independent activity-ledger evidence", ""])
    if not activity:
        lines.append("No matching activity-ledger events were available for this interval.")
    for event in activity:
        lines.append(
            f"- **+{float(event.get('offset_seconds', 0)):.1f}s** "
            f"`{event.get('event_type')}` — {_clean_text(event.get('factual_description'), 1200)} "
            f"(evidence `{event.get('evidence')}`)"
        )
    lines.extend(["", "## Patterns and open loops", ""])
    patterns = analysis.get("recurring_patterns") or []
    if not patterns:
        lines.append("No repeated behavioral pattern was supported strongly enough in this segment.")
    for pattern in patterns:
        lines.append(
            f"- **{_clean_text(pattern.get('label'), 220)}** "
            f"({_confidence(pattern.get('confidence')):.0%}) — "
            f"{_clean_text(pattern.get('description'), 1000)}"
        )
    for loop in _string_list(analysis.get("open_loops"), 24):
        lines.append(f"- Open loop: {loop}")
    uncertainties = _string_list(analysis.get("uncertainties"), 24)
    if uncertainties:
        lines.extend(["", "## Uncertainties", ""])
        lines.extend(f"- {item}" for item in uncertainties)
    return str(redact_secrets("\n".join(lines).strip() + "\n"))


def _atomic_write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    descriptor, raw_temp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    temp = Path(raw_temp)
    try:
        os.fchmod(descriptor, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        temp.replace(path)
        path.chmod(0o600)
    finally:
        if temp.exists():
            temp.unlink()


def _cleanup_contact_sheets(work_dir: Path) -> None:
    """Remove only reproducible minute PNGs from one validated work folder."""
    try:
        root = (_resolve_base_dir() / "video_work").resolve()
        target = work_dir.resolve()
    except (OSError, RuntimeError):
        return
    if target.parent != root or not target.is_dir():
        return
    for child in target.iterdir():
        if child.is_file() and re.fullmatch(r"minute-\d{2}\.png", child.name):
            try:
                child.unlink()
            except OSError:
                pass
    try:
        target.rmdir()
    except OSError:
        # Preserve the folder if it contains anything other than the exact
        # reproducible contact sheets above.
        pass


def _write_sidecars(archive: sqlite3.Row, minutes: list[dict], activity: list[dict],
                    analysis: dict, model: str, sha256: str) -> tuple[Path, Path]:
    video = Path(str(archive["video_path"]))
    transcript_path = video.with_suffix(".transcript.md")
    analysis_path = video.with_suffix(".analysis.json")
    transcript = render_transcript(archive, minutes, activity, analysis)
    durable_minutes = []
    for minute in minutes:
        durable = dict(minute)
        durable.pop("contact_sheet", None)
        durable_minutes.append(durable)
    payload = redact_secrets({
        "schema_version": VIDEO_SCHEMA_VERSION,
        "kind": "list-tinkystream-analysis",
        "video_id": archive["id"],
        "video_path": str(video),
        "manifest_path": archive["manifest_path"],
        "sha256": sha256,
        "started_at": archive["started_at"],
        "ended_at": archive["ended_at"],
        "duration_seconds": archive["duration_seconds"],
        "frame_count": archive["frame_count"],
        "sampling": {
            "interval_seconds": MINUTE_SAMPLE_SECONDS,
            "sample_count": sum(len(item.get("observations", [])) for item in minutes),
            "contact_sheets_retained": False,
            "source_evidence": "frames can be regenerated from the archived MP4",
        },
        "provider": "local",
        "vision_model": model,
        "text_model": model,
        "analysis": analysis,
        "visual_minutes": durable_minutes,
        "activity_evidence": activity,
        "generated_at": iso_now(),
    })
    _atomic_write(transcript_path, transcript)
    _atomic_write(analysis_path, json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n")
    return transcript_path, analysis_path
