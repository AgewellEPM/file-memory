#!/usr/bin/env python3
from __future__ import annotations

"""Read-only, evidence-backed project research for the Files search surface.

Unlike Chat, research does not create a transcript or learn new memories. It
discovers matching projects, reads a bounded set of useful source files, and
returns both a synthesis and exact paths the native app can open.
"""

import argparse
import base64
import json
import mimetypes
import re
from datetime import date as calendar_date, datetime, timedelta
from pathlib import Path
from typing import Optional

from file_memory_git import _git, discover_matching_projects, git_project_history
from file_memory_providers import chat_complete, complete_text
from file_memory_search import ask_entries, parse_time_window
from file_memory_storage import ensure_db


_TEXT_SUFFIXES = {
    "", ".c", ".cc", ".cfg", ".conf", ".cpp", ".css", ".go", ".h", ".hpp",
    ".html", ".ini", ".java", ".js", ".json", ".kt", ".md", ".mjs", ".mm",
    ".plist", ".py", ".rb", ".rs", ".sh", ".sql", ".swift", ".toml", ".ts",
    ".tsx", ".txt", ".xml", ".yaml", ".yml",
}
_SOURCE_NAME_HINTS = {
    "architecture", "captain", "design", "getting-started", "guide", "index",
    "kist", "loop", "memory", "overview", "plan", "readme", "research",
    "roadmap", "runtime", "security", "system", "verification", "workflow",
}
_TREE_IGNORES = {
    ".build", ".git", ".idea", ".pytest_cache", ".swiftpm", ".venv",
    "__pycache__", "build", "dist", "node_modules", "target", "vendor",
}
_MAX_PROJECTS = 8
_MAX_SOURCES_PER_PROJECT = 10
_MAX_EXCERPT_CHARS = 6500
_MAX_CONTEXT_CHARS = 52000


def _query_terms(query: str) -> set[str]:
    noise = {
        "about", "and", "are", "can", "could", "explain", "file", "files",
        "for", "from", "give", "how", "is", "it", "me", "of", "on", "our",
        "project", "research", "show", "system", "tell", "the", "this", "to",
        "was", "we", "were", "what", "where", "which", "with", "work",
        "worked", "working", "you",
    }
    return {
        word for word in re.findall(r"[a-z0-9][a-z0-9_-]*", query.lower())
        if len(word) >= 3 and word not in noise
    }


def _is_text_source(path: Path) -> bool:
    if path.suffix.lower() not in _TEXT_SUFFIXES:
        return False
    try:
        return path.is_file() and path.stat().st_size <= 750_000
    except OSError:
        return False


def _read_excerpt(path: Path) -> str:
    if not _is_text_source(path):
        return ""
    try:
        return path.read_text(encoding="utf-8", errors="ignore")[:_MAX_EXCERPT_CHARS].strip()
    except OSError:
        return ""


def _source_summary(path: Path, excerpt: str) -> str:
    for raw in excerpt.splitlines():
        line = re.sub(r"^[#>*\-\s]+", "", raw).strip()
        line = re.sub(r"[`*_]", "", line)
        if len(line) >= 20:
            return line[:280]
    if path.is_dir():
        return "Matching local project directory"
    return f"Grounding source for this research ({path.suffix.lstrip('.') or 'text'} file)"


