#!/usr/bin/env python3
"""Peel journal bridge — push what LIST saw you do into your perslis.com journal.

    file_memory.py peel connect <token>       store the device token from perslis.com/peel/account, verify it
    file_memory.py peel sync [--since ISO] [--dry-run] [--verbose]
    file_memory.py peel status
    file_memory.py peel disconnect
    file_memory.py peel agent install|uninstall|status   (launchd, every 15 minutes)

What leaves the Mac is COMPACT and DERIVED, never the raw 5-second stream:
one row per closed 15-minute bucket per project ("Edited 4 files in
kist-site"), per app ("Xcode · 12 min"), per shell directory ("6 commands in
kist-site (git, npm)"), plus one row per Claude Code session, git commit and
capture. Only buckets that have CLOSED (end < now − 2 min) are sent, so the
server's dedupe (source|at|kind|text|project) makes every re-run a no-op, and
a cursor in ~/.file_memory/peel/state.json means each sync reads only what is
new.

Reads LIST's stores READ-ONLY: the catalog is opened with mode=ro + query_only
and the spool is read after the loader's byte offset (the events the catalog
has not loaded yet). Nothing here writes to the catalog or the spool. The
device token lives in LIST's secrets directory (0600) and can only push
observations — it can read nothing from the account.
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import plistlib
import sqlite3
import subprocess
import sys
import urllib.error
import urllib.request
from collections import defaultdict
from pathlib import Path
from typing import Iterable, Optional

from file_memory_config import _resolve_base_dir

DEFAULT_BASE_URL = "https://www.perslis.com"
SOURCE = "list-desktop"
TOKEN_PREFIX = "peel_dt_"
BUCKET_MIN = 15
CLOSE_GRACE_S = 120                   # a bucket is closed this long after its end
FIRST_RUN_LOOKBACK_H = 24
MAX_LOOKBACK_DAYS = 7
SNAPSHOT_INTERVAL_S = 5               # the collector samples the front app every 5 s
MIN_APP_SECONDS = 60
MAX_APPS_PER_BUCKET = 4
MAX_FILE_REFS = 5
BULK_FILES = 200                      # more distinct files than this in one bucket is a process, not a person
TERMINAL_IDLE_MIN = 30                # a Claude Code session is over once it has been quiet this long
SPOOL_TAIL_BYTES_NO_OFFSET = 32 * 1024 * 1024
SPOOL_MAX_BYTES = 128 * 1024 * 1024
BATCH = 200
PUSHED_HASHES_KEPT = 1000
AGENT_LABEL = "com.list.peel-sync"
UTC = dt.timezone.utc


# ───────────── paths, token, state ─────────────

def secrets_dir() -> Path:
    override = os.environ.get("LIST_SECRETS_DIR")
    return Path(override) if override else Path.home() / "Library" / "Application Support" / "LIST" / "Secrets"


def token_path() -> Path:
    return secrets_dir() / "peel-device-token"


def state_path() -> Path:
    return _resolve_base_dir() / "peel" / "state.json"


def base_url() -> str:
    return (os.environ.get("PEEL_BASE_URL") or DEFAULT_BASE_URL).rstrip("/")


def load_token() -> Optional[str]:
    env = os.environ.get("PEEL_DEVICE_TOKEN", "").strip()
    if env:
        return env
    try:
        raw = token_path().read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        return None
    return raw or None


def save_token(token: str) -> None:
    p = token_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(p.parent, 0o700)
    except OSError:
        pass
    fd = os.open(str(p), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(token + "\n")
    os.chmod(p, 0o600)


def load_state() -> dict:
    try:
        data = json.loads(state_path().read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (FileNotFoundError, ValueError):
        return {}


def save_state(state: dict) -> None:
    p = state_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(state, indent=1, sort_keys=True), encoding="utf-8")
    os.replace(tmp, p)


# ───────────── time ─────────────

def _iso_utc(t: dt.datetime) -> str:
    return t.astimezone(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def local_naive_to_utc(s: str) -> Optional[dt.datetime]:
    """The catalog stores host-local time with no offset (YYYY-MM-DDTHH:MM:SS[.mmm])."""
    try:
        t = dt.datetime.fromisoformat(s[:26])
    except (ValueError, TypeError):
        return None
    if t.tzinfo is None:
        t = t.astimezone()                      # interpret as the host's local time
    return t.astimezone(UTC)


def spool_utc(s: str) -> Optional[dt.datetime]:
    """The spool stores UTC with a Z suffix."""
    try:
        t = dt.datetime.fromisoformat(s.replace("Z", "+00:00"))
    except (ValueError, TypeError, AttributeError):
        return None
    return t.astimezone(UTC) if t.tzinfo else t.replace(tzinfo=UTC)


def bucket_start(t: dt.datetime) -> dt.datetime:
    m = (t.minute // BUCKET_MIN) * BUCKET_MIN
    return t.replace(minute=m, second=0, microsecond=0)


def closed_before(now: dt.datetime) -> dt.datetime:
    """Buckets ending at or before this instant are closed."""
    return now - dt.timedelta(seconds=CLOSE_GRACE_S)


# ───────────── reading LIST (read-only) ─────────────

def _catalog_path() -> Path:
    return _resolve_base_dir() / "catalog.sqlite"


def open_catalog_ro() -> Optional[sqlite3.Connection]:
    p = _catalog_path()
    if not p.exists():
        return None
    conn = sqlite3.connect(f"file:{p}?mode=ro", uri=True, timeout=5)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA query_only = ON")
    return conn


def catalog_events(conn: sqlite3.Connection, start: dt.datetime, end: dt.datetime) -> list[dict]:
    """activity_events rows in [start, end) — occurred_at is local-naive, so the
    SQL window is widened by a day each side and filtered exactly in Python."""
    lo = (start - dt.timedelta(days=1)).astimezone().replace(tzinfo=None).isoformat()
    hi = (end + dt.timedelta(days=1)).astimezone().replace(tzinfo=None).isoformat()
    try:
        rows = conn.execute(
            "SELECT event_uuid, source, event_type, occurred_at, app, doc_path, project_path, window_title, "
            "       inferred, payload FROM activity_events WHERE occurred_at >= ? AND occurred_at < ? "
            "ORDER BY occurred_at", (lo, hi)).fetchall()
    except sqlite3.OperationalError:
        return []
    out = []
    for r in rows:
        at = local_naive_to_utc(r["occurred_at"] or "")
        if at is None or not (start <= at < end):
            continue
        try:
            payload = json.loads(r["payload"]) if r["payload"] else {}
        except ValueError:
            payload = {}
        out.append({"uuid": r["event_uuid"], "source": r["source"] or "", "type": r["event_type"] or "", "at": at,
                    "app": r["app"], "doc_path": r["doc_path"], "project_path": r["project_path"],
                    "window_title": r["window_title"], "inferred": bool(r["inferred"]),
                    "payload": payload if isinstance(payload, dict) else {}})
    return out


def catalog_entries(conn: sqlite3.Connection, start: dt.datetime, end: dt.datetime) -> list[dict]:
    try:
        rows = conn.execute("SELECT id, file_path, summary, saved_at FROM entries WHERE saved_at >= ? ORDER BY saved_at",
                            ((start - dt.timedelta(days=1)).astimezone().replace(tzinfo=None).isoformat(),)).fetchall()
    except sqlite3.OperationalError:
        return []
    out = []
    for r in rows:
        at = local_naive_to_utc(r["saved_at"] or "")
        if at is not None and start <= at < end:
            out.append({"id": r["id"], "file_path": r["file_path"] or "", "summary": r["summary"] or "", "at": at})
    return out


def spool_offset(conn: Optional[sqlite3.Connection], spool: Path) -> Optional[int]:
    if conn is None:
        return None
    try:
        row = conn.execute("SELECT byte_offset FROM activity_ingest_state WHERE stream_path = ?", (str(spool),)).fetchone()
    except sqlite3.OperationalError:
        return None
    return int(row[0]) if row else None


_GIT_ROOT_CACHE: dict[str, Optional[str]] = {}


def project_root_of(path: Optional[str]) -> Optional[str]:
    """Nearest ancestor holding .git — what the loader would have filled into project_path."""
    if not path:
        return None
    d = os.path.dirname(path)
    walk = []
    while d and d != "/":
        if d in _GIT_ROOT_CACHE:
            root = _GIT_ROOT_CACHE[d]
            break
        walk.append(d)
        if os.path.isdir(os.path.join(d, ".git")):
            root = d
            break
        d = os.path.dirname(d)
    else:
        root = None
    for w in walk:
        _GIT_ROOT_CACHE[w] = root
    return root


def spool_events(spool: Path, offset: Optional[int], start: dt.datetime, end: dt.datetime,
                 known: set) -> list[dict]:
    """list-native rows the catalog has not loaded yet: read from the loader's
    byte offset (or the last 32 MB when no offset is known), bounded."""
    if not spool.exists():
        return []
    size = spool.stat().st_size
    begin = offset if offset is not None and 0 <= offset <= size else max(0, size - SPOOL_TAIL_BYTES_NO_OFFSET)
    if size - begin > SPOOL_MAX_BYTES:
        begin = size - SPOOL_MAX_BYTES
    out = []
    with open(spool, "rb") as f:
        if begin:
            f.seek(begin - 1)
            if f.read(1) != b"\n":
                f.readline()                    # landed mid-line (a tail cut); the loader's offset is line-aligned
        else:
            f.seek(0)
        for line in f:
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if not isinstance(row, dict) or row.get("source") != "list-native":
                continue
            at = spool_utc(row.get("occurred_at") or "")
            if at is None or not (start <= at < end):
                continue
            uuid = row.get("event_uuid")
            if uuid in known:
                continue
            payload = row.get("payload") if isinstance(row.get("payload"), dict) else {}
            doc = row.get("doc_path")
            out.append({"uuid": uuid, "source": "list-native", "type": row.get("event_type") or "", "at": at,
                        "app": row.get("app"), "doc_path": doc, "project_path": project_root_of(doc),
                        "window_title": row.get("window_title"), "inferred": False, "payload": payload})
    return out


# ───────────── deriving observations ─────────────

NOISE_PREFIXES = ("/private/", "/tmp/", "/var/", "/System/", "/Library/", "/Applications/")
NOISE_PARTS = {"node_modules", "Library", "Caches", "DerivedData", ".git", "__pycache__", ".venv", "venv", "target", "build", "dist"}
TEMP_MARKERS = (".tmp", ".swp", ".part", ".crdownload", "~")


def is_noise_path(path: Optional[str]) -> bool:
    """Files nobody edits by hand: system/app/cache trees, hidden dirs, build output."""
    if not path or path.startswith(NOISE_PREFIXES):
        return True
    return any(part in NOISE_PARTS or (part.startswith(".") and part not in (".", "..")) for part in path.split("/")[:-1])


def is_temp_name(path: str) -> bool:
    base = os.path.basename(path)
    return any(m in base for m in TEMP_MARKERS if m != "~") or base.endswith("~") or base.startswith(".")


def project_label(path: Optional[str], root: Optional[str]) -> Optional[str]:
    """The git root's name, else the first folder under the home directory (Downloads, Documents…)."""
    if root:
        return _name(root) or None
    home = str(Path.home()).rstrip("/") + "/"
    if path and path.startswith(home):
        first = path[len(home):].split("/")[0]
        return first or None
    return None


