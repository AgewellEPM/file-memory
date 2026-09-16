#!/usr/bin/env python3
from __future__ import annotations

"""Health checks for file_memory.

`file_memory.py doctor` is the first thing to run when something looks
wrong — and the first thing to paste into a bug report. Every check prints
one line; exit code is 1 if any hard check fails.
"""

import argparse
import os
import platform
import shutil
import subprocess
import sys
from pathlib import Path

from file_memory_config import (
    FILE_MEMORY_VERSION,
    _resolve_base_dir,
)

_TTY = sys.stdout.isatty()


def _neon(code: str, text: str) -> str:
    return f"\033[{code}m{text}\033[0m" if _TTY else text


OK = _neon("96", "✓")    # neon cyan
BAD = _neon("91", "✗")   # hot red
WARN = _neon("95", "!")  # neon pink


class _Report:
    def __init__(self) -> None:
        self.failures = 0
        self.warnings = 0

    def ok(self, label: str, detail: str = "") -> None:
        print(f"  {OK} {label}" + (f" — {detail}" if detail else ""))

    def warn(self, label: str, detail: str = "") -> None:
        self.warnings += 1
        print(f"  {WARN} {label}" + (f" — {detail}" if detail else ""))

    def fail(self, label: str, detail: str = "") -> None:
        self.failures += 1
        print(f"  {BAD} {label}" + (f" — {detail}" if detail else ""))


def _check_runtime(report: _Report) -> None:
    version = ".".join(str(part) for part in sys.version_info[:3])
    if sys.version_info >= (3, 9):
        report.ok(f"python {version}")
    else:
        report.fail(f"python {version}", "3.9+ required")
    if platform.system() == "Darwin":
        report.ok(f"macOS {platform.mac_ver()[0]}")
    else:
        report.warn(f"platform {platform.system()}", "Finder tags / agent / bar are macOS-only")


def _check_storage(report: _Report) -> None:
    base = _resolve_base_dir()
    try:
        base.mkdir(parents=True, exist_ok=True)
        probe = base / ".doctor_probe"
        probe.write_text("ok")
        probe.unlink()
        report.ok(f"base dir writable ({base})")
    except OSError as exc:
        report.fail(f"base dir {base}", str(exc))
        return

    try:
        from file_memory_storage import ensure_db

        conn = ensure_db()
        entries = conn.execute("SELECT COUNT(*) AS c FROM entries").fetchone()["c"]
        files = conn.execute("SELECT COUNT(*) AS c FROM files").fetchone()["c"]
        mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
        report.ok(f"catalog opens ({entries} entries, {files} indexed files, journal={mode})")
    except Exception as exc:
        report.fail("catalog.sqlite", str(exc))


def _check_ai(report: _Report) -> None:
    from file_memory_ai import _model_is_vision, _ollama_list_models

    models = _ollama_list_models()
    if not models:
        report.warn("ollama not reachable", "local AI metadata disabled (install/start Ollama)")
    else:
        vision = [m["name"] for m in models if _model_is_vision(m)]
        if vision:
            report.ok(f"ollama up, vision model: {vision[0]}")
        else:
            report.warn(
                f"ollama up ({len(models)} models) but none vision-capable",
                "image metadata will fall back (e.g. `ollama pull qwen3-vl`)",
            )
    from file_memory_providers import provider_status
    from file_memory_config import load_config

    ready = [p["name"] for p in provider_status() if p["ready"]]
    default = load_config().get("ai_provider")
    if ready:
        report.ok(
            f"AI providers ready: {', '.join(ready)}"
            + (f" (default: {default})" if default else " (auto: local preferred)")
        )
    else:
        report.warn("no AI providers available", "run: file_memory.py models")


def _check_folder_access(report: _Report) -> None:
    for name in ("Desktop", "Downloads", "Documents"):
        folder = Path.home() / name
        if not folder.is_dir():
            continue
        try:
            with os.scandir(folder) as it:
                next(it, None)
            report.ok(f"~/{name} readable")
        except PermissionError:
            report.fail(
                f"~/{name} NOT readable (macOS TCC)",
                "grant Full Disk Access to python3 in System Settings",
            )
        except OSError as exc:
            report.warn(f"~/{name}", str(exc))


