"""Stop abandoned local IsolatedTester gateways without touching live clients.

Only the current user's exact combined gateway and its two known backends are
eligible. The persistent workspace owner, test apps, VMs and other MCP servers
are never selected. No file-memory database or external service is involved.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import shlex
import signal
import subprocess
import time
from dataclasses import dataclass
from typing import Dict, Optional


@dataclass(frozen=True)
class ProcessIdentity:
    pid: int
    parent: int
    uid: int
    started: str
    state: str
    command: str


def _snapshot(pid: Optional[int] = None) -> Dict[int, ProcessIdentity]:
    selection = ["-p", str(pid)] if pid is not None else ["-ax"]
    try:
        result = subprocess.run(
            ["/bin/ps"] + selection
            + ["-o", "pid=,ppid=,uid=,lstart=,state=,command="],
            capture_output=True, text=True, timeout=10, check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ValueError("Could not inspect IsolatedTester processes: %s" % exc) from exc
    if result.returncode and not (pid is not None and result.returncode == 1 and not result.stderr.strip()):
        raise ValueError("Process inspection failed: %s" % result.stderr.strip())
    processes = {}
    for line in result.stdout.splitlines():
        fields = line.split(None, 9)
        if len(fields) != 10:
            continue
        try:
            process = ProcessIdentity(
                int(fields[0]), int(fields[1]), int(fields[2]),
                " ".join(fields[3:8]), fields[8], fields[9],
            )
        except ValueError:
            continue
        if not process.state.startswith("Z"):
            processes[process.pid] = process
    return processes


def _role(process: ProcessIdentity, home: Path) -> Optional[str]:
    try:
        args = shlex.split(process.command)
    except ValueError:
        return None
    if args == [str(home / ".local/bin/isolated-mcp")]:
        return "native"
    if len(args) not in (2, 3) or Path(args[0]).name != "node":
        return None
    if len(args) == 3 and args[2] != "--read-only":
        return None
    source = home / "tinky-vision-mcp/src"
    if args[1] == str(source / "isolated-system.mjs"):
        return "gateway"
    if args[1] == str(source / "server.mjs"):
        return "vision"
    return None


def _same_process(expected: ProcessIdentity, current: Optional[ProcessIdentity], roots: set) -> bool:
    if current is None:
        return False
    # A backend may be adopted by launchd after its gateway exits. PID reuse,
    # changed commands, another UID and other parent changes are refused.
    return (
        (expected.pid, expected.uid, expected.started, expected.command)
        == (current.pid, current.uid, current.started, current.command)
        and (current.parent == expected.parent
             or (expected.parent in roots and current.parent == 1))
    )


def _inventory(processes: dict, home: Path, uid: int):
    gateways = [p for p in processes.values() if p.uid == uid and _role(p, home) == "gateway"]
    roots = {p.pid for p in gateways if p.parent == 1}
    targets = {p.pid: p for p in processes.values() if p.uid == uid and (
        p.pid in roots or (p.parent in roots and _role(p, home) in {"native", "vision"})
    )}
    return gateways, roots, targets


def reset_isolated_tester(*, dry_run: bool = False) -> dict:
    gateways, roots, targets = _inventory(_snapshot(), Path.home(), os.getuid())
    report = {
        "ok": True, "dry_run": dry_run,
        "abandoned_connections": len(roots), "candidate_processes": len(targets),
        "active_connections_preserved": len(gateways) - len(roots),
        "stopped_processes": 0, "remaining_pids": [], "skipped_pids": [], "errors": [],
    }
    if dry_run or not targets:
        return report

    def send(pid: int, number: int) -> None:
        try:
            current = _snapshot(pid).get(pid)
            if current is None:
                return
            if not _same_process(targets[pid], current, roots):
                if pid not in report["skipped_pids"]:
                    report["skipped_pids"].append(pid)
                return
            os.kill(pid, number)
        except ProcessLookupError:
            pass
        except (OSError, ValueError) as exc:
            report["errors"].append("PID %s: %s" % (pid, exc))

    def remaining() -> dict:
        now = _snapshot()
        return {pid: p for pid, p in targets.items() if _same_process(p, now.get(pid), roots)}

    def wait_for_exit(seconds: float) -> dict:
        deadline = time.monotonic() + seconds
        while True:
            alive = remaining()
            if not alive or time.monotonic() >= deadline:
                return alive
            time.sleep(0.1)

    # Give the gateway its own graceful session-finalization path first.
    for pid in sorted(roots):
        send(pid, signal.SIGTERM)
    alive = wait_for_exit(6)
    for pid in sorted(alive):
        send(pid, signal.SIGTERM)
    alive = wait_for_exit(2)
    for pid in sorted(alive):
        send(pid, signal.SIGKILL)
    alive = wait_for_exit(2)
    report["remaining_pids"] = sorted(alive)
    report["stopped_processes"] = len(targets) - len(alive) - len(report["skipped_pids"])
    report["ok"] = not (alive or report["errors"] or report["skipped_pids"])
    return report


def cmd_reset_isolated_tester(args) -> None:
    if getattr(args, "automatic", False):
        from file_memory_isolated_status import isolated_tester_status
        status = isolated_tester_status()
        if not status["reset_recommended"]:
            print(json.dumps({"ok": True, "automatic_skipped": True,
                              "abandoned_connections": 0, "stopped_processes": 0,
                              "remaining_pids": [], "skipped_pids": [], "errors": []}))
            return
    result = reset_isolated_tester(dry_run=args.dry_run)
    if args.json:
        print(json.dumps(result))
    elif args.dry_run:
        print("%s abandoned connection(s), %s process(es); %s active connection(s) preserved."
              % (result["abandoned_connections"], result["candidate_processes"],
                 result["active_connections_preserved"]))
    else:
        print("Stopped %s abandoned IsolatedTester process(es); %s remaining."
              % (result["stopped_processes"], len(result["remaining_pids"])))