def _name(path: Optional[str]) -> str:
    return os.path.basename(path.rstrip("/")) if path else ""


def _rel(path: str, root: Optional[str]) -> str:
    if root and path.startswith(root.rstrip("/") + "/"):
        return path[len(root.rstrip("/")) + 1:]
    return os.path.basename(path)


def derive(events: Iterable[dict], entries: Iterable[dict], *, until: dt.datetime) -> list[dict]:
    """Events (any source) + captures → compact observations, closed buckets only, oldest first."""
    files: dict[tuple, dict] = {}
    apps: dict[tuple, float] = defaultdict(float)
    shells: dict[tuple, dict] = {}
    singles: list[dict] = []
    for e in events:
        at, t, src = e["at"], e["type"], e["source"]
        b = bucket_start(at)
        if t == "file_changed" and not e["inferred"]:
            p = e.get("doc_path") or ""
            if is_noise_path(p):
                continue
            root = e.get("project_path") or project_root_of(p)
            label = project_label(p, root)
            key = (b, label or "")
            slot = files.setdefault(key, {"count": 0, "paths": [], "seen": set(), "root": root})
            slot["count"] += 1
            if p and p not in slot["seen"]:
                slot["seen"].add(p)
                if len(slot["paths"]) < MAX_FILE_REFS and not is_temp_name(p):
                    slot["paths"].append(_rel(p, root))
        elif t in ("snapshot", "app_activated") and e.get("app"):
            apps[(b, e["app"])] += SNAPSHOT_INTERVAL_S if t == "snapshot" else 0.0
            if t == "app_activated":
                apps[(b, e["app"])] += 0.0          # presence only; seconds come from snapshots
        elif t == "command_start" and src == "list-shell":
            cwd = e.get("doc_path") or ""
            key = (b, cwd)
            slot = shells.setdefault(key, {"count": 0, "words": []})
            slot["count"] += 1
            cmd = str(e["payload"].get("command") or "")
            word = cmd.split(" · ")[0].split(" ")[0][:24]
            if word and word not in slot["words"] and len(slot["words"]) < 5:
                slot["words"].append(word)
        elif src == "list-terminal" and e["inferred"]:
            p = e["payload"]
            project, branch, summary = str(p.get("project") or _name(e.get("project_path")) or "?"), str(p.get("branch") or ""), str(p.get("summary") or "").strip()
            last = spool_utc(str(p.get("last_ts") or "")) or at
            if last + dt.timedelta(minutes=TERMINAL_IDLE_MIN) > until:
                continue                        # the session may still be going; its summary will change
            text = f"Claude Code in {project}" + (f" ({branch})" if branch else "") + (f": {summary}" if summary else "")
            singles.append({"at": last, "kind": "terminal", "text": text[:400], "project": project,
                            "refs": [], "meta": {"messages": p.get("human_messages"), "tool_uses": p.get("tool_uses")}})
        elif src == "list-reconstruction" and e["payload"].get("basis") == "git":
            p = e["payload"]
            repo = _name(e.get("project_path")) or "repo"
            text = f"Committed to {repo}: {str(p.get('subject') or '').strip()}"
            singles.append({"at": at, "kind": "commit", "text": text[:400], "project": repo,
                            "refs": [str(p.get("commit") or "")[:12]] if p.get("commit") else [], "meta": {}})
    out: list[dict] = []
    for (b, label), slot in files.items():
        if b + dt.timedelta(minutes=BUCKET_MIN) > until:
            continue
        project = label or None
        n_files = len(slot["seen"])
        bulk = n_files > BULK_FILES                 # a checkout, a build, a capture loop — not hand editing
        text = (f"{n_files} files changed in {project or 'other folders'} (bulk, likely automated)" if bulk else
                f"Edited {n_files} file{'s' if n_files != 1 else ''} in {project or 'other folders'}")
        out.append({"at": b, "kind": "files", "text": text, "project": project, "refs": slot["paths"],
                    "meta": {"count": slot["count"], "files": n_files, "repo": bool(slot["root"]), "bucket_minutes": BUCKET_MIN}})
    per_bucket: dict[dt.datetime, list] = defaultdict(list)
    for (b, app), secs in apps.items():
        if secs >= MIN_APP_SECONDS and b + dt.timedelta(minutes=BUCKET_MIN) <= until:
            per_bucket[b].append((secs, app))
    for b, lst in per_bucket.items():
        for secs, app in sorted(lst, reverse=True)[:MAX_APPS_PER_BUCKET]:
            out.append({"at": b, "kind": "app", "text": f"{app} · {int(round(secs / 60))} min", "project": None, "refs": [],
                        "meta": {"seconds": int(secs), "bucket_minutes": BUCKET_MIN}})
    for (b, cwd), slot in shells.items():
        if b + dt.timedelta(minutes=BUCKET_MIN) > until:
            continue
        where = _name(cwd) or "shell"
        words = ", ".join(slot["words"])
        text = f"{slot['count']} command{'s' if slot['count'] != 1 else ''} in {where}" + (f" ({words})" if words else "")
        out.append({"at": b, "kind": "shell", "text": text, "project": _name(project_root_of(cwd + "/x")) or where,
                    "refs": [], "meta": {"count": slot["count"], "bucket_minutes": BUCKET_MIN}})
    for c in entries:
        if c["at"] >= until:
            continue
        text = f"Captured {_name(c['file_path']) or 'a file'}" + (f": {c['summary'][:300]}" if c["summary"] else "")
        out.append({"at": c["at"], "kind": "capture", "text": text[:400], "project": _name(project_root_of(c["file_path"])) or None,
                    "refs": [_name(c["file_path"])] if c["file_path"] else [], "meta": {"entry_id": c["id"]}})
    out.extend(s for s in singles if s["at"] < until)
    out.sort(key=lambda o: o["at"])
    for o in out:
        o["at"] = _iso_utc(o["at"])
    return out


