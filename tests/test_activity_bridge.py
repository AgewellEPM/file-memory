#!/usr/bin/env python3
from __future__ import annotations

import getpass
import json
import os
import socket
import subprocess
import sys
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

PROJECT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_DIR))

from _helpers import BaseDirTestCase  # noqa: E402
from file_memory_activity import ingest_spool  # noqa: E402
from file_memory_activity_bridge import (  # noqa: E402
    bridge_status, prepare_bridge_machine, start_bridge, stop_bridge,
)
from file_memory_storage import ensure_db  # noqa: E402


class TestActivityBridge(BaseDirTestCase):
    def test_key_pinned_forced_command_delivers_only_attested_machine(self) -> None:
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        base = self.tmp / "base"
        with mock.patch.dict(os.environ, {"FILE_MEMORY_BASE_DIR": str(base)}):
            prepared = prepare_bridge_machine(
                "legacy.win11", "Windows 11", port=port, base_dir=base
            )
            known_hosts = base / "activity" / "bridge" / "test-known-hosts"
            known_hosts.write_text(prepared["known_hosts"], encoding="utf-8")
            try:
                status = start_bridge(port=port, base_dir=base)
                self.assertTrue(status["running"])
                now = datetime.now().isoformat()
                payload = json.dumps({
                    "schema": "list.activity-batch.v1",
                    "events": [{
                        "event_uuid": "bridge-event", "event_type": "snapshot",
                        "occurred_at": now, "instance_id": "win-collector",
                        "machine_id": "spoofed", "app": "Notepad", "idle_seconds": 0,
                    }],
                    "heartbeat": {
                        "instance_id": "win-collector", "started_at": now,
                        "observed_at": now, "status": "running",
                    },
                })
                delivered = subprocess.run([
                    "/usr/bin/ssh", "-T", "-F", "/dev/null", "-p", str(port),
                    "-i", prepared["client_key"], "-o", "IdentitiesOnly=yes",
                    "-o", "StrictHostKeyChecking=yes",
                    "-o", f"UserKnownHostsFile={known_hosts}",
                    "-o", "BatchMode=yes", "-o", "ConnectTimeout=3",
                    f"{getpass.getuser()}@127.0.0.1", "list-activity-v1",
                ], input=payload, text=True, capture_output=True, timeout=10)
                self.assertEqual(delivered.returncode, 0, delivered.stderr)
                conn = ensure_db()
                self.assertEqual(ingest_spool(conn)["imported"], 1)
                row = conn.execute(
                    "SELECT machine_id,machine_name,platform FROM activity_events "
                    "WHERE event_uuid='bridge-event'"
                ).fetchone()
                self.assertEqual(tuple(row), ("legacy.win11", "Windows 11", "windows"))
            finally:
                stop_bridge(port=port, base_dir=base)
            self.assertFalse(bridge_status(port=port, base_dir=base)["running"])


if __name__ == "__main__":
    unittest.main()
