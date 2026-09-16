#!/usr/bin/env python3
from __future__ import annotations

import os
import plistlib
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from unittest import mock

PROJECT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_DIR))

from _helpers import BaseDirTestCase  # noqa: E402
import file_memory_recovery as recovery  # noqa: E402
import file_memory_recovery_service as service  # noqa: E402
from file_memory_activity import record_event  # noqa: E402
from file_memory_storage import ensure_db  # noqa: E402


class TestRecoveryService(BaseDirTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.env = dict(
            os.environ,
            GIT_AUTHOR_NAME="LIST Test",
            GIT_AUTHOR_EMAIL="list@example.invalid",
            GIT_COMMITTER_NAME="LIST Test",
            GIT_COMMITTER_EMAIL="list@example.invalid",
        )
        self.clean = self._repo("clean")
        self.dirty = self._repo("dirty")
        (self.dirty / "tracked.txt").write_text("worktree\n")
        (self.dirty / "draft.txt").write_bytes(b"draft\x00")
        self.conn = ensure_db()

    def _git(self, repo: Path, *args: str) -> bytes:
        return subprocess.run(
            ["/usr/bin/git", "-C", str(repo), *args], env=self.env,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True,
        ).stdout

    def _repo(self, name: str) -> Path:
        repo = self.tmp / name
        repo.mkdir()
        self._git(repo, "init", "-q", "--initial-branch=main")
        (repo / "tracked.txt").write_text("committed\n")
        self._git(repo, "add", "tracked.txt")
        self._git(repo, "commit", "-qm", "initial")
        return repo

    def _source_state(self, repo: Path) -> tuple[bytes, bytes, bytes, bytes]:
        return (
            self._git(repo, "rev-parse", "HEAD"),
            self._git(repo, "symbolic-ref", "--short", "HEAD"),
            (repo / ".git" / "index").read_bytes(),
            self._git(repo, "status", "--porcelain=v1", "-z"),
        )

    def test_only_dirty_repo_is_checkpointed_and_source_is_unchanged(self) -> None:
        before_clean = self._source_state(self.clean)
        before_dirty = self._source_state(self.dirty)
        now = datetime.fromisoformat("2026-09-01T12:00:00-04:00")

        payload = service.run_automatic_checkpoints(
            self.conn, repos=[self.clean, self.dirty], now=now,
        )

        self.assertTrue(payload["ok"])
        self.assertEqual(payload["repos_scanned"], 2)
        self.assertEqual(payload["clean_repos"], 1)
        self.assertEqual(payload["dirty_repos"], 1)
        self.assertEqual(payload["checkpoints_created"], 1)
        self.assertEqual(before_clean, self._source_state(self.clean))
        self.assertEqual(before_dirty, self._source_state(self.dirty))
        rows = recovery.list_checkpoints(self.conn, self.dirty)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["reason"], "automatic autosave")

    def test_repeat_dirty_tree_deduplicates_and_bad_repo_does_not_abort(self) -> None:
        now = datetime.fromisoformat("2026-09-01T12:00:00-04:00")
        service.run_automatic_checkpoints(self.conn, repos=[self.dirty], now=now)
        payload = service.run_automatic_checkpoints(
            self.conn, repos=[self.tmp / "missing", self.dirty], now=now,
        )
        self.assertFalse(payload["ok"])
        self.assertEqual(payload["deduplicated"], 1)
        self.assertEqual(payload["checkpoints_created"], 0)
        self.assertEqual(len(payload["errors"]), 1)
        self.assertEqual(len(recovery.list_checkpoints(self.conn, self.dirty)), 1)

    def test_semantic_activity_labels_do_not_fail_automatic_recovery(self) -> None:
        observed_at = datetime.now().astimezone()
        for index, project in enumerate([
            str(self.dirty), "LinkedIn", "Terminal session",
        ]):
            record_event(
                self.conn,
                "window_observed",
                event_uuid=f"recovery-activity-{index}",
                occurred_at=observed_at,
                project_path=project,
            )

        with mock.patch.object(service, "registered_repos", return_value=[]), \
             mock.patch.object(service, "discover_active_projects", return_value=[]):
            payload = service.run_automatic_checkpoints(self.conn, now=observed_at)

        self.assertTrue(payload["ok"])
        self.assertEqual(payload["errors"], [])
        self.assertEqual(payload["repos_scanned"], 1)
        self.assertEqual(payload["dirty_repos"], 1)
        self.assertEqual(payload["checkpoints_created"], 1)
        self.assertEqual(
            Path(payload["results"][0]["project"]).resolve(),
            self.dirty.resolve(),
        )

    def test_launch_agent_is_periodic_one_shot_with_private_base(self) -> None:
        payload = service._plist(300, self.tmp / "base")
        self.assertTrue(payload["RunAtLoad"])
        self.assertEqual(payload["StartInterval"], 300)
        self.assertNotIn("KeepAlive", payload)
        self.assertEqual(payload["ProgramArguments"][-5:], [
            "recovery", "automatic", "--supervisor", "launch_agent", "--json",
        ])
        self.assertEqual(payload["EnvironmentVariables"]["FILE_MEMORY_BASE_DIR"],
                         str(self.tmp / "base"))
        encoded = plistlib.dumps(payload)
        self.assertIn(service.SERVICE_LABEL.encode(), encoded)

    def test_status_reports_running_gui_timer_when_launchd_is_unavailable(self) -> None:
        service._write_heartbeat({
            "ok": True,
            "supervisor": "app_timer",
            "completed_at": datetime.now().astimezone().isoformat(timespec="seconds"),
            "errors": [],
        })
        missing_plist = self.tmp / "missing-recovery.plist"
        launchctl_result = subprocess.CompletedProcess(
            ["launchctl", "print"], returncode=113, stdout="not found",
        )
        with mock.patch.object(service, "_plist_path", return_value=missing_plist), \
             mock.patch.object(service, "_launchctl", return_value=launchctl_result), \
             mock.patch.object(service, "_list_app_pid", return_value=4242):
            status = service.service_status()

        self.assertTrue(status["ok"])
        self.assertFalse(status["installed"])
        self.assertFalse(status["loaded"])
        self.assertEqual(status["state"], "running_in_app")
        self.assertEqual(status["mode"], "app_timer")
        self.assertEqual(status["pid"], 4242)


if __name__ == "__main__":
    import unittest
    unittest.main()