def _documentation_digest(excerpt: str, limit: int = 3600) -> str:
    """Pull the explanatory parts of a README without dumping setup code."""
    sections: list[tuple[str, list[str]]] = []
    heading = "Overview"
    lines: list[str] = []
    in_code = False
    for raw in excerpt.splitlines():
        stripped = raw.strip()
        if stripped.startswith("```"):
            in_code = not in_code
            continue
        if in_code or stripped.startswith(("![", "[![", "<img")):
            continue
        match = re.match(r"^#{1,3}\s+(.+)$", stripped)
        if match:
            if lines:
                sections.append((heading, lines))
            heading = re.sub(r"[`*_]", "", match.group(1)).strip()
            lines = []
            continue
        if stripped:
            lines.append(stripped)
    if lines:
        sections.append((heading, lines))
    chosen: list[tuple[str, list[str]]] = sections[:1]
    for preferred in ("architecture", "why", "what", "status", "safety", "how"):
        chosen.extend(
            section for section in sections
            if preferred in section[0].lower() and section not in chosen
        )
    if not chosen:
        chosen = sections[:3]
    rendered: list[str] = []
    for title, body in chosen:
        rendered.append(f"### {title}\n" + "\n".join(body))
        if len("\n\n".join(rendered)) >= limit:
            break
    return "\n\n".join(rendered)[:limit].strip()


def _tracked_or_visible_files(project: Path) -> list[Path]:
    tracked = [line for line in _git(project, "ls-files").splitlines() if line]
    if tracked:
        return [project / line for line in tracked[:8000]]
    found: list[Path] = []
    try:
        for path in project.rglob("*"):
            try:
                relative = path.relative_to(project)
            except ValueError:
                continue
            if any(part in _TREE_IGNORES for part in relative.parts):
                continue
            if path.is_file():
                found.append(path)
            if len(found) >= 3000:
                break
    except OSError:
        pass
    return found


def _candidate_sources(project: dict, query: str) -> list[Path]:
    root = Path(project["path"])
    terms = _query_terms(query)
    candidates: list[tuple[int, str, Path]] = []
    for path in _tracked_or_visible_files(root):
        if not _is_text_source(path):
            continue
        try:
            relative = path.relative_to(root)
        except ValueError:
            continue
        low = str(relative).lower()
        name_tokens = set(re.findall(r"[a-z0-9][a-z0-9_-]*", low))
        score = 0
        if path.name.lower().startswith("readme"):
            score += 100
            if len(relative.parts) == 1:
                score += 120
        if path.name in {"Package.swift", "pyproject.toml", "package.json", "Cargo.toml"}:
            score += 55
        score += 18 * len(name_tokens.intersection(terms))
        score += 9 * sum(1 for hint in _SOURCE_NAME_HINTS if hint in low)
        if relative.parts and relative.parts[0].lower() in {"docs", "documentation"}:
            score += 12
        if len(relative.parts) <= 2:
            score += 4
        if not terms.intersection({"plan", "roadmap"}) and (
            "plan" in path.name.lower() or "roadmap" in path.name.lower()
        ):
            score -= 45
        if score:
            candidates.append((score, low, path))
    candidates.sort(key=lambda item: (-item[0], item[1]))
    return [path for _score, _low, path in candidates[:_MAX_SOURCES_PER_PROJECT]]


def _path_inside(path: Path, root: Path) -> Optional[Path]:
    try:
        return path.expanduser().absolute().relative_to(root.expanduser().absolute())
    except (OSError, ValueError):
        return None


def _day_project_evidence(
    project: dict,
    selected_day: calendar_date,
    memory_rows: list,
) -> tuple[list[dict], set[str]]:
    """Return date-bounded Git events and project-relative evidence paths."""
    root = Path(project["path"])
    try:
        commits = git_project_history(root, day=selected_day, limit=500)
    except (OSError, ValueError):
        commits = []
    paths = {
        str(change.get("path") or "")
        for commit in commits
        for change in commit.get("files", [])
        if change.get("path")
    }
    for row in memory_rows:
        raw_path = row["file_path"] if "file_path" in row.keys() else ""
        if not raw_path:
            continue
        relative = _path_inside(Path(raw_path), root)
        if relative is not None:
            paths.add(str(relative))
    return commits, paths


