#!/usr/bin/env python3
from __future__ import annotations

"""Type LIST's fixed one-shot installer into the active GhostBridge Win11 guest.

This helper never launches, resets, or stops a VM and accepts no arbitrary
guest command. It validates GhostBridge's exact run identity, uses its owned
QMP keyboard implementation, and only types the nonce-bound LIST bootstrap.
"""

import argparse
import json
import os
import re
import socket
import sys
from pathlib import Path

DEFAULT_RUN_STATE = Path.home() / ".ghostbridge/vms/windows11-power-terminal/run.json"
DEFAULT_CONTROLLER = (
    Path.home() / "GhostBridge-MacStandardStreamControllerV2"
    / "Tools/Windows11PowerTerminalController"
)
INSTALL_PORT = 49323


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--nonce", required=True)
    parser.add_argument("--run-state", type=Path, default=DEFAULT_RUN_STATE)
    parser.add_argument(
        "--controller-root", type=Path,
        default=Path(os.environ.get("GHOSTBRIDGE_CONTROLLER_ROOT", DEFAULT_CONTROLLER)),
    )
    args = parser.parse_args()
    if re.fullmatch(r"[0-9a-f]{32}", args.nonce) is None:
        raise SystemExit("LIST activity install nonce is invalid")
    state = json.loads(args.run_state.read_text(encoding="utf-8"))
    if (
        state.get("schema") != "perslis.windows11-arm64-direct-builder.v2"
        or state.get("run_id") != "windows11-power-terminal"
        or state.get("state") != "running"
        or state.get("qemu_status") != "running"
        or state.get("network_proof") != "qemu-user-mode-nat-no-host-forward"
    ):
        raise SystemExit("GhostBridge Windows 11 run identity is not eligible")
    qemu_pid = int(state.get("qemu_pid") or 0)
    if qemu_pid <= 0:
        raise SystemExit("GhostBridge Windows 11 QEMU pid is unavailable")
    try:
        os.kill(qemu_pid, 0)
    except OSError as exc:
        raise SystemExit("GhostBridge Windows 11 QEMU process is not alive") from exc
    try:
        with socket.create_connection(("127.0.0.1", INSTALL_PORT), timeout=1):
            pass
    except OSError as exc:
        raise SystemExit("LIST one-shot installer is not listening on reserved port 49323") from exc

    sys.path.insert(0, str(args.controller_root))
    from kist_repl_bridge import QMPKeyboardClient, _fresh_terminal  # type: ignore

    qmp_socket = Path(state["qmp_socket"])
    command = (
        '$p="$env:TEMP\\list-activity-bootstrap.ps1";'
        f'iwr -UseBasicParsing "http://10.0.2.2:{INSTALL_PORT}/v1/bootstrap.ps1?nonce={args.nonce}" -OutFile $p;'
        'powershell -NoProfile -ExecutionPolicy Bypass -File $p'
    )
    with QMPKeyboardClient(qmp_socket) as qmp:
        name = qmp.command("query-name")
        status = qmp.command("query-status")
        if name.get("name") != state["run_id"] or status.get("status") != "running":
            raise SystemExit("GhostBridge guest identity changed before bootstrap")
        _fresh_terminal(qmp)
        qmp.type_text(command)
        qmp.press("ret")
    print(json.dumps({
        "schema": "list.windows-activity-bootstrap-dispatch.v1",
        "run_id": state["run_id"],
        "qemu_pid": qemu_pid,
        "nonce": args.nonce,
        "state": "dispatched",
    }, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
