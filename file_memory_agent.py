#!/usr/bin/env python3
from __future__ import annotations

"""LaunchAgent management for always-on file capture.

`file_memory agent install` arms a login-persistent watcher (KeepAlive) so
capture happens continuously without a terminal window — the "installs like
Homebrew, then it just runs" leg of the product.

Privacy: --ai is OPT-IN at install time. An agent watching Desktop/Downloads
with --ai would ship every screenshot (bank statements included) to Google.
"""

import argparse
import plistlib
import subprocess
import sys
from pathlib import Path
from typing import Optional

from file_memory_config import _resolve_base_dir

AGENT_LABEL = "com.filememory.watch"
PROJECT_DIR = Path(__file__).resolve().parent
PYTHON_BIN = "/usr/bin/python3"
DEFAULT_AGENT_PATHS = ["~/Desktop", "~/Downloads"]


def _agent_plist_path() -> Path:
    return Path.home() / "Library" / "LaunchAgents" / f"{AGENT_LABEL}.plist"


def _log_dir() -> Path:
    return _resolve_base_dir() / "logs"


def _gui_domain() -> str:
    import os

    return f"gui/{os.getuid()}"


def build_agent_plist(
    paths: list[str],
    *,
    ai: bool,
    interval: float,
    min_age: float,
    base_dir: Optional[str],
    ai_provider: str = "local",
) -> dict:
    program_args = [
        PYTHON_BIN,
        str(PROJECT_DIR / "file_memory.py"),
        "watch",
        "--auto-capture",
        "--interval",
        str(interval),
        "--min-age",
        str(min_age),
    ]
    for path in paths:
        program_args.extend(["--path", path])
    if ai:
        program_args.extend(["--ai", "--ai-provider", ai_provider])

    log_dir = _log_dir()
    # PYTHONUNBUFFERED: under launchd stdout/stderr are pipes, so Python
    # block-buffers and the logs stay empty until exit — useless for a
    # KeepAlive daemon.
    env = {"PYTHONUNBUFFERED": "1"}
    if base_dir:
        env["FILE_MEMORY_BASE_DIR"] = base_dir
    plist: dict = {
        "Label": AGENT_LABEL,
        "ProgramArguments": program_args,
        "RunAtLoad": True,
        "KeepAlive": True,
        "ProcessType": "Background",
        "StandardOutPath": str(log_dir / "watch.out.log"),
        "StandardErrorPath": str(log_dir / "watch.err.log"),
        "EnvironmentVariables": env,
    }
    return plist


def _launchctl(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["launchctl", *args],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        timeout=15,
    )


def _agent_install(args: argparse.Namespace) -> None:
    raw_paths = args.path or DEFAULT_AGENT_PATHS
    paths = []
    for raw in raw_paths:
        expanded = Path(raw).expanduser().resolve()
        if not expanded.is_dir():
            raise ValueError(f"Watch path is not a directory: {expanded}")
        paths.append(str(expanded))

    ai_provider = getattr(args, "ai_provider", "local")
    if args.ai and ai_provider != "local":
        print(
            "NOTE: --ai with a non-local provider sends new files' content "
            "(including full images) to Google Gemini for metadata. Only "
            "enable this for folders you are comfortable sharing.",
            file=sys.stderr,
        )

    _log_dir().mkdir(parents=True, exist_ok=True)
    plist_path = _agent_plist_path()
    plist_path.parent.mkdir(parents=True, exist_ok=True)
    plist = build_agent_plist(
        paths,
        ai=args.ai,
        interval=args.interval,
        min_age=args.min_age,
        base_dir=args.base_dir,
        ai_provider=ai_provider,
    )
    with open(plist_path, "wb") as handle:
        plistlib.dump(plist, handle)

    # Re-arm cleanly whether or not a previous version was loaded.
    _launchctl("bootout", f"{_gui_domain()}/{AGENT_LABEL}")
    result = _launchctl("bootstrap", _gui_domain(), str(plist_path))
    if result.returncode != 0:
        raise ValueError(
            f"launchctl bootstrap failed ({result.returncode}): {result.stdout.strip()}"
        )

    print(f"Installed and started {AGENT_LABEL}")
    print(f"  watching: {', '.join(paths)}")
    if args.ai:
        print(f"  ai metadata: ON (provider: {ai_provider})")
    else:
        print("  ai metadata: off")
    print(f"  plist: {plist_path}")
    print(f"  logs: {_log_dir()}/watch.out.log, watch.err.log")