def _day_source_paths(project: dict, query: str, relative_paths: set[str]) -> list[Path]:
    """Only current readable files backed by an event on the selected day."""
    root = Path(project["path"])
    terms = _query_terms(query)
    candidates: list[tuple[int, str, Path]] = []
    for raw in relative_paths:
        relative = Path(raw)
        if relative.is_absolute() or ".." in relative.parts:
            continue
        path = root / relative
        if not _is_text_source(path):
            continue
        low = str(relative).lower()
        tokens = set(re.findall(r"[a-z0-9][a-z0-9_-]*", low))
        score = 20 * len(tokens.intersection(terms))
        if path.name.lower().startswith("readme"):
            score += 10
        score += sum(1 for hint in _SOURCE_NAME_HINTS if hint in low)
        candidates.append((score, low, path))
    candidates.sort(key=lambda item: (-item[0], item[1]))
    return [path for _score, _low, path in candidates[:_MAX_SOURCES_PER_PROJECT]]


def _scoped_project(path: Path) -> Path:
    current = path if path.is_dir() else path.parent
    for candidate in [current, *current.parents]:
        if (candidate / ".git").exists():
            return candidate
    return current


def _project_record_for_scope(path: Path) -> dict:
    root = _scoped_project(path)
    children = []
    try:
        children = sorted(root.iterdir(), key=lambda child: (not child.is_dir(), child.name.lower()))
    except OSError:
        pass
    folders = [child.name for child in children if child.is_dir() and child.name not in _TREE_IGNORES]
    files = [child.name for child in children if child.is_file()]
    tracked = [line for line in _git(root, "ls-files").splitlines() if line]
    first_lines = _git(
        root, "log", "--all", "--reverse", "--date=short", "--format=%ad|%s",
    ).splitlines()
    return {
        "name": root.name,
        "path": str(root),
        "source_path": str(path),
        "synopsis": "Research scoped to a selected file in this project.",
        "branch": _git(root, "branch", "--show-current").strip(),
        "first": first_lines[0].strip() if first_lines else "",
        "latest": _git(root, "log", "--all", "-1", "--date=short", "--format=%ad|%s").strip(),
        "git_state": "git repository" if (root / ".git").exists() else "local directory",
        "folders": folders[:24],
        "folder_count": len(folders),
        "files": files[:24],
        "top_level_file_count": len(files),
        "tracked_file_count": len(tracked),
    }


def _entry_for_source(path: Path, summary: str, project_name: str) -> dict:
    return {
        "id": None,
        "file_path": str(path),
        "summary": summary,
        "why": "Evidence used in the read-only project research answer",
        "linked_to": project_name,
        "origin": "project research",
        "tags": "research,source",
        "importance": 4,
        "saved_at": None,
    }


def _row_dict(row) -> dict:
    keys = set(row.keys())
    return {
        "id": row["id"] if "id" in keys else None,
        "file_path": row["file_path"],
        "summary": row["summary"] if "summary" in keys else None,
        "why": row["why"] if "why" in keys else None,
        "linked_to": row["linked_to"] if "linked_to" in keys else None,
        "origin": row["origin"] if "origin" in keys else None,
        "tags": row["tags"] if "tags" in keys else None,
        "importance": row["importance"] if "importance" in keys else None,
        "saved_at": row["saved_at"] if "saved_at" in keys else None,
    }