def _check_spotlight(report: _Report) -> None:
    try:
        proc = subprocess.run(
            ["mdutil", "-s", "/System/Volumes/Data"],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=5,
        )
    except (FileNotFoundError, subprocess.TimeoutExpired):
        report.warn("spotlight status unknown")
        return
    if "enabled" in proc.stdout.lower():
        report.ok("spotlight indexing enabled (Finder tags searchable)")
    else:
        report.warn(
            "spotlight indexing disabled",
            "tags invisible to Cmd+Space until `sudo mdutil -i on /System/Volumes/Data`",
        )


def _check_agent(report: _Report) -> None:
    from file_memory_agent import AGENT_LABEL, _agent_plist_path, _gui_domain, _log_dir

    plist = _agent_plist_path()
    if not plist.exists():
        report.warn("capture agent not installed", "run: file_memory.py agent install")
        return
    try:
        proc = subprocess.run(
            ["launchctl", "print", f"{_gui_domain()}/{AGENT_LABEL}"],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            timeout=10,
        )
    except (FileNotFoundError, subprocess.TimeoutExpired):
        report.warn("launchctl unavailable")
        return
    if proc.returncode != 0:
        report.fail("agent installed but not loaded", "run: file_memory.py agent install")
        return
    state = next((l.strip() for l in proc.stdout.splitlines() if "state =" in l), "state unknown")
    report.ok(f"capture agent loaded ({state})")

    err_log = _log_dir() / "watch.err.log"
    if err_log.exists():
        errors = [l for l in err_log.read_text().splitlines() if "ERROR" in l]
        if errors:
            report.warn(f"agent log has {len(errors)} ERROR line(s)", errors[-1][:110])


def _check_tracker(report: _Report) -> None:
    from file_memory_activity import activity_status
    from file_memory_storage import ensure_db

    conn = ensure_db()
    status = activity_status(conn)
    launch = status["launch_agent"]
    today = status["today"]
    if launch["state"] not in {"running", "active"}:
        report.fail("native activity collector is not running",
                    "run: file_memory.py activity install")
        return
    report.ok(f"native activity collector running (pid {launch['pid']})")
    if today["collector_status"] != "healthy":
        report.warn("collector evidence is not current", today["collector_message"])
    else:
        report.ok(
            f"activity coverage {today['coverage_percent']:.1f}%",
            f"{today['observed_seconds']}s observed · {today['unknown_seconds']}s unknown",
        )
    missing = today.get("missing_permissions", [])
    if missing:
        report.warn("collector permissions missing", ", ".join(missing))
    unavailable = today.get("unavailable_roots", [])
    if unavailable:
        report.warn("activity roots not yet watching", ", ".join(unavailable[:3]))


def _check_bar(report: _Report) -> None:
    if shutil.which("swiftc"):
        report.ok("swiftc available (menu bar app buildable)")
    else:
        report.warn("swiftc missing", "menu bar app needs Xcode Command Line Tools")


def cmd_doctor(args: argparse.Namespace) -> None:
    print(f"file_memory {FILE_MEMORY_VERSION} — doctor\n")
    report = _Report()
    _check_runtime(report)
    _check_storage(report)
    _check_ai(report)
    if os.environ.get("LIST_APP_STORE") == "1":
        report.ok("App Store sandbox active", "folder access is managed by List")
        report.ok("background activity policy", "managed by the in-app consent control")
    else:
        _check_folder_access(report)
        _check_spotlight(report)
        _check_agent(report)
        _check_tracker(report)
        _check_bar(report)

    print()
    if report.failures:
        print(f"{BAD} {report.failures} failure(s), {report.warnings} warning(s)")
        raise SystemExit(1)
    print(f"{OK} healthy ({report.warnings} warning(s))")