def _fingerprint(o: dict) -> str:
    return hashlib.sha256("|".join([SOURCE, o["at"], o["kind"], o["text"], o.get("project") or ""]).encode()).hexdigest()[:24]


# ───────────── talking to Peel ─────────────

def api(path: str, token: str, body: Optional[dict] = None, *, opener=None) -> tuple[int, dict]:
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(base_url() + path, data=data, method="POST" if data else "GET",
                                 headers={"Authorization": "Bearer " + token, "Content-Type": "application/json",
                                          "User-Agent": "LIST-peel-bridge/1"})
    open_ = opener or urllib.request.urlopen
    try:
        with open_(req, timeout=60) as r:
            raw = r.read()
            return r.status, (json.loads(raw) if raw else {})
    except urllib.error.HTTPError as e:
        raw = e.read()
        try:
            return e.code, json.loads(raw)
        except ValueError:
            return e.code, {"error": raw.decode("utf-8", "replace")[:200]}


def push(observations: list[dict], token: str, *, opener=None, verbose=False) -> dict:
    stats = {"batches": 0, "accepted": 0, "duplicates": 0, "rejected": 0, "error": None}
    for i in range(0, len(observations), BATCH):
        chunk = observations[i:i + BATCH]
        status, body = api("/api/me?op=observations", token, {"source": SOURCE, "observations": chunk}, opener=opener)
        stats["batches"] += 1
        if status == 200:
            stats["accepted"] += int(body.get("accepted") or 0)
            stats["duplicates"] += int(body.get("duplicates") or 0)
            stats["rejected"] += int(body.get("rejected_total") or 0)
            if verbose and body.get("rejected"):
                for rej in body["rejected"]:
                    print(f"  rejected #{rej.get('index')}: {rej.get('reason')}", file=sys.stderr)
            continue
        stats["error"] = f"HTTP {status}: {body.get('error') or body.get('code') or 'unknown'}"
        if status == 401:
            stats["error"] += " — the device token was revoked; reconnect from perslis.com/peel/account"
        break
    return stats