def _fallback_summary(
    query: str,
    projects: list[dict],
    sources: list[dict],
    documentation: dict[str, str],
) -> str:
    if not projects:
        if sources:
            lines = [f"I found {len(sources)} grounded file or memory matches for “{query}”."]
            lines.append("Open any result below to inspect it or research that file further.")
            return "\n\n".join(lines)
        return (
            f"I could not find a local project or saved file grounded in “{query}”.\n\n"
            "Try the exact project, repository, folder, or file name. Mounted external drives "
            "are included automatically."
        )
    lines = [f"Found {len(projects)} matching local project{'s' if len(projects) != 1 else ''}."]
    by_project: dict[str, list[dict]] = {}
    for source in sources:
        by_project.setdefault(source.get("project", ""), []).append(source)
    for project in projects:
        folders = ", ".join(project["folders"]) or "none"
        files = ", ".join(project["files"]) or "none"
        lines.append(
            f"\n## {project['name']}\n"
            f"{project['synopsis']}\n"
            f"Location: {project['path']}\n"
            f"Branch / state: {project['branch'] or 'no branch'} · {project['git_state']}\n"
            f"First recorded Git work: {project.get('first') or 'no Git history'}\n"
            f"Latest recorded Git work: {project.get('latest') or 'no Git history'}\n"
            f"Tracked files: {project['tracked_file_count']}\n"
            f"Top-level folders: {folders}\n"
            f"Top-level files: {files}"
        )
        documented = documentation.get(project["name"], "")
        if documented:
            lines.append(f"\n### What the primary documentation says\n{documented}")
        evidence = by_project.get(project["name"], [])
        if evidence:
            lines.append("Evidence files:")
            lines.extend(f"- {source['file_path']} — {source['summary']}" for source in evidence)
    lines.append("\nOpen any evidence file below, then choose Research This File… for a focused follow-up.")
    return "\n".join(lines)


