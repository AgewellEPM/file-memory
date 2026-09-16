#!/usr/bin/env python3
"""Calendar-day aggregation for signed Perslis VM session seals."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from _helpers import BaseDirTestCase
from file_memory_vm_usage import load_vm_usage


class VMUsageTestCase(BaseDirTestCase):
    def _manifest(self, root: Path, name: str, **values) -> None:
        directory = root / name
        directory.mkdir(parents=True)
        payload = {
            "schema": "perslis.session-seal.bundle.v2",
            "session_id": name,
            "target": values.pop("target", "win11"),
            "started_at": values.pop("started_at"),
            "ended_at": values.pop("ended_at"),
            "terminal_state": "materialized",
            "frames": [{"bundle_path": "frames/one.png"}],
            "video": {"bundle_path": "session.mp4"},
        }
        payload.update(values)
        (directory / "manifest.json").write_text(json.dumps(payload), encoding="utf-8")

    def test_sessions_split_across_local_calendar_days(self) -> None:
        root = self.tmp / "session-seals"
        self._manifest(
            root, "session-a", target="win11",
            started_at="2026-08-26T23:30:00",
            ended_at="2026-08-27T00:30:00",
        )
        self._manifest(
            root, "session-b", target="win98",
            started_at="2026-08-26T10:00:00",
            ended_at="2026-08-26T10:10:00",
        )

        first = load_vm_usage("2026-08-26", root=root)
        self.assertEqual(first["total_sessions"], 2)
        self.assertEqual(first["total_seconds"], 30 * 60 + 10 * 60)
        by_machine = {item["system_id"]: item for item in first["machines"]}
        self.assertEqual(by_machine["win11"]["seconds"], 30 * 60)
        self.assertEqual(by_machine["win98"]["sessions"], 1)

        second = load_vm_usage("2026-08-27", root=root)
        self.assertEqual(second["total_sessions"], 1)
        self.assertEqual(second["total_seconds"], 30 * 60)
        self.assertEqual(second["machines"][0]["system_id"], "win11")

    def test_invalid_or_unsealed_directories_are_ignored(self) -> None:
        root = self.tmp / "session-seals"
        bad = root / "bad"
        bad.mkdir(parents=True)
        (bad / "manifest.json").write_text("not json", encoding="utf-8")
        (root / "unfinished").mkdir()
        payload = load_vm_usage("2026-08-26", root=root)
        self.assertEqual(payload["sessions"], [])
        self.assertEqual(payload["machines"], [])


if __name__ == "__main__":
    unittest.main()
