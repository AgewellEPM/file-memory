#!/usr/bin/env python3
from __future__ import annotations

"""Private, key-pinned SSH transport for remote LIST activity collectors."""

import getpass
import hashlib
import json
import os
import plistlib
import re
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import Optional

from file_memory_config import _resolve_base_dir, iso_now

BRIDGE_PORT = 49224
BRIDGE_LABEL = "com.list.activity-bridge"
MACHINE_ID_PATTERN = re.compile(r"[A-Za-z0-9._-]{1,128}")
SAFE_NAME_PATTERN = re.compile(r"[A-Za-z0-9 ._()\[\]-]{1,128}")
_STARTED_PROCESSES: dict[int, subprocess.Popen] = {}


class ActivityBridgeError(RuntimeError):
    pass


def _bridge_dir(base_dir: Optional[Path] = None) -> Path:
    return (base_dir or _resolve_base_dir()) / "activity" / "bridge"


def _run(arguments: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(arguments, check=True, capture_output=True, text=True)


def _keygen(path: Path, comment: str) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if path.exists() and path.with_suffix(path.suffix + ".pub").exists():
        return
    _run([
        "/usr/bin/ssh-keygen", "-q", "-t", "ed25519", "-N", "",
        "-C", comment, "-f", str(path),
    ])
    os.chmod(path, 0o600)
    os.chmod(path.with_suffix(path.suffix + ".pub"), 0o644)


def _receiver_command(machine_id: str, machine_name: str, base_dir: Path) -> str:
    if getattr(sys, "frozen", False):
        arguments = [
            str(Path(sys.executable).resolve()), "--base-dir", str(base_dir),
            "activity", "remote-receive",
        ]
    else:
        arguments = [
            str(Path(sys.executable).resolve()),
            str(Path(__file__).resolve().with_name("file_memory.py")),
            "--base-dir", str(base_dir), "activity", "remote-receive",
        ]
    arguments.extend([
        "--machine-id", machine_id, "--machine-name", machine_name,
        "--platform", "windows",
    ])
    return " ".join(shlex.quote(value) for value in arguments)


def _write_authorized_keys(root: Path) -> Path:
    lines = []
    machines_root = root / "machines"
    if machines_root.is_dir():
        for directory in sorted(machines_root.iterdir(), key=lambda path: path.name):
            if directory.is_symlink() or not directory.is_dir():
                continue
            try:
                metadata = json.loads((directory / "machine.json").read_text(encoding="utf-8"))
                machine_id = str(metadata["machine_id"])
                machine_name = str(metadata["machine_name"])
                public_key = (directory / "client_ed25519.pub").read_text(
                    encoding="utf-8"
                ).strip()
            except (OSError, ValueError, KeyError, TypeError):
                continue
            command = _receiver_command(machine_id, machine_name, root.parent.parent)
            lines.append(
                f'restrict,command="{command}" {public_key}'
            )
    destination = root / "authorized_keys"
    temporary = root / ".authorized_keys.tmp"
    temporary.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
    os.chmod(temporary, 0o600)
    os.replace(temporary, destination)
    return destination


def _write_sshd_config(root: Path, port: int) -> Path:
    config = root / "sshd_config"
    user = getpass.getuser()
    config.write_text(
        "\n".join([
            f"Port {port}",
            "ListenAddress 127.0.0.1",
            "AddressFamily inet",
            f"HostKey {root / 'host_ed25519'}",
            f"AuthorizedKeysFile {root / 'authorized_keys'}",
            f"PidFile {root / 'sshd.pid'}",
            f"AllowUsers {user}",
            "PubkeyAuthentication yes",
            "AuthenticationMethods publickey",
            "PasswordAuthentication no",
            "KbdInteractiveAuthentication no",
            "ChallengeResponseAuthentication no",
            "PermitEmptyPasswords no",
            "PermitRootLogin no",
            "UsePAM no",
            "AllowAgentForwarding no",
            "AllowTcpForwarding no",
            "GatewayPorts no",
            "PermitTunnel no",
            "PermitTTY no",
            "PermitUserEnvironment no",
            "PermitUserRC no",
            "X11Forwarding no",
            "StrictModes yes",
            "MaxAuthTries 3",
            "MaxSessions 4",
            "ClientAliveInterval 30",
            "ClientAliveCountMax 2",
            "LogLevel VERBOSE",
            "Subsystem sftp internal-sftp",
            "",
        ]),
        encoding="utf-8",
    )
    os.chmod(config, 0o600)
    return config


def prepare_bridge_machine(
    machine_id: str,
    machine_name: str,
    *,
    port: int = BRIDGE_PORT,
    base_dir: Optional[Path] = None,
) -> dict:
    if not MACHINE_ID_PATTERN.fullmatch(machine_id):
        raise ActivityBridgeError("machine id must use letters, digits, dot, underscore, or dash")
    if not SAFE_NAME_PATTERN.fullmatch(machine_name):
        raise ActivityBridgeError("machine name contains unsupported characters")
    if not (1024 <= port <= 65535):
        raise ActivityBridgeError("bridge port must be between 1024 and 65535")
    root = _bridge_dir(base_dir)
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(root, 0o700)
    _keygen(root / "host_ed25519", "LIST activity host")
    machine_root = root / "machines" / machine_id
    _keygen(machine_root / "client_ed25519", f"LIST activity {machine_id}")
    metadata = {
        "machine_id": machine_id,
        "machine_name": machine_name,
        "platform": "windows",
        "prepared_at": iso_now(),
    }
    (machine_root / "machine.json").write_text(
        json.dumps(metadata, ensure_ascii=False, sort_keys=True) + "\n", encoding="utf-8"
    )
    os.chmod(machine_root / "machine.json", 0o600)
    _write_authorized_keys(root)
    config = _write_sshd_config(root, port)
    try:
        _run(["/usr/sbin/sshd", "-t", "-f", str(config)])
    except (OSError, subprocess.CalledProcessError) as exc:
        detail = getattr(exc, "stderr", "") or str(exc)
        raise ActivityBridgeError(f"sshd rejected LIST bridge config: {detail.strip()}") from exc
    host_public = (root / "host_ed25519.pub").read_text(encoding="utf-8").split()
    known_hosts = (
        f"[127.0.0.1]:{port},[10.0.2.2]:{port} "
        f"{host_public[0]} {host_public[1]}\n"
    )
    return {
        **metadata,
        "host": "10.0.2.2",
        "host_user": getpass.getuser(),
        "port": port,
        "client_key": str(machine_root / "client_ed25519"),
        "known_hosts": known_hosts,
        "config": str(config),
    }


def _pid(root: Path) -> Optional[int]:
    for name in ("bridge.pid", "sshd.pid"):
        try:
            value = int((root / name).read_text(encoding="utf-8").strip())
            os.kill(value, 0)
            return value
        except (OSError, ValueError):
            continue
    return None


def _port_ready(port: int) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.25):
            return True
    except OSError:
        return False


