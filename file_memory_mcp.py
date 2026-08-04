#!/usr/bin/env python3
"""
file_memory_mcp.py

A minimal MCP (Model Context Protocol) server for file_memory.
Designed for no third-party dependencies and stdio transport.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable, Optional

from file_memory_config import (
    DEFAULT_INDEX_ROOTS,
    FILE_MEMORY_VERSION,
    SearchFilters,
    XATTR_META,
    _resolve_base_dir,
    parse_datetime,
    parse_datetime_end,
    normalize_path,
    set_base_dir,
)
from file_memory_ops import index_paths
from file_memory_search import (
    _gemini_ask_summary,
    _ollama_summarize,
    ask_entries,
)
from file_memory_storage import (
    _load_metadata_sidecar,
    add_entry_relation,
    get_entry_relations,
    ensure_db,
    remember_file,
    search_entries,
    search_files,
    xattr_get,
)


def _build_protocol_response(request_id: Any, result: Optional[dict] = None, error: Optional[dict] = None) -> dict:
    payload: dict[str, Any] = {"jsonrpc": "2.0", "id": request_id}
    if error is not None:
        payload["error"] = error
    else:
        payload["result"] = result or {}
    return payload


def _tool_result_text(text: str) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": text}]}


def _row_to_dict(row: Any) -> dict:
    return {key: row[key] for key in row.keys()}


def _ensure_base_dir(base_dir: Optional[str]) -> None:
    if base_dir is not None:
        set_base_dir(base_dir)


def _safe_bool(value: Any, fallback: bool = False) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        if value.lower() in {"1", "true", "yes", "y", "on"}:
            return True
        if value.lower() in {"0", "false", "no", "off", "n"}:
            return False
    return fallback


def _safe_int(value: Any, fallback: Optional[int] = None, *, minimum: Optional[int] = None, maximum: Optional[int] = None) -> Optional[int]:
    if value is None:
        return fallback
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return fallback
    if minimum is not None and parsed < minimum:
        return fallback
    if maximum is not None and parsed > maximum:
        return fallback
    return parsed


def _safe_float(value: Any, fallback: Optional[float] = None, *, minimum: Optional[float] = None, maximum: Optional[float] = None) -> Optional[float]:
    if value is None:
        return fallback
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return fallback
    if minimum is not None and parsed < minimum:
        return fallback
    if maximum is not None and parsed > maximum:
        return fallback
    return parsed


def _required_str(arguments: dict, name: str) -> str:
    value = arguments.get(name)
    if not value or not isinstance(value, str) or not value.strip():
        raise ValueError(f"Missing required string argument: {name}")
    return value.strip()


def _optional_str(arguments: dict, name: str, default: str = "") -> str:
    value = arguments.get(name, default)
    if value is None:
        return default
    if not isinstance(value, str):
        return default
    return value.strip()


def _mcp_ask(arguments: dict) -> dict[str, Any]:
    _ensure_base_dir(arguments.get("base_dir"))
    conn = ensure_db()
    query = _required_str(arguments, "query")
    args_limit = _safe_int(arguments.get("limit"), 30, minimum=1, maximum=500) or 30
    ai = _safe_bool(arguments.get("ai", False))
    ai_model = _optional_str(arguments, "ai_model", "")

    rows, _filters, _mode = ask_entries(
        conn,
        query,
        limit=args_limit,
        since=parse_datetime(_optional_str(arguments, "since", "")),
        until=parse_datetime_end(_optional_str(arguments, "until", "")),
        min_importance=_safe_int(arguments.get("min_importance"), None, minimum=1, maximum=5),
        max_importance=_safe_int(arguments.get("max_importance"), None, minimum=1, maximum=5),
    )
    if not rows:
        return _tool_result_text(f'No saved memory entries matched "{query}".')

    if ai:
        summary = _gemini_ask_summary(query, rows, model=ai_model or None)
        if summary is None:
            summary = _ollama_summarize(query, rows, model=ai_model or None)
        if summary:
            return _tool_result_text(f"AI summary for \"{query}\":\n\n{summary}")

    out_lines = [f'I found {len(rows)} matched memory entries for "{query}":']
    for row in rows[:args_limit]:
        out_lines.append(
            f'- [{row["saved_at"]}] id={row["id"]} path={row["file_path"]} importance={row["importance"]}'
        )
        if row["summary"]:
            out_lines.append(f'  summary: {row["summary"]}')
        if row["why"]:
            out_lines.append(f'  why: {row["why"]}')
        if row["linked_to"]:
            out_lines.append(f'  linked_to: {row["linked_to"]}')
        if row["origin"]:
            out_lines.append(f'  origin: {row["origin"]}')
        if row["tags"]:
            out_lines.append(f'  tags: {row["tags"]}')
    return _tool_result_text("\n".join(out_lines))


def _mcp_search(arguments: dict) -> dict[str, Any]:
    _ensure_base_dir(arguments.get("base_dir"))
    conn = ensure_db()
    filters = SearchFilters(
        query=_optional_str(arguments, "query", ""),
        start=parse_datetime(_optional_str(arguments, "since", "")),
        end=parse_datetime_end(_optional_str(arguments, "until", "")),
        min_importance=_safe_int(arguments.get("min_importance"), None, minimum=1, maximum=5),
        max_importance=_safe_int(arguments.get("max_importance"), None, minimum=1, maximum=5),
        limit=_safe_int(arguments.get("limit"), 25, minimum=1, maximum=500) or 25,
    )

    entry_rows = search_entries(conn, filters)
    file_rows = search_files(conn, filters)

    entry_paths = {row["file_path"] for row in entry_rows}
    file_rows = [row for row in file_rows if row["file_path"] not in entry_paths]

    payload = {
        "query": filters.query,
        "entries": [_row_to_dict(row) for row in entry_rows],
        "indexed_files": [_row_to_dict(row) for row in file_rows],
        "counts": {
            "entries": len(entry_rows),
            "indexed_files": len(file_rows),
        },
    }
    text = [
        f'Query "{filters.query}"',
        f'Found {payload["counts"]["entries"]} memory entries and {payload["counts"]["indexed_files"]} indexed files.',
    ]
    if filters.start is not None:
        text.append(f"start: {filters.start.isoformat()}")
    if filters.end is not None:
        text.append(f"end: {filters.end.isoformat()}")
    return {
        "content": [
            {"type": "text", "text": "\n".join(text)},
            {"type": "text", "text": json.dumps(payload, indent=2, default=str)},
        ]
    }


def _mcp_remember(arguments: dict) -> dict[str, Any]:
    _ensure_base_dir(arguments.get("base_dir"))
    path = _required_str(arguments, "path")
    summary = _required_str(arguments, "summary")
    conn = ensure_db()
    importance = _safe_int(arguments.get("importance"), 3, minimum=1, maximum=5) or 3
    entry_id = remember_file(
        conn=conn,
        path=normalize_path(path),
        summary=summary,
        why=_optional_str(arguments, "why", ""),
        linked_to=_optional_str(arguments, "linked_to", ""),
        origin=_optional_str(arguments, "origin", ""),
        importance=importance,
        tags=_optional_str(arguments, "tags", ""),
        notes=_optional_str(arguments, "notes", ""),
        supersedes=_optional_str(arguments, "supersedes", ""),
        contradicts=_optional_str(arguments, "contradicts", ""),
        finder_tags=_safe_bool(arguments.get("finder_tags", True), fallback=True),
    )
    return _tool_result_text(f"Saved memory entry {entry_id} for {path}")


def _mcp_relate(arguments: dict) -> dict[str, Any]:
    _ensure_base_dir(arguments.get("base_dir"))
    conn = ensure_db()
    relation_id = add_entry_relation(
        conn=conn,
        from_reference=_required_str(arguments, "from"),
        to_reference=_required_str(arguments, "to"),
        relation=_optional_str(arguments, "relation", "supports"),
        confidence=_safe_float(arguments.get("confidence"), 3.0, minimum=1.0, maximum=5.0) or 3.0,
        evidence=_optional_str(arguments, "evidence", ""),
    )
    conn.commit()
    return _tool_result_text(f"Created relation {relation_id}")


def _mcp_relations(arguments: dict) -> dict[str, Any]:
    _ensure_base_dir(arguments.get("base_dir"))
    target = _required_str(arguments, "target")
    conn = ensure_db()
    rows = get_entry_relations(conn, target)
    lines = [f"Relations for {target}:"] if rows else [f"No relations for {target}."]
    for row in rows:
        lines.append(
            f'{row["relation"]}: {row["from_label"]} ({row["from_file"]}) -> {row["to_label"]} ({row["to_file"]}) '
            f'confidence={row["confidence"]}'
        )
        if row["evidence"]:
            lines.append(f"  evidence: {row['evidence']}")
    payload = [dict(r) for r in rows]
    return {"content": [{"type": "text", "text": "\n".join(lines)}, {"type": "text", "text": json.dumps(payload, indent=2)}]}


def _mcp_view(arguments: dict) -> dict[str, Any]:
    _ensure_base_dir(arguments.get("base_dir"))
    target = _required_str(arguments, "target")
    conn = ensure_db()

    candidate_path = Path(target).expanduser()
    resolved = ""

    try:
        entry_id = int(target)
    except ValueError:
        entry_id = None

    if entry_id is not None and not candidate_path.exists():
        row = conn.execute("SELECT file_path FROM entries WHERE id = ?", (entry_id,)).fetchone()
        if not row:
            raise ValueError(f"No entry found with id {target}")
        resolved = row["file_path"]
    else:
        resolved = str(normalize_path(target))

    if not resolved:
        raise ValueError(f"Could not resolve target {target}")

    entries = conn.execute(
        """
        SELECT id, summary, why, linked_to, origin, importance, tags, notes, saved_at
        FROM entries
        WHERE file_path = ?
        ORDER BY datetime(saved_at) DESC
        """,
        (resolved,),
    ).fetchall()

    indexed = conn.execute(
        "SELECT indexed_at, last_seen_at, size, inode FROM files WHERE file_path = ?",
        (resolved,),
    ).fetchone()

    lines = [f"Timeline for {resolved}"]
    if not entries:
        lines.append("No saved memory entries.")
    else:
        for row in entries:
            lines.append(f"[{row['id']}] {row['saved_at']} | importance {row['importance']}")
            if row["summary"]:
                lines.append(f"  summary: {row['summary']}")
            if row["why"]:
                lines.append(f"  why: {row['why']}")
            if row["linked_to"]:
                lines.append(f"  linked_to: {row['linked_to']}")
            if row["origin"]:
                lines.append(f"  origin: {row['origin']}")
            if row["tags"]:
                lines.append(f"  tags: {row['tags']}")
            if row["notes"]:
                lines.append(f"  notes: {row['notes']}")

    if indexed:
        lines.append(
            f'Index metadata: indexed={indexed["indexed_at"]}, last_seen={indexed["last_seen_at"]}, '
            f'size={indexed["size"]}, inode={indexed["inode"]}'
        )

    sidecar = _load_metadata_sidecar(Path(resolved))
    if sidecar is not None:
        lines.append(f"Metadata sidecar: {json.dumps(sidecar, indent=2)}")
    else:
        legacy = xattr_get(Path(resolved), XATTR_META)
        if legacy:
            lines.append(f"Legacy xattr metadata: {legacy}")

    return _tool_result_text("\n".join(lines))


def _mcp_status(arguments: dict) -> dict[str, Any]:
    _ensure_base_dir(arguments.get("base_dir"))
    conn = ensure_db()
    total_files = conn.execute("SELECT COUNT(*) AS c FROM files").fetchone()["c"]
    total_entries = conn.execute("SELECT COUNT(*) AS c FROM entries").fetchone()["c"]
    recent = conn.execute(
        """
        SELECT file_path, saved_at, summary, linked_to, origin, importance
        FROM entries
        ORDER BY datetime(saved_at) DESC
        LIMIT 10
        """
    ).fetchall()

    payload = {
        "total_files": total_files,
        "total_entries": total_entries,
        "base_dir": str(_resolve_base_dir()),
        "recent_entries": [_row_to_dict(row) for row in recent],
    }
    return {
        "content": [
            {"type": "text", "text": f"Indexed files: {total_files}\nMemory entries: {total_entries}"},
            {"type": "text", "text": json.dumps(payload, indent=2, default=str)},
        ]
    }


def _default_macos_screenshot_path() -> Optional[str]:
    if os.uname().sysname != "Darwin":
        return None
    try:
        proc = subprocess.run(
            ["defaults", "read", "com.apple.screencapture", "location"],
            check=False,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=2.0,
        )
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return None
    if proc.returncode != 0:
        return None
    text = proc.stdout.strip().strip('"')
    if not text:
        return None
    path = Path(text).expanduser()
    return str(path) if path.exists() else None


def _mcp_index(arguments: dict) -> dict[str, Any]:
    _ensure_base_dir(arguments.get("base_dir"))
    conn = ensure_db()
    raw_paths = arguments.get("paths", [])
    all_roots = _safe_bool(arguments.get("all", False), fallback=False)
    include_hidden = _safe_bool(arguments.get("include_hidden", False), fallback=False)
    dry_run = _safe_bool(arguments.get("dry_run", False), fallback=False)
    depth = _safe_int(arguments.get("depth"), None, minimum=1)

    if all_roots:
        roots = [str(Path.home())]
    elif isinstance(raw_paths, list) and raw_paths:
        roots = [str(normalize_path(item)) for item in raw_paths if str(item).strip()]
    else:
        roots = [str(Path(root).expanduser().resolve()) for root in DEFAULT_INDEX_ROOTS if Path(root).expanduser().resolve().is_dir()]
        if not roots:
            raise ValueError("No valid roots found")

    count = index_paths(conn, roots, include_hidden=include_hidden, max_depth=depth, dry_run=dry_run)
    return _tool_result_text(
        f"Index complete. scanned={count}, roots={', '.join(roots)}; dry_run={dry_run}"
    )


def _mcp_index_screenshots(arguments: dict) -> dict[str, Any]:
    _ensure_base_dir(arguments.get("base_dir"))
    conn = ensure_db()
    path = _optional_str(arguments, "path", "")
    if not path:
        path = _default_macos_screenshot_path() or ""
    if not path:
        raise ValueError("Screenshot path unavailable. Please pass path explicitly.")

    include_hidden = _safe_bool(arguments.get("include_hidden", False), fallback=False)
    _ = _safe_bool(arguments.get("recursive", True), fallback=True)
    depth = _safe_int(arguments.get("depth"), None, minimum=1)
    dry_run = _safe_bool(arguments.get("dry_run", False), fallback=False)

    normalized = str(normalize_path(path))
    directory = normalized
    if normalized.endswith(".png"):
        directory = str(Path(normalized).parent)

    count = index_paths(conn, [directory], include_hidden=include_hidden, max_depth=depth, dry_run=dry_run)
    return _tool_result_text(
        f"Screenshot index pass complete. scanned={count}, path={directory}, dry_run={dry_run}"
    )


def _send_response(payload: dict[str, Any]) -> None:
    # MCP stdio transport: one JSON-RPC message per line, newline-delimited.
    # (The previous Content-Length/LSP framing hung every real MCP client at
    # initialize.) json.dumps without indent guarantees a single line.
    sys.stdout.write(json.dumps(payload, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def _call_tool(name: str, arguments: Optional[dict[str, Any]]) -> dict[str, Any]:
    if arguments is None:
        arguments = {}

    tools: dict[str, Callable[[dict[str, Any]], dict[str, Any]]] = {
        "search": _mcp_search,
        "ask": _mcp_ask,
        "remember": _mcp_remember,
        "view": _mcp_view,
        "status": _mcp_status,
        "index": _mcp_index,
        "set_base_dir": _mcp_set_base_dir,
        "index_screenshot_folder": _mcp_index_screenshots,
        "relate": _mcp_relate,
        "relations": _mcp_relations,
    }
    if name not in tools:
        raise KeyError(f"Unknown tool: {name}")
    return tools[name](arguments)


def _mcp_set_base_dir(arguments: dict) -> dict[str, Any]:
    base_dir = _required_str(arguments, "base_dir")
    set_base_dir(base_dir)
    return _tool_result_text(f"Active base directory set to {base_dir}")


def _list_tools() -> list[dict[str, Any]]:
    return [
        {
            "name": "search",
            "description": "Search remembered entries and indexed files by text/date/importance.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Search text."},
                    "since": {"type": "string", "description": "ISO date/time lower bound (YYYY-MM-DD or ISO8601)."},
                    "until": {"type": "string", "description": "ISO date/time upper bound (YYYY-MM-DD or ISO8601)."},
                    "min_importance": {"type": "integer", "minimum": 1, "maximum": 5},
                    "max_importance": {"type": "integer", "minimum": 1, "maximum": 5},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 500},
                    "base_dir": {"type": "string", "description": "Optional override metadata root for this call."},
                },
            },
        },
        {
            "name": "ask",
            "description": "Natural-language style query over remembered entries, optional AI summary.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Natural-language question."},
                    "ai": {"type": "boolean", "description": "Enable AI summary output."},
                    "ai_model": {"type": "string", "description": "Optional Gemini model override."},
                    "since": {"type": "string", "description": "ISO date/time lower bound when the query has no time phrase."},
                    "until": {"type": "string", "description": "ISO date/time upper bound (bare date = through end of day)."},
                    "min_importance": {"type": "integer", "minimum": 1, "maximum": 5},
                    "max_importance": {"type": "integer", "minimum": 1, "maximum": 5},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 500},
                    "base_dir": {"type": "string"},
                },
                "required": ["query"],
            },
        },
        {
            "name": "remember",
            "description": "Create a memory entry for a file path with metadata.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "summary": {"type": "string"},
                    "why": {"type": "string"},
                    "linked_to": {"type": "string"},
                    "origin": {"type": "string"},
                    "importance": {"type": "integer", "minimum": 1, "maximum": 5},
                    "tags": {"type": "string"},
                    "notes": {"type": "string"},
                    "supersedes": {"type": "string", "description": "Entry id or path that this memory supersedes."},
                    "contradicts": {"type": "string", "description": "Entry id or path that this memory contradicts."},
                    "finder_tags": {"type": "boolean", "description": "Also write tags as native Finder/Spotlight tags (default true)."},
                    "base_dir": {"type": "string"},
                },
                "required": ["path", "summary"],
            },
        },
        {
            "name": "relate",
            "description": "Create a typed relation between two entries (by ID or file path).",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "from": {"type": "string", "description": "Source entry id or file path."},
                    "to": {"type": "string", "description": "Target entry id or file path."},
                    "relation": {
                        "type": "string",
                        "enum": ["supports", "refines", "depends_on", "supersedes", "about", "related_to", "relates_to", "evidence_for", "contradicts"],
                    },
                    "confidence": {"type": "number", "minimum": 1, "maximum": 5},
                    "evidence": {"type": "string"},
                    "base_dir": {"type": "string"},
                },
                "required": ["from", "to", "relation"],
            },
        },
        {
            "name": "relations",
            "description": "List claim relations attached to an entry.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "target": {"type": "string", "description": "Entry id or file path to inspect."},
                    "base_dir": {"type": "string"},
                },
                "required": ["target"],
            },
        },
        {
            "name": "view",
            "description": "Show timeline and index data for a file path or entry ID.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "target": {"type": "string", "description": "File path or entry ID."},
                    "base_dir": {"type": "string"},
                },
                "required": ["target"],
            },
        },
        {
            "name": "status",
            "description": "Return totals and recent memory entries.",
            "inputSchema": {
                "type": "object",
                "properties": {"base_dir": {"type": "string"}},
            },
        },
        {
            "name": "index",
            "description": "Index one-time snapshot of directories into the catalog.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "paths": {"type": "array", "items": {"type": "string"}},
                    "all": {"type": "boolean"},
                    "include_hidden": {"type": "boolean"},
                    "depth": {"type": "integer", "minimum": 1},
                    "dry_run": {"type": "boolean"},
                    "base_dir": {"type": "string"},
                },
            },
        },
        {
            "name": "set_base_dir",
            "description": "Set active FILE_MEMORY_BASE_DIR for this MCP session.",
            "inputSchema": {
                "type": "object",
                "properties": {"base_dir": {"type": "string"}},
                "required": ["base_dir"],
            },
        },
        {
            "name": "index_screenshot_folder",
            "description": "Index the current macOS screenshot folder (or explicit path) and build catalog entries.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Optional explicit screenshot dir/file path; defaults to system capture location on macOS."},
                    "include_hidden": {"type": "boolean"},
                    "recursive": {"type": "boolean"},
                    "depth": {"type": "integer", "minimum": 1},
                    "dry_run": {"type": "boolean"},
                    "base_dir": {"type": "string"},
                },
            },
        },
    ]


def handle_message(msg: dict[str, Any]) -> None:
    method = msg.get("method")
    req_id = msg.get("id")
    is_notification = "id" not in msg
    if not isinstance(req_id, (str, int)) and req_id is not None:
        req_id = str(req_id)

    if method == "initialize":
        params = msg.get("params") or {}
        requested = params.get("protocolVersion") if isinstance(params, dict) else None
        result = {
            # Echo the client's requested version (this server's tool surface
            # is compatible across published stdio revisions).
            "protocolVersion": requested if isinstance(requested, str) and requested else "2024-11-05",
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": "file-memory", "version": FILE_MEMORY_VERSION},
        }
        _send_response(_build_protocol_response(req_id, result=result))
        return

    if method in {"initialized", "notifications/initialized"}:
        return

    if method == "ping":
        _send_response(_build_protocol_response(req_id, result={}))
        return

    if method == "tools/list":
        _send_response(_build_protocol_response(req_id, result={"tools": _list_tools()}))
        return

    if method == "tools/call":
        params = msg.get("params") or {}
        name = params.get("name")
        arguments = params.get("arguments") if isinstance(params, dict) else None
        if not isinstance(name, str):
            _send_response(
                _build_protocol_response(
                    req_id,
                    error={
                        "code": -32602,
                        "message": "Invalid request: tools/call requires params.name",
                    },
                )
            )
            return
        try:
            result = _call_tool(name, arguments if isinstance(arguments, dict) else {})
        except (Exception, SystemExit) as exc:
            # A tool failure is a protocol error response, never a dead
            # server. (SystemExit listed as a backstop: library code no
            # longer raises it, and nothing else may kill the loop.)
            payload = {
                "code": -32000,
                "message": str(exc),
            }
            _send_response(_build_protocol_response(req_id, error=payload))
            return
        _send_response(_build_protocol_response(req_id, result=result))
        return

    # Unknown notification: JSON-RPC forbids responding to notifications.
    if is_notification:
        return

    _send_response(
        _build_protocol_response(
            req_id,
            error={"code": -32601, "message": f"Method not found: {method}"},
        )
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="Run File Memory MCP stdio server")
    parser.add_argument("--base-dir", default=None, help="Store catalog in this directory.")
    args = parser.parse_args()
    if args.base_dir:
        set_base_dir(args.base_dir)

    for raw_line in sys.stdin.buffer:
        line = raw_line.decode("utf-8", errors="replace").strip()
        if not line:
            continue
        try:
            message = json.loads(line)
        except json.JSONDecodeError:
            _send_response(
                _build_protocol_response(None, error={"code": -32700, "message": "Parse error"})
            )
            continue
        if not isinstance(message, dict):
            _send_response(
                _build_protocol_response(
                    None,
                    error={"code": -32600, "message": "Invalid JSON-RPC message"},
                )
            )
            continue
        handle_message(message)


if __name__ == "__main__":
    main()