def _agent_uninstall(_args: argparse.Namespace) -> None:
    plist_path = _agent_plist_path()
    _launchctl("bootout", f"{_gui_domain()}/{AGENT_LABEL}")
    if plist_path.exists():
        plist_path.unlink()
        print(f"Removed {plist_path}")
    print(f"Stopped {AGENT_LABEL}")


def _agent_status(_args: argparse.Namespace) -> None:
    plist_path = _agent_plist_path()
    if not plist_path.exists():
        print("Agent not installed (no plist). Run: file_memory.py agent install")
        return

    print(f"Plist: {plist_path}")
    result = _launchctl("print", f"{_gui_domain()}/{AGENT_LABEL}")
    if result.returncode != 0:
        print("Agent installed but NOT loaded. Run: file_memory.py agent install")
        return
    state = next(
        (line.strip() for line in result.stdout.splitlines() if "state =" in line),
        "state = unknown",
    )
    pid = next(
        (line.strip() for line in result.stdout.splitlines() if "pid =" in line),
        None,
    )
    print(f"Loaded: {state}" + (f" | {pid}" if pid else ""))

    err_log = _log_dir() / "watch.err.log"
    if err_log.exists():
        tail = err_log.read_text().splitlines()[-5:]
        if tail:
            print("Recent stderr:")
            for line in tail:
                print(f"  {line}")


LAUNCHER_SPECS = {
    "mcp": ("FileMemory-MCP.command", 'file_memory_mcp.py "$@"'),
    "repl": ("FileMemory-REPL.command", "file_memory.py repl"),
    "ui": ("FileMemory-Search.command", "file_memory.py ui"),
}


def generate_launcher(kind: str) -> str:
    """Launcher text with THIS checkout's project dir baked in.

    Generated at install time (not committed) so copies work from anywhere
    — Desktop, Dock — on the machine that generated them, while the repo
    itself carries no user-specific paths."""
    _name, invocation = LAUNCHER_SPECS[kind]
    return (
        "#!/usr/bin/env bash\n"
        f"# Generated by file_memory for this checkout; regenerate after moving\n"
        f"# the project: python3 file_memory.py launcher --dest <dir>\n"
        f"cd {shlex_quote(str(PROJECT_DIR))}\n"
        f"exec {PYTHON_BIN} {invocation}\n"
    )


def shlex_quote(value: str) -> str:
    import shlex

    return shlex.quote(value)


def cmd_launcher(args: argparse.Namespace) -> None:
    dest = Path(args.dest).expanduser().resolve()
    if not dest.is_dir():
        raise ValueError(f"Destination is not a directory: {dest}")
    kinds = args.kind or list(LAUNCHER_SPECS)
    unknown = [k for k in kinds if k not in LAUNCHER_SPECS]
    if unknown:
        raise ValueError(
            f"Unknown launcher kind(s): {', '.join(unknown)} (valid: {', '.join(LAUNCHER_SPECS)})"
        )
    for kind in kinds:
        name, _invocation = LAUNCHER_SPECS[kind]
        target = dest / name
        target.write_text(generate_launcher(kind))
        target.chmod(0o755)
        print(f"Wrote {target}")


def cmd_bar(args: argparse.Namespace) -> None:
    """Build (if stale) and launch the List menu bar app."""
    bar_dir = PROJECT_DIR / "bar"
    sources = list(bar_dir.glob("*.swift")) + [bar_dir / "build-filememory-bar.sh"]
    app = bar_dir / "List.app"
    binary = app / "Contents" / "MacOS" / "List"

    needs_build = (
        getattr(args, "rebuild", False)
        or not binary.exists()
        or any(source.stat().st_mtime > binary.stat().st_mtime for source in sources)
    )
    if needs_build:
        print("Building List…")
        result = subprocess.run(
            ["bash", str(bar_dir / "build-filememory-bar.sh")],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            timeout=180,
        )
        if result.returncode != 0:
            raise ValueError(f"List build failed:\n{result.stdout}")
        print(result.stdout.strip())

    from file_memory_activity import install_bundled_collector, sync_project_watch_roots

    sync_project_watch_roots()
    try:
        install_bundled_collector(app)
    except ValueError as exc:
        # Hardened automation shells can be denied launchctl bootstrap even
        # for the logged-in user. The GUI registers the bundled service itself
        # and has a signed in-process keepalive fallback, so launch LIST instead
        # of leaving the user with a dead tracker.
        print(f"Collector LaunchAgent deferred to List: {exc}")
    subprocess.run(["open", str(app)], check=False, timeout=15)
    print("List launched — look for the List icon in the menu bar.")


def cmd_agent(args: argparse.Namespace) -> None:
    actions = {
        "install": _agent_install,
        "uninstall": _agent_uninstall,
        "status": _agent_status,
    }
    actions[args.action](args)