def bridge_status(*, port: int = BRIDGE_PORT, base_dir: Optional[Path] = None) -> dict:
    root = _bridge_dir(base_dir)
    machines = []
    machines_root = root / "machines"
    if machines_root.is_dir():
        for path in sorted(machines_root.glob("*/machine.json")):
            try:
                machines.append(json.loads(path.read_text(encoding="utf-8")))
            except (OSError, ValueError, TypeError):
                continue
    pid = _pid(root)
    return {
        "running": _port_ready(port),
        "pid": pid,
        "bind": f"127.0.0.1:{port}",
        "guest_endpoint": f"10.0.2.2:{port}",
        "machines": machines,
        "launch_agent_installed": _launch_agent_path().is_file(),
        "root": str(root),
    }


def start_bridge(*, port: int = BRIDGE_PORT, base_dir: Optional[Path] = None) -> dict:
    root = _bridge_dir(base_dir)
    existing = bridge_status(port=port, base_dir=base_dir)
    if existing["running"]:
        return existing
    config = _write_sshd_config(root, port)
    _write_authorized_keys(root)
    _run(["/usr/sbin/sshd", "-t", "-f", str(config)])
    if _port_ready(port):
        raise ActivityBridgeError(f"127.0.0.1:{port} is already owned by another process")
    log = root / "sshd.log"
    process = subprocess.Popen(
        ["/usr/sbin/sshd", "-D", "-f", str(config), "-E", str(log)],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    (root / "bridge.pid").write_text(f"{process.pid}\n", encoding="utf-8")
    os.chmod(root / "bridge.pid", 0o600)
    _STARTED_PROCESSES[process.pid] = process
    for _ in range(30):
        status = bridge_status(port=port, base_dir=base_dir)
        if status["running"]:
            return status
        time.sleep(0.1)
    raise ActivityBridgeError(f"LIST activity bridge failed to listen; inspect {log}")


def stop_bridge(*, port: int = BRIDGE_PORT, base_dir: Optional[Path] = None) -> dict:
    root = _bridge_dir(base_dir)
    pid = _pid(root)
    if pid is not None:
        command = _run(["/bin/ps", "-p", str(pid), "-o", "command="]).stdout
        if "/usr/sbin/sshd" not in command or str(root / "sshd_config") not in command:
            raise ActivityBridgeError("refusing to stop a process not owned by LIST bridge")
        os.kill(pid, signal.SIGTERM)
        for _ in range(30):
            if _pid(root) is None:
                break
            time.sleep(0.1)
        process = _STARTED_PROCESSES.pop(pid, None)
        if process is not None:
            try:
                process.wait(timeout=1)
            except subprocess.TimeoutExpired:
                pass
    try:
        (root / "sshd.pid").unlink()
    except OSError:
        pass
    try:
        (root / "bridge.pid").unlink()
    except OSError:
        pass
    return bridge_status(port=port, base_dir=base_dir)


def _launch_agent_path() -> Path:
    return Path.home() / "Library" / "LaunchAgents" / f"{BRIDGE_LABEL}.plist"


def install_bridge_agent(*, port: int = BRIDGE_PORT, base_dir: Optional[Path] = None) -> Path:
    root = _bridge_dir(base_dir)
    config = _write_sshd_config(root, port)
    _write_authorized_keys(root)
    _run(["/usr/sbin/sshd", "-t", "-f", str(config)])
    destination = _launch_agent_path()
    destination.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "Label": BRIDGE_LABEL,
        "ProgramArguments": [
            "/usr/sbin/sshd", "-D", "-f", str(config), "-E", str(root / "sshd.log")
        ],
        "RunAtLoad": True,
        "KeepAlive": True,
        "ProcessType": "Background",
        "StandardOutPath": str(root / "launch.out.log"),
        "StandardErrorPath": str(root / "launch.err.log"),
    }
    destination.write_bytes(plistlib.dumps(payload))
    os.chmod(destination, 0o600)
    domain = f"gui/{os.getuid()}"
    subprocess.run(["/bin/launchctl", "bootout", domain, str(destination)],
                   capture_output=True)
    _run(["/bin/launchctl", "bootstrap", domain, str(destination)])
    return destination