def research_query(
    query: str,
    *,
    path: Optional[str] = None,
    day: Optional[str] = None,
    limit: int = 40,
    roots: Optional[list[Path]] = None,
    synthesize: bool = True,
) -> dict:
    """Return a synthesis and clickable grounding rows without persisting chat."""
    clean_query = query.strip()
    clean_day = (day or "").strip()
    selected_day = calendar_date.fromisoformat(clean_day) if clean_day else None
    selected = Path(path).expanduser() if path else None
    if selected and selected.exists():
        projects = [_project_record_for_scope(selected)]
    else:
        projects = discover_matching_projects(
            clean_query + " project", limit=_MAX_PROJECTS, roots=roots
        )

    conn = ensure_db()
    since = until = None
    if selected_day is not None:
        since = datetime.combine(selected_day, datetime.min.time())
        until = since + timedelta(days=1)
    memory_query = clean_query
    if selected_day is not None:
        _natural_start, _natural_end, memory_query = parse_time_window(clean_query)
    try:
        memory_rows, _filters, _mode = ask_entries(
            conn, memory_query, limit=min(limit, 10), since=since, until=until
        )
    except Exception:
        memory_rows = []
    if selected_day is not None:
        # An explicit calendar selection is authoritative even when the query
        # itself contains a conflicting relative phrase such as "yesterday".
        # Fail closed instead of allowing ask's natural-language window to
        # leak another day into the selected-day Files surface.
        memory_rows = [
            row for row in memory_rows
            if str(row["saved_at"] or "")[:10] == clean_day
        ]

    day_evidence: dict[str, set[str]] = {}
    if selected_day is not None:
        dated_projects: list[dict] = []
        for original in projects:
            project = dict(original)
            commits, evidence_paths = _day_project_evidence(
                project, selected_day, memory_rows
            )
            root = Path(project["path"])
            if selected and selected.exists():
                selected_relative = _path_inside(selected, root)
                if selected_relative is None or str(selected_relative) not in evidence_paths:
                    continue
            if not commits and not evidence_paths:
                continue
            ordered = sorted(commits, key=lambda item: item.get("occurred_at") or "")
            first_commit = ordered[0] if ordered else None
            last_commit = ordered[-1] if ordered else None
            top_folders = sorted({Path(value).parts[0] for value in evidence_paths
                                  if len(Path(value).parts) > 1})
            top_files = sorted({Path(value).name for value in evidence_paths
                                if len(Path(value).parts) == 1})
            project.update({
                "synopsis": f"Local project evidence recorded on {clean_day}.",
                "branch": "",
                "first": (f"{clean_day}|{first_commit['subject']}" if first_commit else ""),
                "latest": (f"{clean_day}|{last_commit['subject']}" if last_commit else ""),
                "git_state": f"calendar evidence for {clean_day}",
                "folders": top_folders[:24],
                "folder_count": len(top_folders),
                "files": top_files[:24],
                "top_level_file_count": len(top_files),
                "tracked_file_count": len(evidence_paths),
            })
            day_evidence[str(root)] = evidence_paths
            dated_projects.append(project)
        projects = dated_projects

    source_rows: list[dict] = []
    context_parts: list[str] = []
    documentation: dict[str, str] = {}
    seen_paths: set[str] = set()
    for project in projects:
        root = Path(project["path"])
        selected_is_image = bool(
            selected and selected.is_file() and selected.suffix.lower() in {
                ".png", ".jpg", ".jpeg", ".gif", ".heic", ".webp", ".tiff", ".bmp",
            }
        )
        if selected_is_image:
            source_paths = []
        elif selected_day is not None:
            source_paths = _day_source_paths(
                project, clean_query, day_evidence.get(str(root), set())
            )
        else:
            source_paths = _candidate_sources(project, clean_query)
        if (selected and selected.exists() and selected.is_file()
                and (selected_day is None or selected in source_paths)):
            source_paths.insert(0, selected)
        source_paths = list(dict.fromkeys(source_paths))[:_MAX_SOURCES_PER_PROJECT]
        folder_text = ", ".join(project["folders"]) or "(none)"
        file_text = ", ".join(project["files"]) or "(none)"
        project_block = ([f"SELECTED CALENDAR DAY: {clean_day}"] if selected_day else []) + [
            f"PROJECT: {project['name']}",
            f"EXACT LOCATION: {project['path']}",
            f"DOCUMENTED SYNOPSIS: {project['synopsis']}",
            f"BRANCH / GIT: {project['branch'] or '(none)'} / {project['git_state']}",
            f"FIRST RECORDED GIT WORK: {project.get('first') or '(no Git history)'}",
            f"LATEST CHANGE: {project['latest'] or '(no Git history)'}",
            f"TRACKED FILE COUNT: {project['tracked_file_count']}",
            f"TOP-LEVEL FOLDERS ({project['folder_count']}): {folder_text}",
            f"TOP-LEVEL FILES ({project['top_level_file_count']}): {file_text}",
        ]
        for source_path in source_paths:
            excerpt = _read_excerpt(source_path)
            summary = _source_summary(source_path, excerpt)
            if selected_day is not None:
                summary = f"Changed on {clean_day}; current readable contents: {summary}"
            if (source_path.parent == root
                    and source_path.name.lower().startswith("readme") and excerpt):
                documentation[project["name"]] = _documentation_digest(excerpt)
            resolved = str(source_path)
            if resolved not in seen_paths:
                seen_paths.add(resolved)
                source_rows.append({
                    "file_path": resolved,
                    "name": source_path.name,
                    "summary": summary,
                    "project": project["name"],
                })
            try:
                display = source_path.relative_to(root)
            except ValueError:
                display = source_path
            project_block.append(f"\nSOURCE FILE: {display}\nEXACT PATH: {source_path}\n{excerpt}")
        context_parts.append("\n".join(project_block))

    if projects:
        project_anchors: set[str] = set()
        for project in projects:
            project_anchors.add(project["name"].lower())
            project_anchors.update(
                token for token in re.split(r"[^a-z0-9]+", project["name"].lower())
                if len(token) >= 3
            )
        memory_rows = [
            row for row in memory_rows
            if any(
                anchor in " ".join(str(row[key] or "") for key in row.keys()).lower()
                for anchor in project_anchors
            )
        ]

    entries = [
        _entry_for_source(Path(source["file_path"]), source["summary"], source["project"])
        for source in source_rows
    ]
    for row in memory_rows:
        item = _row_dict(row)
        if item["file_path"] not in seen_paths:
            seen_paths.add(item["file_path"])
            entries.append(item)

    context = "\n\n====================\n\n".join(context_parts)[:_MAX_CONTEXT_CHARS]
    reply: Optional[str] = None
    provider: Optional[str] = None
    vision_reply = False
    image_suffixes = {".png", ".jpg", ".jpeg", ".gif", ".heic", ".webp", ".tiff", ".bmp"}
    if (context and synthesize and selected and selected.is_file()
            and selected.suffix.lower() in image_suffixes):
        try:
            image_b64 = base64.b64encode(selected.read_bytes()).decode("ascii")
        except OSError:
            image_b64 = ""
        if image_b64:
            reply, provider = complete_text(
                "You are the visual researcher inside the Files screen. Answer the user's exact "
                "question about this screenshot using what is visibly present. Read visible text, "
                "describe the interface and state, and connect it to project evidence only when "
                "the supplied context supports that connection. Never invent hidden content. "
                f"\nQUESTION: {clean_query}\nEXACT IMAGE: {selected}\n"
                f"LOCAL PROJECT EVIDENCE:\n{context}",
                image_b64=image_b64,
                image_path=str(selected),
                image_mime=mimetypes.guess_type(str(selected))[0] or "image/png",
            )
            vision_reply = bool(reply)
    elif context and synthesize:
        scoped_instruction = (
            f"The user selected this exact file: {selected}. Focus on its role first.\n"
            if selected else ""
        )
        reply, provider = chat_complete([
            {
                "role": "system",
                "content": (
                    "You are the read-only project researcher inside the Files screen of a "
                    "native Mac app. Use ONLY the supplied local evidence. Do not pretend a "
                    "directory name documents a purpose. Give a substantial, useful breakdown: "
                    "(1) a direct plain-language explanation, (2) how it is structured and how "
                    "its major pieces work together, (3) current Git/work state when supplied, "
                    "and (4) an exact-path evidence list. Clearly label anything not documented. "
                    "This is an explanation request, not a request to change code: do not give an "
                    "implementation plan, recommendations, sample code, next steps, or an offer to "
                    "do more work. Start with '# Project Research' and include the project name and "
                    "exact location. Do not greet, ask the user to wait, or route them to Chat."
                ),
            },
            {
                "role": "user",
                "content": (
                    f"QUESTION: {clean_query}\n{scoped_instruction}\n"
                    f"LOCAL PROJECT EVIDENCE:\n{context}"
                ),
            },
        ])
    deterministic = _fallback_summary(clean_query, projects, source_rows, documentation)
    if reply and not vision_reply:
        lower_reply = reply.lower()
        required = [project["name"].lower() for project in projects]
        required += [project["path"].lower() for project in projects]
        forbidden = (
            "implementation plan", "final deliverable", "let me know if", "next step:",
            "recommendation:", "i've got one ready", "replace `",
        )
        if (not all(value in lower_reply for value in required)
                or any(value in lower_reply for value in forbidden)):
            reply = None
    if reply:
        reply = deterministic + "\n\n## Evidence-backed synthesis\n" + reply
    else:
        reply = deterministic

    return {
        "query": clean_query,
        "date": clean_day or None,
        "summary": reply,
        "provider": provider,
        "project_paths": [project["path"] for project in projects],
        "sources": source_rows,
        "entries": entries[:limit],
        "error": None,
    }


def cmd_research(args: argparse.Namespace) -> None:
    payload = research_query(
        args.query,
        path=getattr(args, "path", None),
        day=getattr(args, "date", None),
        limit=getattr(args, "limit", 40),
        synthesize=not getattr(args, "scan_only", False),
    )
    if getattr(args, "json", False):
        print(json.dumps(payload, ensure_ascii=False))
        return
    print(payload["summary"])
    if payload["sources"]:
        print("\nSources:")
        for source in payload["sources"]:
            print(f"- {source['file_path']}")