# ───────────── the sync ─────────────

def collect(start: dt.datetime, end: dt.datetime) -> tuple[list[dict], list[dict], dict]:
    conn = open_catalog_ro()
    info = {"catalog": conn is not None, "catalog_rows": 0, "spool_rows": 0, "spool_offset": None}
    events, entries = [], []
    try:
        if conn is not None:
            events = catalog_events(conn, start, end)
            entries = catalog_entries(conn, start, end)
            info["catalog_rows"] = len(events)
        spool = _resolve_base_dir() / "activity" / "activity-events.jsonl"
        offset = spool_offset(conn, spool)
        info["spool_offset"] = offset
        tail = spool_events(spool, offset, start, end, {e["uuid"] for e in events})
        info["spool_rows"] = len(tail)
        events.extend(tail)
    finally:
        if conn is not None:
            conn.close()
    return events, entries, info


def sync(*, since: Optional[str] = None, dry_run: bool = False, verbose: bool = False, now: Optional[dt.datetime] = None,
         opener=None) -> dict:
    now = now or dt.datetime.now(UTC)
    token = load_token()
    if not token and not dry_run:
        raise ValueError("not connected — run: file_memory.py peel connect <token>  (token from perslis.com/peel/account)")
    state = load_state()
    until = closed_before(now)
    if since:
        start = spool_utc(since) or local_naive_to_utc(since)
        if start is None:
            raise ValueError("--since must be an ISO timestamp")
    elif state.get("cursor_at"):
        start = spool_utc(state["cursor_at"]) or now - dt.timedelta(hours=FIRST_RUN_LOOKBACK_H)
    else:
        start = now - dt.timedelta(hours=FIRST_RUN_LOOKBACK_H)
    start = max(start, now - dt.timedelta(days=MAX_LOOKBACK_DAYS))
    start = bucket_start(start)                # re-derive the bucket the cursor sits in, whole
    events, entries, info = collect(start, until)
    derived = derive(events, entries, until=until)
    pushed = set(state.get("pushed") or [])
    fresh = [o for o in derived if _fingerprint(o) not in pushed]
    result = {"window": [_iso_utc(start), _iso_utc(until)], "events": len(events), "captures": len(entries),
              "derived": len(derived), "new": len(fresh), "dry_run": dry_run, **info}
    if dry_run:
        result["observations"] = fresh
        return result
    if fresh:
        stats = push(fresh, token, opener=opener, verbose=verbose)
        result.update(stats)
        if stats["error"]:
            return result
        pushed.update(_fingerprint(o) for o in fresh)
    # everything derivable up to `until` has been sent: the next run starts at the bucket holding `until`
    state.update({"cursor_at": _iso_utc(bucket_start(until)), "last_sync_at": _iso_utc(now),
                  "pushed": sorted(pushed)[-PUSHED_HASHES_KEPT:],
                  "last_result": {k: v for k, v in result.items() if k != "observations"}})
    save_state(state)
    return result