def uninstall_bridge_agent(*, port: int = BRIDGE_PORT, base_dir: Optional[Path] = None) -> bool:
    destination = _launch_agent_path()
    if not destination.exists():
        return False
    domain = f"gui/{os.getuid()}"
    subprocess.run(["/bin/launchctl", "bootout", domain, str(destination)],
                   capture_output=True)
    destination.unlink()
    stop_bridge(port=port, base_dir=base_dir)
    return True


def build_windows_bundle(
    machine_id: str,
    machine_name: str,
    *,
    port: int = BRIDGE_PORT,
    base_dir: Optional[Path] = None,
) -> Path:
    prepared = prepare_bridge_machine(
        machine_id, machine_name, port=port, base_dir=base_dir
    )
    root = _bridge_dir(base_dir)
    bundle = root / "bundles" / machine_id
    bundle.mkdir(mode=0o700, parents=True, exist_ok=True)
    source_root = Path(__file__).resolve().parent / "deploy" / "windows"
    files = {
        "ListActivityCollector.ps1": source_root / "ListActivityCollector.ps1",
        "Install-ListActivity.ps1": source_root / "Install-ListActivity.ps1",
        "client_ed25519": Path(prepared["client_key"]),
    }
    for name, source in files.items():
        if not source.is_file():
            raise ActivityBridgeError(f"Windows activity component is missing: {source}")
        shutil.copy2(source, bundle / name)
    (bundle / "known_hosts").write_text(prepared["known_hosts"], encoding="utf-8")
    config = {
        "schema": "list.windows-activity-config.v1",
        "machine_id": machine_id,
        "machine_name": machine_name,
        "platform": "windows",
        "host": prepared["host"],
        "host_user": prepared["host_user"],
        "port": port,
        "sample_interval_seconds": 5,
        "delivery_interval_seconds": 15,
    }
    (bundle / "config.json").write_text(
        json.dumps(config, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    manifest_files = {}
    for path in sorted(bundle.iterdir(), key=lambda item: item.name):
        if (
            path.name == "manifest.json"
            or path.name.startswith("install-receipt-")
            or not path.is_file()
        ):
            continue
        manifest_files[path.name] = {
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
            "bytes": path.stat().st_size,
        }
    manifest = {
        "schema": "list.windows-activity-bundle.v1",
        "machine_id": machine_id,
        "created_at": iso_now(),
        "files": manifest_files,
    }
    (bundle / "manifest.json").write_text(
        json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    for path in bundle.iterdir():
        os.chmod(path, 0o600)
    return bundle
