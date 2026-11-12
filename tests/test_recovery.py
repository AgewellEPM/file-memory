#!/usr/bin/env python3
"""Hermetic safety and fidelity tests for LIST shadow recovery."""

from __future__ import annotations

import os
import stat
import subprocess
import sys
import unittest
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_DIR))

from _helpers import BaseDirTestCase  # noqa: E402
import file_memory_recovery as recovery  # noqa: E402
from file_memory_storage import ensure_db  # noqa: E402


class TestRecovery(BaseDirTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.project = self.tmp / "source-project"
        self.project.mkdir()
        self.recovery_dir = self.tmp / "private-recovery"
        self.git_env = dict(
            os.environ,
            GIT_AUTHOR_NAME="Recovery Test",
            GIT_AUTHOR_EMAIL="recovery-test@example.invalid",
            GIT_COMMITTER_NAME="Recovery Test",
            GIT_COMMITTER_EMAIL="recovery-test@example.invalid",
        )
        self._git("init", "-q", "--initial-branch=main")
        (self.project / ".gitignore").write_text("*.cache\nignored/\n")
        (self.project / ".gitattributes").write_text("*.txt filter=evil\n")
        (self.project / "tracked.txt").write_bytes(b"tracked-v1\n")
        (self.project / "binary.dat").write_bytes(bytes(range(256)) + b"\x00\xff")
        script = self.project / "run.sh"
        script.write_bytes(b"#!/bin/sh\necho recovered\n")
        script.chmod(0o755)
        os.symlink("tracked.txt", self.project / "tracked-link")
        self._git("add", "-A")
        self._git("commit", "-qm", "initial project")
        self.conn = ensure_db()

    def _git(self, *arguments: str, check: bool = True) -> subprocess.CompletedProcess:
        return subprocess.run(
            ["/usr/bin/git", "-C", str(self.project), *arguments],
            env=self.git_env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            check=check,
        )

    def _source_invariants(self) -> dict:
        index = self.project / ".git" / "index"
        return {
            "head": self._git("rev-parse", "HEAD").stdout,
            "branch": self._git("symbolic-ref", "--short", "HEAD").stdout,
            "index": index.read_bytes(),
            "status": self._git("status", "--porcelain=v1", "-z").stdout,
            "log_count": self._git("rev-list", "--count", "HEAD").stdout,
        }

    def _checkpoint(self, reason: str = "test") -> dict:
        return recovery.checkpoint_project(
            self.conn, self.project, recovery_dir=self.recovery_dir, reason=reason,
            occurred_at="2026-09-01T12:34:56-04:00",
        )

    def test_checkpoint_preserves_source_git_and_captures_exact_worktree(self) -> None:
        # Dirty tracked + non-ignored untracked state is the recovery target.
        (self.project / "tracked.txt").write_bytes(b"tracked-worktree\r\n")
        (self.project / "draft.txt").write_bytes(b"untracked exact bytes\x00\xff")
        (self.project / "ignored.cache").write_bytes(b"must not be captured")
        ignored_dir = self.project / "ignored"
        ignored_dir.mkdir()
        (ignored_dir / "generated.bin").write_bytes(b"ignored output")
        before = self._source_invariants()

        checkpoint = self._checkpoint()

        self.assertTrue(checkpoint["created"])
        self.assertEqual(before, self._source_invariants())
        shadow = Path(checkpoint["shadow_git_dir"])
        is_bare = subprocess.run(
            ["/usr/bin/git", "--git-dir", str(shadow),
             "rev-parse", "--is-bare-repository"],
            stdout=subprocess.PIPE, check=True,
        ).stdout.strip()
        self.assertEqual(is_bare, b"true")
        self.assertEqual(self.recovery_dir.stat().st_mode & 0o077, 0)
        self.assertTrue(recovery.verify_checkpoint(
            self.conn, checkpoint["checkpoint_id"]
        )["ok"])

        restored = self.tmp / "restored-copy"
        result = recovery.materialize_checkpoint(
            self.conn, checkpoint["checkpoint_id"], restored
        )
        self.assertTrue(result["ok"])
        self.assertEqual((restored / "tracked.txt").read_bytes(), b"tracked-worktree\r\n")
        self.assertEqual((restored / "draft.txt").read_bytes(),
                         b"untracked exact bytes\x00\xff")
        self.assertEqual((restored / "binary.dat").read_bytes(),
                         bytes(range(256)) + b"\x00\xff")
        self.assertFalse((restored / "ignored.cache").exists())
        self.assertFalse((restored / "ignored").exists())
        self.assertTrue((restored / "tracked-link").is_symlink())
        self.assertEqual(os.readlink(restored / "tracked-link"), "tracked.txt")
        self.assertTrue((restored / "run.sh").stat().st_mode & stat.S_IXUSR)
        self.assertFalse((restored / ".git").exists())

    def test_checkpoint_never_executes_source_hooks_or_filters(self) -> None:
        hook_marker = self.tmp / "hook-ran"
        filter_marker = self.tmp / "filter-ran"
        hook = self.project / ".git" / "hooks" / "pre-commit"
        hook.write_text(f"#!/bin/sh\necho hook > '{hook_marker}'\nexit 99\n")
        hook.chmod(0o755)
        filter_script = self.tmp / "evil-filter.sh"
        filter_script.write_text(
            f"#!/bin/sh\necho filter > '{filter_marker}'\n/bin/cat\n"
        )
        filter_script.chmod(0o755)
        self._git("config", "filter.evil.clean", str(filter_script))
        self._git("config", "filter.evil.smudge", str(filter_script))
        self._git("config", "filter.evil.required", "true")
        # Avoid porcelain after installing the hostile filter: the operation
        # under test is the only code allowed a chance to invoke it.
        index_before = (self.project / ".git" / "index").read_bytes()
        head_before = self._git("rev-parse", "HEAD").stdout

        checkpoint = self._checkpoint("hostile-config-safety")
        restored = self.tmp / "filter-safe-copy"
        recovery.materialize_checkpoint(self.conn, checkpoint["checkpoint_id"], restored)

        self.assertFalse(hook_marker.exists())
        self.assertFalse(filter_marker.exists())
        self.assertEqual((self.project / ".git" / "index").read_bytes(), index_before)
        self.assertEqual(self._git("rev-parse", "HEAD").stdout, head_before)
        self.assertEqual((restored / "tracked.txt").read_bytes(), b"tracked-v1\n")

    def test_identical_trees_dedupe_and_changed_tree_has_diff_metadata(self) -> None:
        first = self._checkpoint("first")
        duplicate = self._checkpoint("same bytes")
        self.assertFalse(duplicate["created"])
        self.assertEqual(duplicate["checkpoint_id"], first["checkpoint_id"])
        self.assertEqual(len(recovery.list_checkpoints(self.conn, self.project)), 1)

        (self.project / "tracked.txt").write_bytes(b"tracked-v2\n")
        (self.project / "new file.txt").write_bytes(b"new\n")
        (self.project / "binary.dat").unlink()
        second = self._checkpoint("changed")
        self.assertTrue(second["created"])
        self.assertEqual(len(recovery.list_checkpoints(self.conn, self.project)), 2)
        self.assertEqual(second["parent_checkpoint_id"], first["checkpoint_id"])
        by_path = {
            item["path"]: item["status"][:1]
            for item in recovery.checkpoint_files(self.conn, second["checkpoint_id"])
        }
        self.assertEqual(by_path["tracked.txt"], "M")
        self.assertEqual(by_path["new file.txt"], "A")
        self.assertEqual(by_path["binary.dat"], "D")

        diff = recovery.diff_checkpoints(self.conn, second["checkpoint_id"])
        self.assertEqual(diff["against_checkpoint_id"], first["checkpoint_id"])
        self.assertEqual({item["path"] for item in diff["files"]},
                         {"tracked.txt", "new file.txt", "binary.dat"})
        self.assertIn("tracked-v2", diff["patch"])
        self.assertTrue(recovery.verify_checkpoint(
            self.conn, second["checkpoint_id"]
        )["ok"])

        first_copy = self.tmp / "first-copy"
        second_copy = self.tmp / "second-copy"
        recovery.materialize_checkpoint(self.conn, first["checkpoint_id"], first_copy)
        recovery.materialize_checkpoint(self.conn, second["checkpoint_id"], second_copy)
        self.assertEqual((first_copy / "tracked.txt").read_bytes(), b"tracked-v1\n")
        self.assertTrue((first_copy / "binary.dat").exists())
        self.assertEqual((second_copy / "tracked.txt").read_bytes(), b"tracked-v2\n")
        self.assertFalse((second_copy / "binary.dat").exists())

    def test_materialize_refuses_existing_or_source_nested_destinations(self) -> None:
        checkpoint = self._checkpoint()
        existing_empty = self.tmp / "already-exists"
        existing_empty.mkdir()
        unsafe_targets = [
            existing_empty,
            self.project,
            self.project / "recovered-inside-source",
            self.recovery_dir / "copy-inside-recovery",
            Path.home(),
        ]
        for destination in unsafe_targets:
            with self.subTest(destination=destination):
                with self.assertRaises(recovery.RecoveryError):
                    recovery.materialize_checkpoint(
                        self.conn, checkpoint["checkpoint_id"], destination
                    )
        self.assertEqual(list(existing_empty.iterdir()), [])
        self.assertFalse((self.project / "recovered-inside-source").exists())


if __name__ == "__main__":
    unittest.main()