# ───────────── CLI ─────────────

def _agent_plist(interval: int) -> dict:
    base = _resolve_base_dir()
    return {"Label": AGENT_LABEL,
            "ProgramArguments": [sys.executable, str(Path(__file__).resolve().parent / "file_memory.py"), "peel", "sync"],
            "EnvironmentVariables": {"PYTHONUNBUFFERED": "1", "FILE_MEMORY_BASE_DIR": str(base)},
            "StartInterval": max(300, int(interval)), "RunAtLoad": True, "ProcessType": "Background", "LowPriorityIO": True,
            "StandardOutPath": str(base / "logs" / "peel-sync.out.log"),
            "StandardErrorPath": str(base / "logs" / "peel-sync.err.log")}


def cmd_peel(args: argparse.Namespace) -> None:
    action = getattr(args, "action", "status")
    if action == "connect":
        token = (args.token or "").strip()
        if not token.startswith(TOKEN_PREFIX) or len(token) < 30:
            raise ValueError("that is not a Peel device token (it starts with peel_dt_ and is shown once on the account page)")
        if getattr(args, "base_url", None):
            os.environ["PEEL_BASE_URL"] = args.base_url
        status, body = api("/api/me?op=health", token)
        if status != 200:
            raise ValueError(f"the token was refused ({status}: {body.get('error') or body.get('code')})")
        save_token(token)
        who = body.get("email") or "your account"
        print(f"Connected to {base_url()} as {who} (device: {body.get('device') or 'LIST Desktop'}).")
        print(f"Token stored at {token_path()} (0600). Next: file_memory.py peel sync   or   peel agent install")
        return
    if action == "disconnect":
        try:
            token_path().unlink()
            print("Token forgotten on this Mac. Revoke it on perslis.com/peel/account → Connected devices as well.")
        except FileNotFoundError:
            print("No token stored.")
        return
    if action == "sync":
        if not load_token() and not getattr(args, "dry_run", False):
            # The launchd agent may be armed before the token exists: say so once per run, exit clean.
            print("peel sync: not connected yet — run: file_memory.py peel connect <token>  (perslis.com/peel/account → Connected devices)")
            return
        result = sync(since=getattr(args, "since", None), dry_run=getattr(args, "dry_run", False),
                      verbose=getattr(args, "verbose", False))
        if result["dry_run"]:
            print(json.dumps(result, indent=1))
            return
        line = (f"peel sync {result['window'][0]} → {result['window'][1]}: {result['events']} events, "
                f"{result['captures']} captures → {result['derived']} observations, {result['new']} new")
        if result.get("batches"):
            line += f"; pushed {result['accepted']} accepted, {result['duplicates']} duplicates, {result['rejected']} rejected"
        if result.get("error"):
            line += f"; ERROR {result['error']}"
        print(line)
        if result.get("error"):
            raise SystemExit(1)
        return
    if action == "agent":
        domain = f"gui/{os.getuid()}"
        plist_path = Path.home() / "Library" / "LaunchAgents" / f"{AGENT_LABEL}.plist"
        sub = getattr(args, "agent_action", "status")
        if sub == "install":
            if not load_token():
                print("note: no device token yet — the agent will idle until you run: file_memory.py peel connect <token>")
            (_resolve_base_dir() / "logs").mkdir(parents=True, exist_ok=True)
            plist_path.parent.mkdir(parents=True, exist_ok=True)
            with open(plist_path, "wb") as handle:
                plistlib.dump(_agent_plist(getattr(args, "interval", 900)), handle)
            subprocess.run(["launchctl", "bootout", f"{domain}/{AGENT_LABEL}"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15)
            res = subprocess.run(["launchctl", "bootstrap", domain, str(plist_path)], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=15)
            if res.returncode != 0:
                raise ValueError(f"launchctl bootstrap failed: {res.stdout.strip()}")
            print(f"Peel sync armed: every {max(300, int(getattr(args, 'interval', 900)))} s → {base_url()}")
            return
        if sub == "uninstall":
            subprocess.run(["launchctl", "bootout", f"{domain}/{AGENT_LABEL}"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15)
            if plist_path.exists():
                plist_path.unlink()
            print("Peel sync disarmed.")
            return
        res = subprocess.run(["launchctl", "print", f"{domain}/{AGENT_LABEL}"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=15)
        print("Peel sync agent: " + ("installed and loaded" if plist_path.exists() and res.returncode == 0 else
                                     "installed but not loaded" if plist_path.exists() else "not installed"))
        return
    # status
    state = load_state()
    print(f"Site:      {base_url()}")
    print(f"Token:     {'stored at ' + str(token_path()) if load_token() else 'NOT connected (peel connect <token>)'}")
    print(f"Last sync: {state.get('last_sync_at') or 'never'}   cursor: {state.get('cursor_at') or '—'}")
    last = state.get("last_result") or {}
    if last:
        print(f"Last run:  {last.get('events')} events → {last.get('derived')} observations, {last.get('new')} new, "
              f"{last.get('accepted', 0)} accepted" + (f", ERROR {last['error']}" if last.get("error") else ""))
    print(f"Catalog:   {_catalog_path()} ({'present' if _catalog_path().exists() else 'missing'})")
