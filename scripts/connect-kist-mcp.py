#!/usr/bin/env python3
"""Install or probe LIST's read-only MCP connection in Kist's user config."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import stat
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def connection(base: Path) -> dict:
    return {"command": "/usr/bin/python3", "args": ["-B", str(ROOT / "list_kist_mcp.py"),
            "--base-dir", str(base.expanduser().absolute())], "computerUse": False}


def install(config: Path, base: Path) -> dict:
    config = config.expanduser().absolute()
    parent = config.parent.lstat()
    if not stat.S_ISDIR(parent.st_mode) or parent.st_uid != os.getuid() or parent.st_mode & 0o022:
        raise ValueError("MCP config parent must be an owned directory not writable by others")
    raw = b""
    if config.exists() or config.is_symlink():
        info = config.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o022 or info.st_size > 1024 * 1024:
            raise ValueError("Refusing unsafe MCP config")
        raw = config.read_bytes()
    data = json.loads(raw) if raw else {"mcpServers": {}}
    if not isinstance(data, dict) or not isinstance(data.get("mcpServers"), dict):
        raise ValueError("Expected an object with mcpServers")
    expected = connection(base)
    existing = data["mcpServers"].get("list")
    if existing is not None and existing != expected:
        raise ValueError("A different LIST MCP connection exists; refusing to replace it")
    if existing == expected:
        return {"connected": True, "changed": False, "server": "list"}
    data["mcpServers"]["list"] = expected
    backup = None
    if raw:
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        backup = config.with_name(config.name + ".before-list-" + stamp)
        fd = os.open(str(backup), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as handle:
            handle.write(raw)
            handle.flush()
            os.fsync(handle.fileno())
    fd, temporary = tempfile.mkstemp(prefix=".list-mcp-", dir=str(config.parent))
    try:
        with os.fdopen(fd, "w") as handle:
            json.dump(data, handle, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        # Do not overwrite a concurrent user/config-manager update.
        if (config.read_bytes() if config.exists() else b"") != raw:
            raise ValueError("MCP config changed during connection setup; retry after reviewing it")
        os.replace(temporary, config)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    return {"connected": True, "changed": True, "server": "list", "config": str(config),
            "backup": str(backup) if backup else None}


def probe(base: Path, project: Path) -> dict:
    requests = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-03-26"}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "status", "arguments": {}}},
        {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "recent_observations", "arguments": {"project_root": str(project.resolve()), "limit": 24}}},
    ]
    item = connection(base)
    process = subprocess.run([item["command"], *item["args"]],
                             input="".join(json.dumps(row) + "\n" for row in requests),
                             text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=15,
                             env={key: value for key, value in os.environ.items() if key in {"HOME", "PATH", "LANG", "LC_ALL", "TZ", "TMPDIR"}})
    if process.returncode:
        raise ValueError("LIST MCP child failed with exit {}".format(process.returncode))
    replies = {row["id"]: row for row in (json.loads(line) for line in process.stdout.splitlines())}
    if set(replies) != {1, 2, 3, 4} or any("error" in row for row in replies.values()):
        raise ValueError("LIST MCP probe did not receive four successful protocol replies")
    names = sorted(row["name"] for row in replies[2]["result"]["tools"])
    if names != ["recent_observations", "status"]:
        raise ValueError("LIST MCP tool surface differs from the read-only contract")
    observed = replies[4]["result"]["structuredContent"]
    for row in observed["observations"]:
        if row["authority"] != "advisory" or row["executable"] is not False or row["actor_attribution"] != "unknown":
            raise ValueError("LIST observation authority boundary mismatch")
        if hashlib.sha256(row["summary"].encode()).hexdigest() != row["content_sha256"]:
            raise ValueError("LIST observation content digest mismatch")
    return {"probe_passed": True, "child_exited": True, "tools": names,
            "status": replies[3]["result"]["structuredContent"],
            "project": observed["project_root"], "observations": observed["status"]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--install", action="store_true", help="Add only the LIST entry to Kist's user MCP config")
    parser.add_argument("--config", type=Path, default=Path.home() / ".mcp.json")
    parser.add_argument("--base-dir", type=Path, default=Path.home() / ".file_memory")
    parser.add_argument("--project-root", type=Path, required=True)
    args = parser.parse_args()
    try:
        # Prove the exact adapter works before changing the config.
        result = probe(args.base_dir, args.project_root)
        if args.install:
            result["connection"] = install(args.config, args.base_dir)
        print(json.dumps(result, indent=2))
    except (ValueError, OSError, subprocess.TimeoutExpired) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
