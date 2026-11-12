#!/usr/bin/env python3
"""CLI handlers for the memory graph + dashboards: stats, graph, facets,
explain, relate, relations, status.

Leaf module: imports only from library modules, never from
``file_memory_cli``.
"""

from __future__ import annotations

import argparse

from file_memory_config import _resolve_base_dir
from file_memory_search import display_rows
from file_memory_storage import (
    add_entry_relation,
    ensure_db,
    get_entry_relations,
    open_readonly_db,
)


def cmd_stats(args: argparse.Namespace) -> None:
    """Memory-system dashboard numbers (backs the bar's Home view)."""
    import json as _json
    from datetime import date as _date

    conn = ensure_db()
    today = _date.today().isoformat()

    def one(sql: str, *params) -> int:
        return conn.execute(sql, params).fetchone()[0]

    base = _resolve_base_dir()
    storage_bytes = 0
    for item in base.rglob("*"):
        try:
            if item.is_file():
                storage_bytes += item.stat().st_size
        except OSError:
            # A dashboard may lack access to a linked external item. Keep the
            # local snapshot usable without requesting filesystem permission.
            continue
    topics = conn.execute(
        """
        SELECT label, temperature, touch_count FROM memory_nodes
        WHERE node_type='context' AND status='active'
        ORDER BY temperature DESC, touch_count DESC LIMIT 10
        """
    ).fetchall()
    projects = conn.execute(
        """
        SELECT linked_to AS name, COUNT(*) AS count FROM entries
        WHERE COALESCE(linked_to,'') != ''
        GROUP BY linked_to ORDER BY count DESC LIMIT 10
        """
    ).fetchall()
    from file_memory_activity import activity_rollup

    activity = activity_rollup(conn, _date.today())
    payload = {
        "entries": one("SELECT COUNT(*) FROM entries"),
        "files_tracked": one("SELECT COUNT(*) FROM files"),
        "nodes": one("SELECT COUNT(*) FROM memory_nodes WHERE status='active'"),
        "relations": one("SELECT COUNT(*) FROM memory_relations WHERE status='active'"),
        "today_captures": one("SELECT COUNT(*) FROM entries WHERE date(saved_at)=?", today),
        "today_conversations": one(
            "SELECT COUNT(DISTINCT file_path) FROM entries WHERE date(saved_at)=? AND COALESCE(tags,'') LIKE '%conversation%'",
            today,
        ),
        "today_learned": one(
            "SELECT COUNT(*) FROM memory_nodes WHERE node_type='context' AND date(created_at)=?",
            today,
        ),
        "today_active_seconds": activity["engaged_seconds"],
        "today_session_seconds": activity.get("work_session_seconds")
            or activity["session_seconds"],
        "today_observed_seconds": activity["observed_seconds"],
        "today_unknown_seconds": activity["unknown_seconds"],
        "activity_coverage_percent": activity["coverage_percent"],
        "activity_status": activity["collector_status"],
        "activity_message": activity["collector_message"],
        "activity_tracking_since": activity["tracking_since"],
        "activity_permissions": activity["permissions"],
        "activity_missing_permissions": activity.get("missing_permissions", []),
        "activity_unavailable_roots": activity.get("unavailable_roots", []),
        "storage_bytes": storage_bytes,
        "base_dir": str(base),
        "topics": [{"label": t["label"], "temperature": t["temperature"]} for t in topics],
        "projects": [{"name": p["name"], "count": p["count"]} for p in projects],
    }
    from collections import Counter

    tag_counter: Counter = Counter()
    for row in conn.execute("SELECT tags FROM entries WHERE COALESCE(tags,'') != ''").fetchall():
        for tag in (row["tags"] or "").split(","):
            tag = tag.strip().lower()
            if tag:
                tag_counter[tag] += 1
    payload["tags"] = [
        {"name": name, "count": count} for name, count in tag_counter.most_common(8)
    ]
    # ACTIVE PROJECTS = git repos with recent commits (real work), not the
    # capture tool's internal linked_to buckets.
    from file_memory_git import discover_active_projects

    payload["active_projects"] = [
        {"name": p["name"], "count": p["commits"], "path": p["path"]}
        for p in discover_active_projects()
    ]
    if getattr(args, "json", False):
        print(_json.dumps(payload, ensure_ascii=False, default=str))
        return
    print(f"Memory items: {payload['entries']} · Files tracked: {payload['files_tracked']}")
    print(f"Graph: {payload['nodes']} nodes, {payload['relations']} relations")
    print(f"Today: {payload['today_captures']} captures, {payload['today_learned']} learned")
    print(f"Storage: {payload['storage_bytes'] / 1e6:.1f} MB at {payload['base_dir']}")


