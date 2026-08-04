#!/usr/bin/env python3
from __future__ import annotations

import re
import shutil
import subprocess
from datetime import datetime, date, timedelta
from typing import List, Optional

import sqlite3

from file_memory_config import DEFAULT_OLLAMA_MODEL, SearchFilters, STOP_WORDS
from file_memory_ai import _call_gemini


def tokenize(text: str) -> List[str]:
    cleaned = re.sub(r"[^a-zA-Z0-9 ]", " ", text.lower())
    return [part for part in cleaned.split() if len(part) > 2 and part not in STOP_WORDS]


def parse_time_window(query: str) -> tuple[Optional[datetime], Optional[datetime]]:
    q = query.lower()
    now = datetime.now()

    if "last week" in q or "previous week" in q:
        today = now.date()
        # Start Monday (previous week), end Sunday (previous week)
        start_date = today - timedelta(days=today.weekday() + 7)
        end_date = start_date + timedelta(days=7)
        return datetime.combine(start_date, datetime.min.time()), datetime.combine(end_date, datetime.min.time())

    if "this week" in q:
        today = now.date()
        start_date = today - timedelta(days=today.weekday())
        end_date = now + timedelta(days=1)
        return datetime.combine(start_date, datetime.min.time()), end_date

    if "yesterday" in q:
        today = date.today()
        return datetime.combine(today - timedelta(days=1), datetime.min.time()), datetime.combine(today, datetime.min.time())

    if "today" in q:
        today = date.today()
        return datetime.combine(today, datetime.min.time()), datetime.combine(today + timedelta(days=1), datetime.min.time())

    match = re.search(r"last (\d+) days", q)
    if match:
        days = int(match.group(1))
        return now - timedelta(days=days), now

    match = re.search(r"last (\d+) weeks", q)
    if match:
        weeks = int(match.group(1))
        return now - timedelta(weeks=weeks), now

    return None, None


def parse_importance_from_query(query: str) -> tuple[Optional[int], Optional[int]]:
    q = query.lower()
    if "critical" in q or "high priority" in q or "important" in q:
        return 4, None
    if "low priority" in q or "not important" in q:
        return None, 2
    return None, None


def _build_ask_prompt(query: str, entries: list[sqlite3.Row]) -> str:
    lines = [
        f'Question: "{query}"',
        "Use only the data below to answer.",
        "Summarize what the user was working on and call out themes + linked context.",
    ]
    for row in entries:
        lines.append(
            " - "
            f"file={row['file_path']} | saved_at={row['saved_at']} | "
            f"summary={row['summary'] or '-'} | why={row['why'] or '-'} | "
            f"linked_to={row['linked_to'] or '-'} | origin={row['origin'] or '-'} | "
            f"importance={row['importance']} | tags={row['tags'] or '-'}"
        )
    if not entries:
        lines.append("No matched entries.")
    lines.append("Keep output short with bullet points.")
    return "\n".join(lines)


def _pick_ollama_model(explicit: Optional[str]) -> Optional[str]:
    if not shutil.which("ollama"):
        return None
    if explicit:
        return explicit

    try:
        proc = subprocess.run(
            ["ollama", "list"],
            check=False,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=4.0,
        )
    except (subprocess.TimeoutExpired, FileNotFoundError):
        return None

    for line in proc.stdout.splitlines():
        if not line.strip() or line.lower().startswith("name"):
            continue
        model = line.split()[0]
        if model:
            return model
    return None


def _ollama_summarize(query: str, entries: list[sqlite3.Row], model: Optional[str] = None) -> Optional[str]:
    model_name = _pick_ollama_model(model)
    if not model_name:
        model_name = DEFAULT_OLLAMA_MODEL

    prompt = _build_ask_prompt(query, entries)
    try:
        proc = subprocess.run(
            ["ollama", "run", model_name],
            input=prompt,
            check=False,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=20.0,
        )
    except (subprocess.TimeoutExpired, FileNotFoundError):
        return None

    if proc.returncode != 0 or not proc.stdout.strip():
        return None
    return proc.stdout.strip()


def _gemini_ask_summary(query: str, entries: list[sqlite3.Row], model: Optional[str]) -> Optional[str]:
    prompt = _build_ask_prompt(query, entries)
    response_text = _call_gemini([{"text": prompt}], model=model)
    if not response_text:
        return None
    return response_text.strip()


def display_rows(title: str, rows: list[sqlite3.Row], include_importance: bool = True) -> None:
    rows = list(rows)
    if not rows:
        return
    print(f"\n== {title} ==")
    for row in rows:
        if "saved_at" in row.keys():
            path = row["file_path"]
            time = row["saved_at"]
            imp = row["importance"] if "importance" in row.keys() else 0
            summary = row["summary"] if "summary" in row.keys() else ""
            why = row["why"] if "why" in row.keys() else ""
            linked_to = row["linked_to"] if "linked_to" in row.keys() and row["linked_to"] else ""
            origin = row["origin"] if "origin" in row.keys() and row["origin"] else ""
            tags = row["tags"] if "tags" in row.keys() and row["tags"] else ""
            entry_id = row["id"] if "id" in row.keys() else "-"
            print(f"ID {entry_id:>4} | {time} | imp {imp} | {path}")
            if summary:
                print(f"    summary: {summary}")
            if why:
                print(f"    why: {why}")
            if linked_to:
                print(f"    linked_to: {linked_to}")
            if origin:
                print(f"    origin: {origin}")
            if tags:
                print(f"    tags: {tags}")
        elif "last_seen_at" in row.keys():
            path = row["file_path"]
            seen = row["last_seen_at"] or row["indexed_at"]
            size = row["size"] or 0
            print(f"- {path}")
            print(f"    last_seen: {seen} | size: {size} bytes")
            if include_importance:
                pass
        elif "id" in row.keys():
            path = row["file_path"]
            time = row["saved_at"]
            print(f"ID {row['id']:>4} | {time} | {path}")
