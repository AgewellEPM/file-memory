#!/usr/bin/env python3
from __future__ import annotations

"""One-shot, digest-pinned Windows activity collector installation server."""

import hashlib
import json
import os
import secrets
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Optional
from urllib.parse import parse_qs, urlparse

from file_memory_activity_bridge import build_windows_bundle
from file_memory_config import _resolve_base_dir, iso_now

INSTALL_PORT = 49323
INSTALL_SCHEMA = "list.windows-activity-install.v1"
MAX_RECEIPT_BYTES = 32_768


class WindowsActivityInstallError(RuntimeError):
    pass


def _digest(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def render_bootstrap(bundle: Path, nonce: str, port: int = INSTALL_PORT) -> bytes:
    if len(nonce) != 32 or any(character not in "0123456789abcdef" for character in nonce):
        raise WindowsActivityInstallError("invalid install nonce")
    payloads = {
        path.name: path.read_bytes() for path in bundle.iterdir()
        if path.is_file() and not path.name.startswith("install-receipt-")
    }
    required = {
        "manifest.json", "Install-ListActivity.ps1", "ListActivityCollector.ps1",
        "config.json", "client_ed25519", "known_hosts",
    }
    if not required.issubset(payloads):
        raise WindowsActivityInstallError("Windows activity bundle is incomplete")
    digests = {name: _digest(value) for name, value in payloads.items()}
    machine_id = json.loads(payloads["manifest.json"])["machine_id"]
    file_rows = ",\n    ".join(
        f"@{{ Name = '{name}'; SHA256 = '{digests[name]}' }}"
        for name in sorted(payloads)
    )
    script = rf"""Set-StrictMode -Version 2.0
$ErrorActionPreference = 'Stop'
$Base = 'http://10.0.2.2:{port}/v1'
$Nonce = '{nonce}'
$Stage = Join-Path $env:TEMP ('list-activity-' + $Nonce)
$Files = @(
    {file_rows}
)
try {{
  [void](New-Item -ItemType Directory -Force -Path $Stage)
  foreach ($File in $Files) {{
    $Target = Join-Path $Stage $File.Name
    Invoke-WebRequest -UseBasicParsing -Uri "$Base/file/$($File.Name)?nonce=$Nonce" -OutFile $Target -TimeoutSec 10
    $Actual = (Get-FileHash -LiteralPath $Target -Algorithm SHA256).Hash.ToLowerInvariant()
    if ($Actual -cne $File.SHA256) {{ throw "LIST activity payload digest mismatch: $($File.Name)" }}
  }}
  $InstallOutput = (& powershell.exe -NoLogo -NoProfile -NonInteractive -ExecutionPolicy Bypass `
    -File (Join-Path $Stage 'Install-ListActivity.ps1') -BundlePath $Stage 2>&1 | Out-String).Trim()
  $InstallCode = $LASTEXITCODE
  if ($InstallCode -ne 0) {{ throw "LIST activity installer exited $InstallCode`n$InstallOutput" }}
  $Receipt = @{{ schema = '{INSTALL_SCHEMA}'; nonce = $Nonce; state = 'ready'; machine_id = '{machine_id}'; installed_at = [DateTimeOffset]::Now.ToString('o') }}
  Invoke-RestMethod -Method Post -Uri "$Base/receipt?nonce=$Nonce" -ContentType 'application/json' -Body ($Receipt | ConvertTo-Json -Compress) -TimeoutSec 5 | Out-Null
}} catch {{
  $Receipt = @{{ schema = '{INSTALL_SCHEMA}'; nonce = $Nonce; state = 'failed'; machine_id = '{machine_id}'; error = ($_ | Out-String).Trim() }}
  try {{ Invoke-RestMethod -Method Post -Uri "$Base/receipt?nonce=$Nonce" -ContentType 'application/json' -Body ($Receipt | ConvertTo-Json -Compress) -TimeoutSec 5 | Out-Null }} catch {{}}
  throw
}} finally {{
  Remove-Item -LiteralPath $Stage -Recurse -Force -ErrorAction SilentlyContinue
}}
"""
    return script.replace("\n", "\r\n").encode("utf-8")


def _handler(
    bundle: Path, nonce: str, receipt_path: Path, port: int
) -> type[BaseHTTPRequestHandler]:
    payloads = {
        path.name: path.read_bytes() for path in bundle.iterdir()
        if path.is_file() and not path.name.startswith("install-receipt-")
    }
    bootstrap = render_bootstrap(bundle, nonce, port)

    class Handler(BaseHTTPRequestHandler):
        def _send(self, status: int, body: bytes, content_type: str) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(body)

        def _authorized(self) -> bool:
            return parse_qs(urlparse(self.path).query).get("nonce") == [nonce]

        def do_GET(self) -> None:  # noqa: N802
            if not self._authorized():
                self._send(403, b"forbidden\n", "text/plain")
                return
            path = urlparse(self.path).path
            if path == "/v1/bootstrap.ps1":
                self._send(200, bootstrap, "text/plain; charset=utf-8")
                return
            name = path.removeprefix("/v1/file/")
            if path.startswith("/v1/file/") and name in payloads:
                self._send(200, payloads[name], "application/octet-stream")
                return
            self._send(404, b"not found\n", "text/plain")

        def do_POST(self) -> None:  # noqa: N802
            try:
                if not self._authorized() or urlparse(self.path).path != "/v1/receipt":
                    raise ValueError("forbidden")
                length = int(self.headers.get("Content-Length", "0"))
                if not 1 <= length <= MAX_RECEIPT_BYTES:
                    raise ValueError("invalid receipt length")
                receipt = json.loads(self.rfile.read(length).decode("utf-8"))
                if (
                    not isinstance(receipt, dict)
                    or receipt.get("schema") != INSTALL_SCHEMA
                    or receipt.get("nonce") != nonce
                    or receipt.get("state") not in {"ready", "failed"}
                ):
                    raise ValueError("invalid receipt")
                temporary = receipt_path.with_suffix(".tmp")
                temporary.write_text(
                    json.dumps(receipt, ensure_ascii=False, sort_keys=True) + "\n",
                    encoding="utf-8",
                )
                os.chmod(temporary, 0o600)
                os.replace(temporary, receipt_path)
                self._send(200, b'{"accepted":true}\n', "application/json")
            except (OSError, ValueError, UnicodeDecodeError, json.JSONDecodeError) as exc:
                self._send(400, (str(exc) + "\n").encode(), "text/plain")

        def log_message(self, _format: str, *_args: object) -> None:
            return

    return Handler


def serve_windows_install(
    machine_id: str,
    machine_name: str,
    *,
    port: int = INSTALL_PORT,
    timeout: int = 120,
    base_dir: Optional[Path] = None,
) -> dict:
    if port != INSTALL_PORT:
        raise WindowsActivityInstallError("Windows installation uses reserved port 49323")
    base = base_dir or _resolve_base_dir()
    bundle = build_windows_bundle(machine_id, machine_name, base_dir=base)
    nonce = secrets.token_hex(16)
    receipt_path = bundle / f"install-receipt-{nonce}.json"
    server = ThreadingHTTPServer(
        ("127.0.0.1", port), _handler(bundle, nonce, receipt_path, port)
    )
    worker = threading.Thread(
        target=server.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True
    )
    worker.start()
    command = (
        '$p="$env:TEMP\\list-activity-bootstrap.ps1";'
        f'iwr -UseBasicParsing "http://10.0.2.2:{port}/v1/bootstrap.ps1?nonce={nonce}" -OutFile $p;'
        'powershell -NoProfile -ExecutionPolicy Bypass -File $p'
    )
    print(json.dumps({
        "state": "waiting", "machine_id": machine_id, "port": port,
        "nonce": nonce, "powershell": command,
    }, ensure_ascii=False), flush=True)
    try:
        deadline = time.monotonic() + max(10, timeout)
        while time.monotonic() < deadline:
            try:
                receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
                if receipt.get("nonce") == nonce:
                    if receipt.get("state") != "ready":
                        raise WindowsActivityInstallError(
                            f"Windows collector install failed: {receipt.get('error')}"
                        )
                    return {**receipt, "served_at": iso_now()}
            except FileNotFoundError:
                pass
            time.sleep(0.2)
        raise WindowsActivityInstallError("Windows did not return an installation receipt")
    finally:
        server.shutdown()
        server.server_close()
        worker.join(timeout=2)