def cmd_graph(args: argparse.Namespace) -> None:
    """The memory graph itself, for the visual canvas: warmest nodes and
    every active relation among them."""
    import json as _json

    conn = ensure_db()
    nodes = conn.execute(
        """
        SELECT id, label, node_type, file_path, temperature
        FROM memory_nodes WHERE status='active'
        ORDER BY temperature DESC, touch_count DESC LIMIT 120
        """
    ).fetchall()
    ids = {n["id"] for n in nodes}
    edges = [
        r for r in conn.execute(
            "SELECT from_node, to_node, relation, confidence FROM memory_relations WHERE status='active'"
        ).fetchall()
        if r["from_node"] in ids and r["to_node"] in ids
    ]
    payload = {
        "nodes": [
            {"id": n["id"], "label": n["label"], "type": n["node_type"],
             "file_path": n["file_path"], "temperature": n["temperature"]}
            for n in nodes
        ],
        "edges": [
            {"from": e["from_node"], "to": e["to_node"],
             "relation": e["relation"], "confidence": e["confidence"]}
            for e in edges
        ],
    }
    if getattr(args, "json", False):
        print(_json.dumps(payload, ensure_ascii=False, default=str))
        return
    print(f"{len(payload['nodes'])} nodes, {len(payload['edges'])} edges (warmest 120)")


def cmd_facets(args: argparse.Namespace) -> None:
    import json as _json
    from file_memory_semantic import semantic_facets

    conn = open_readonly_db()
    try:
        payload = semantic_facets(
            conn, args.kind, limit=args.limit,
            day=(getattr(args, "date", None) or None),
        )
    finally:
        conn.close()
    if args.json:
        print(_json.dumps(payload, ensure_ascii=False, default=str))
        return
    print(payload["title"])
    for facet in payload["facets"]:
        print(f"- {facet['label']} ({facet['count']})")


def cmd_explain(args: argparse.Namespace) -> None:
    import json as _json
    from file_memory_semantic import explain_file

    payload = explain_file(ensure_db(), args.path)
    if args.json:
        print(_json.dumps(payload, ensure_ascii=False, default=str))
        return
    print(payload["explanation"])
    for evidence in payload["evidence"]:
        print(f"- {evidence['source']}: {evidence['label']}")


def cmd_relate(args: argparse.Namespace) -> None:
    conn = ensure_db()
    relation_id = add_entry_relation(
        conn=conn,
        from_reference=args.source,
        to_reference=args.target,
        relation=args.relation,
        confidence=args.confidence,
        evidence=args.evidence,
    )
    conn.commit()
    print(f"Created relation {relation_id}: {args.source} --[{args.relation}]--> {args.target}")


def cmd_relations(args: argparse.Namespace) -> None:
    conn = ensure_db()
    rows = get_entry_relations(conn, args.target)
    if not rows:
        print(f"No relations found for {args.target}")
        return

    print(f"Relations for {args.target}:")
    for row in rows:
        print(
            f'- {row["relation"]} | from {row["from_node"]} ({row["from_label"]}) -> '
            f'to {row["to_node"]} ({row["to_label"]}) | confidence={row["confidence"]}'
        )
        if row["evidence"]:
            print(f'  evidence: {row["evidence"]}')


def cmd_show_db(args: argparse.Namespace) -> None:
    conn = ensure_db()
    total_files = conn.execute("SELECT COUNT(*) AS c FROM files").fetchone()["c"]
    total_entries = conn.execute("SELECT COUNT(*) AS c FROM entries").fetchone()["c"]
    print(f"Indexed files: {total_files}")
    print(f"Memory entries: {total_entries}")
    if args.verbose:
        recent = conn.execute(
            """
            SELECT file_path, saved_at, summary, linked_to, origin, importance
            FROM entries
            ORDER BY datetime(saved_at) DESC
            LIMIT 10
            """
        ).fetchall()
        display_rows("Recent memory entries", recent)
