#!/usr/bin/env python3
from __future__ import annotations

"""Conversational memory: talk to your local model, and it remembers.

Every chat turn is grounded in retrieved file memories and today's journal;
the transcript is persisted, remembered into the catalog, and after each
session the model extracts stable facts about the user which become context
nodes in the graph — the "always learning about me" loop.
"""

import argparse
import json
import sys
from datetime import date, datetime
from pathlib import Path
from typing import Optional

from file_memory_config import _resolve_base_dir
from file_memory_providers import chat_complete

SYSTEM_PROMPT = (
    "You are the user's personal memory companion running fully locally on "
    "their Mac. You know their files, projects, and days through the memory "
    "context provided with each message. Be concise, warm, and specific — "
    "reference actual files and days when relevant. Never invent memories: "
    "if the context doesn't show it, say you don't have it remembered. When "
    "the user asks about multiple projects, itemize every supplied project "
    "with its documented purpose and file/folder layout; never reply with a "
    "generic acknowledgement. Never guess acronym expansions or infer a "
    "project's purpose from its directory name. If purpose is undocumented, "
    "say so plainly. If the user's message is very short, fragmentary, or looks "
    "like a half-typed phrase, ask one brief clarifying question instead of "
    "guessing what they meant or narrating it back to them."
)

MAX_HISTORY_MESSAGES = 12
MAX_CONTEXT_ENTRIES = 6


def _conversation_path(day: date) -> Path:
    return _resolve_base_dir() / "conversations" / f"{day.isoformat()}.md"


def _memory_context(conn, message: str) -> tuple[str, list[dict]]:
    """Returns (context block for the model, source rows for the UI)."""
    from file_memory_git import discover_matching_projects
    from file_memory_search import ask_entries

    sections: list[str] = []
    sources: list[dict] = []
    projects = discover_matching_projects(message)
    if projects:
        project_lines = [
            "PROJECT INVENTORY — cover EVERY project below; do not collapse the list:"
        ]
        for project in projects:
            folders = ", ".join(project["folders"]) or "(none at top level)"
            files = ", ".join(project["files"]) or "(none at top level)"
            folder_extra = max(0, project["folder_count"] - len(project["folders"]))
            file_extra = max(0, project["top_level_file_count"] - len(project["files"]))
            if folder_extra:
                folders += f" (+{folder_extra} more)"
            if file_extra:
                files += f" (+{file_extra} more)"
            project_lines.append(
                f"- {project['name']}\n"
                f"  path: {project['path']}\n"
                f"  synopsis: {project['synopsis']}\n"
                f"  branch: {project['branch'] or '(not a git branch)'}\n"
                f"  git state: {project['git_state']}\n"
                f"  latest: {project['latest'] or '(no git history)'}\n"
                f"  tracked files: {project['tracked_file_count']}\n"
                f"  top-level folders: {folders}\n"
                f"  top-level files: {files}"
            )
            sources.append({
                "file_path": project["source_path"],
                "project_path": project["path"],
                "name": project["name"],
                "summary": (
                    f"{project['synopsis']} Folders: {folders}. Files: {files}. "
                    f"Tracked files: {project['tracked_file_count']}. "
                    f"Git state: {project['git_state']}."
                ),
                "kind": "project",
            })
        sections.append("\n".join(project_lines))

    try:
        # Over-fetch, then drop chat transcripts below. Conversations are
        # remembered into the catalog, so without this filter searching a
        # short message like "what is" surfaces PRIOR chat logs, which get fed
        # back as "memory" and the model parrots them ("I remember you asking
        # 'what is'"). Chat history must never re-enter as grounding.
        rows, _filters, _mode = ask_entries(conn, message, limit=MAX_CONTEXT_ENTRIES * 3)
    except Exception:
        rows = []
    lines = []
    for row in rows:
        if "/conversations/" in (row["file_path"] or ""):
            continue
        if len(lines) >= MAX_CONTEXT_ENTRIES:
            break
        line = f"- {Path(row['file_path']).name} ({(row['saved_at'] or '')[:10]}): {row['summary'] or ''}"
        if row["why"]:
            line += f" | why: {row['why']}"
        lines.append(line)
        source = {
            "file_path": row["file_path"],
            "name": Path(row["file_path"]).name,
            "summary": row["summary"] or "",
            "kind": "memory",
        }
        if not any(existing["file_path"] == source["file_path"] for existing in sources):
            sources.append(source)
    if lines:
        sections.append("SAVED MEMORY MATCHES:\n" + "\n".join(lines))
    return "\n\n".join(sections), sources


