#!/usr/bin/env python3
from __future__ import annotations

import os
import re
import shutil
import subprocess
from datetime import datetime, date, timedelta
from typing import List, Optional

import sqlite3

from file_memory_config import DEFAULT_OLLAMA_MODEL, SearchFilters, STOP_WORDS
from file_memory_ai import _call_gemini


def _stem(token: str) -> str:
    # Light plural tolerance: "screenshots" matches entries saying
    # "screenshot". Naive s-stripping over-expands words like "lens"->"len"
    # under substring LIKE, so stemming is NEVER applied by default — only
    # as an explicit relaxation stage after exact matching found nothing
    # (a zero-result query can only gain recall).
    if len(token) > 3 and token.endswith("s") and not token.endswith("ss"):
        return token[:-1]
    return token


def tokenize(text: str, *, stem: bool = False) -> List[str]:
    cleaned = re.sub(r"[^a-zA-Z0-9 ]", " ", text.lower())
    tokens = [part for part in cleaned.split() if len(part) > 2 and part not in STOP_WORDS]
    if stem:
        tokens = [_stem(part) for part in tokens]
    return tokens


# Conversational words that carry no content once ask has extracted time and
# importance qualifiers. Only ask strips these; explicit `search` terms are
# honored verbatim.
ASK_FILLER_WORDS = {
    "anything",
    "day",
    "days",
    "did",
    "do",
    "doing",
    "done",
    "everything",
    "file",
    "files",
    "item",
    "items",
    "month",
    "months",
    "recent",
    "recently",
    "remember",
    "remembered",
    "saved",
    "show",
    "something",
    "stuff",
    "tell",
    "thing",
    "things",
    "week",
    "weeks",
    "work",
    "worked",
    "working",
}


def strip_ask_filler(text: str) -> str:
    kept = [
        part
        for part in re.sub(r"[^a-zA-Z0-9 ]", " ", text.lower()).split()
        if part not in ASK_FILLER_WORDS
    ]
    return " ".join(kept)


def parse_time_window(query: str) -> tuple[Optional[datetime], Optional[datetime], str]:
    """Extract a time window from a natural query.

    Returns (start, end, cleaned_query) where cleaned_query has the consumed
    time phrase removed so it is not also demanded as a content match.
    """
    q = query.lower()
    now = datetime.now()

    def consumed(*phrases: str) -> str:
        cleaned = q
        for phrase in phrases:
            cleaned = cleaned.replace(phrase, " ")
        return cleaned

    if "last week" in q or "previous week" in q:
        today = now.date()
        # Start Monday (previous week), end Sunday (previous week)
        start_date = today - timedelta(days=today.weekday() + 7)
        end_date = start_date + timedelta(days=7)
        return (
            datetime.combine(start_date, datetime.min.time()),
            datetime.combine(end_date, datetime.min.time()),
            consumed("last week", "previous week"),
        )

    if "this week" in q:
        today = now.date()
        start_date = today - timedelta(days=today.weekday())
        end_date = now + timedelta(days=1)
        return datetime.combine(start_date, datetime.min.time()), end_date, consumed("this week")

    if "yesterday" in q:
        today = date.today()
        return (
            datetime.combine(today - timedelta(days=1), datetime.min.time()),
            datetime.combine(today, datetime.min.time()),
            consumed("yesterday"),
        )

    if "today" in q:
        today = date.today()
        return (
            datetime.combine(today, datetime.min.time()),
            datetime.combine(today + timedelta(days=1), datetime.min.time()),
            consumed("today"),
        )

    match = re.search(r"last (\d+) days?", q)
    if match:
        days = int(match.group(1))
        return now - timedelta(days=days), now, consumed(match.group(0))

    match = re.search(r"last (\d+) weeks?", q)
    if match:
        weeks = int(match.group(1))
        return now - timedelta(weeks=weeks), now, consumed(match.group(0))

    return None, None, q


def parse_importance_from_query(query: str) -> tuple[Optional[int], Optional[int], str]:
    """Extract an importance filter; returns (min, max, cleaned_query)."""
    q = query.lower()

    def consumed(*phrases: str) -> str:
        cleaned = q
        for phrase in phrases:
            cleaned = cleaned.replace(phrase, " ")
        return cleaned

    # Negated forms first: "not important" must not match the "important" branch.
    if "low priority" in q or "not important" in q:
        return None, 2, consumed("low priority", "not important")
    if "critical" in q or "high priority" in q or "important" in q:
        return 4, None, consumed("critical", "high priority", "important")
    return None, None, q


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
    if os.environ.get("LIST_APP_STORE") == "1":
        return explicit or DEFAULT_OLLAMA_MODEL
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
    if os.environ.get("LIST_APP_STORE") == "1":
        # The universal provider layer talks to local Ollama over HTTP. This
        # older CLI fallback is intentionally unavailable in the sandbox.
        return None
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


def ask_entries(
    conn: sqlite3.Connection,
    query: str,
    *,
    limit: int = 30,
    since: Optional[datetime] = None,
    until: Optional[datetime] = None,
    min_importance: Optional[int] = None,
    max_importance: Optional[int] = None,
) -> tuple[list[sqlite3.Row], SearchFilters, str]:
    """Natural-language ask pipeline shared by the CLI and the MCP server.

    Extracts time/importance qualifiers (removing the consumed phrases from
    the content terms), strips conversational filler, then searches with
    progressively relaxed matching so a phrasing like "what did i do last
    week" returns the week's entries instead of demanding the literal word
    "did" in every row:

      1. all remaining content terms must match (precise)
      2. any content term may match (recall)
      3. structured filters only (window/importance carried the whole intent)

    Returns (rows, effective_filters, mode) where mode names the strategy
    that produced the rows: "all-terms", "any-term", or "filter-only".
    """
    # Late import: storage imports tokenize() from this module.
    from dataclasses import replace

    from file_memory_storage import search_entries

    start, end, cleaned = parse_time_window(query)
    min_q, max_q, cleaned = parse_importance_from_query(cleaned)
    if start is None and end is None:
        start, end = since, until
    min_imp = min_q if min_q is not None else min_importance
    max_imp = max_q if max_q is not None else max_importance
    content = strip_ask_filler(cleaned)

    filters = SearchFilters(
        query=content,
        start=start,
        end=end,
        min_importance=min_imp,
        max_importance=max_imp,
        limit=limit,
    )
    rows = search_entries(conn, filters)
    mode = "all-terms"

    if not rows and tokenize(content):
        # Relaxation ladder: exact matching found nothing, so widen in
        # steps — plural-stemmed all-terms, then stemmed any-term.
        filters = replace(filters, stem_terms=True)
        rows = search_entries(conn, filters)
        mode = "all-terms-stemmed"

    if not rows and tokenize(content):
        filters = replace(filters, any_term=True)
        rows = search_entries(conn, filters)
        mode = "any-term"

    has_structured_filter = (
        start is not None or end is not None or min_imp is not None or max_imp is not None
    )
    if not rows and has_structured_filter:
        filters = replace(filters, query=None, any_term=False)
        rows = search_entries(conn, filters)
        mode = "filter-only"

    return rows, filters, mode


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