def _grounded_fallback_reply(sources: list[dict]) -> Optional[str]:
    """Useful deterministic answer when no configured model can respond."""
    projects = [source for source in sources if source.get("kind") == "project"]
    if projects:
        lines = [f"I found {len(projects)} matching local projects:"]
        for source in projects:
            lines.append(
                f"\n{source['name']}\n{source['summary']}\n"
                f"Path: {source.get('project_path', source['file_path'])}"
            )
        return "\n".join(lines)
    if sources:
        lines = [f"I found {len(sources)} grounded memory matches:"]
        lines.extend(
            f"- {source['name']}: {source['summary'] or source['file_path']}"
            for source in sources
        )
        return "\n".join(lines)
    return None


def _todays_journal_snippet() -> str:
    from file_memory_journal import journal_path_for

    path = journal_path_for(date.today())
    if not path.exists():
        return ""
    return path.read_text(encoding="utf-8", errors="ignore")[:1500]


def _append_transcript(path: Path, role: str, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%H:%M")
    with open(path, "a", encoding="utf-8") as handle:
        if handle.tell() == 0:
            handle.write(f"# Conversations — {date.today().isoformat()}\n\n")
        handle.write(f"**{role} {stamp}:** {text}\n\n")


def chat_turn(
    conn, messages: list[dict], user_message: str
) -> tuple[Optional[str], list[dict]]:
    """One grounded exchange; mutates `messages` with the new turn.

    Returns (reply, source_rows) — sources power the UI's "grounded on"
    chips (NN/g: recognition over recall; show why the answer exists).
    """
    context, sources = _memory_context(conn, user_message)
    grounded = user_message
    if context:
        grounded = f"[Memory context:\n{context}]\n\n{user_message}"
    messages.append({"role": "user", "content": grounded})

    reply, _used = chat_complete(messages)
    if reply is None:
        messages.pop()
        return _grounded_fallback_reply(sources), sources
    messages.append({"role": "assistant", "content": reply})
    # Bound the rolling window (keep system prompt + recent turns).
    if len(messages) > MAX_HISTORY_MESSAGES + 1:
        del messages[1:len(messages) - MAX_HISTORY_MESSAGES]
    return reply, sources


def learn_facts(conn, transcript_tail: str, conversation_entry_id: Optional[int]) -> list[str]:
    """Extract stable user facts from the session into graph context nodes."""
    from file_memory_storage import (
        _claim_node_for_entry,
        _ensure_context_node,
        add_relation,
    )
    from file_memory_config import iso_now

    raw, _used = chat_complete([
        {
            "role": "user",
            "content": (
                "From this conversation, list at most 3 NEW stable facts about "
                "the user worth remembering long-term (preferences, projects, "
                "goals, people). Return ONLY a JSON array of short strings; "
                "return [] if nothing qualifies.\n\n" + transcript_tail[-3000:]
            ),
        }
    ])
    if not raw:
        return []
    try:
        start = raw.index("[")
        facts = json.loads(raw[start:raw.rindex("]") + 1])
    except (ValueError, json.JSONDecodeError):
        return []
    facts = [str(f).strip() for f in facts if str(f).strip()][:3]
    if not facts:
        return []

    now = iso_now()
    claim = (
        _claim_node_for_entry(conn, conversation_entry_id)
        if conversation_entry_id is not None
        else None
    )
    for fact in facts:
        node_id = _ensure_context_node(conn, fact, now)
        if node_id is not None and claim is not None:
            add_relation(conn, int(claim["id"]), int(node_id), "supports",
                         confidence=3.0, evidence="learned in conversation")
    conn.commit()
    return facts


def _remember_conversation(
    conn, path: Path, first_message: str, sources: Optional[list[dict]] = None,
) -> Optional[int]:
    from file_memory_storage import add_relation, remember_file

    if not path.exists():
        return None
    try:
        # The bar sends each message as its own one-shot process, so this
        # runs per message: supersede the day's previous conversation entry
        # instead of accumulating one catalog row per message.
        previous = conn.execute(
            "SELECT id FROM entries WHERE file_path=? ORDER BY datetime(saved_at) DESC LIMIT 1",
            (str(path),),
        ).fetchone()
        entry_id = remember_file(
            conn,
            path,
            f"Conversation {date.today().isoformat()}: {first_message[:70]}",
            "Daily conversation with the memory companion",
            "conversations",
            "file_memory chat",
            3,
            "conversation,journal",
            "",
            supersedes=str(previous["id"]) if previous else None,
            finder_tags=False,
        )
        conversation_claim = conn.execute(
            "SELECT id FROM memory_nodes WHERE entry_id=? AND node_type='claim' LIMIT 1",
            (entry_id,),
        ).fetchone()
        if conversation_claim:
            for source in sources or []:
                raw_path = source.get("file_path") or source.get("source_path")
                if not raw_path:
                    continue
                file_node = conn.execute(
                    """
                    SELECT id FROM memory_nodes
                    WHERE node_type='file' AND status='active' AND file_path=? LIMIT 1
                    """,
                    (raw_path,),
                ).fetchone()
                if file_node:
                    # Read this edge as: the source file was discussed in the
                    # conversation claim. It remains durable even when the
                    # generated prose is later rewritten.
                    add_relation(
                        conn, int(file_node["id"]), int(conversation_claim["id"]),
                        "discussed_in", confidence=4.2,
                        evidence="grounded source returned by chat",
                    )
            conn.commit()
        return entry_id
    except Exception as exc:
        print(f"[file_memory] could not remember conversation: {exc}", file=sys.stderr)
        return None


def cmd_chat(args: argparse.Namespace) -> None:
    from file_memory_storage import ensure_db

    conn = ensure_db()
    conv_path = _conversation_path(date.today())
    messages: list[dict] = [{"role": "system", "content": SYSTEM_PROMPT}]
    journal = _todays_journal_snippet()
    if journal:
        messages.append({"role": "system", "content": f"Today's journal so far:\n{journal}"})

    one_shot = " ".join(getattr(args, "message", []) or []).strip()
    as_json = getattr(args, "json", False)
    first_message = ""
    last_sources: list[dict] = []

    def exchange(user_message: str) -> Optional[str]:
        nonlocal first_message, last_sources
        if not first_message:
            first_message = user_message
        _append_transcript(conv_path, "you", user_message)
        reply, sources = chat_turn(conn, messages, user_message)
        last_sources = sources
        if reply is None:
            if not as_json:
                print("(local model unavailable — is Ollama running? try: file_memory.py doctor)")
            return None
        _append_transcript(conv_path, "memory", reply)
        if not as_json:
            print(f"\n{reply}\n")
        return reply

    if one_shot and as_json:
        reply = exchange(one_shot)
        entry_id = _remember_conversation(conn, conv_path, first_message, last_sources) if reply else None
        tail = conv_path.read_text(encoding="utf-8", errors="ignore") if conv_path.exists() else ""
        facts = learn_facts(conn, tail, entry_id) if reply else []
        print(json.dumps({
            "reply": reply,
            "grounded_on": last_sources,
            "learned": facts,
            "error": None if reply else "local model unavailable",
        }, ensure_ascii=False))
        return

    if one_shot:
        exchange(one_shot)
    else:
        print("Talking to your memory (local model). Ctrl+D or 'exit' to end.")
        while True:
            try:
                user_message = input("you> ").strip()
            except (EOFError, KeyboardInterrupt):
                print()
                break
            if not user_message:
                continue
            if user_message.lower() in {"exit", "quit", "q"}:
                break
            exchange(user_message)

    if not first_message:
        return

    entry_id = _remember_conversation(conn, conv_path, first_message, last_sources)
    tail = conv_path.read_text(encoding="utf-8", errors="ignore") if conv_path.exists() else ""
    facts = learn_facts(conn, tail, entry_id)
    if facts:
        print("learned about you:")
        for fact in facts:
            print(f"  • {fact}")
