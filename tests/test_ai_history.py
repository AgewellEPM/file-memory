#!/usr/bin/env python3
"""AI build history: normalized edit timeline across Claude Code, kist, Perslis."""

from __future__ import annotations

import argparse
import json
import sys
import unittest
from pathlib import Path
from unittest import mock

PROJECT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_DIR))

from _helpers import BaseDirTestCase  # noqa: E402
import file_memory_ai_history as h  # noqa: E402
# The adapters and the reconstruction layer are separate modules behind the
# ``h`` facade; each resolves these helpers in its own globals, so patch them
# per module rather than only on the facade.
import file_memory_ai_history_reconstruct as h_reconstruct  # noqa: E402
import file_memory_ai_history_sources as h_sources  # noqa: E402
from file_memory_storage import ensure_db  # noqa: E402


def _write_jsonl(path: Path, rows: list) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        for row in rows:
            handle.write(json.dumps(row) + "\n")


class TestAIHistory(BaseDirTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.fake = self.tmp / "aihist"  # BaseDirTestCase sets self.tmp
        # Point every adapter at temp files so tests never read the real home.
        self.claude_dir = self.fake / "claude" / "-Users-luke-proj"
        self.kist_undo = self.fake / "kist" / "stack.jsonl"
        self.perslis_idx = self.fake / "perslis" / "index.jsonl"
        self._patches = [
            mock.patch.object(h_sources, "_claude_projects_dir", return_value=self.fake / "claude"),
            mock.patch.object(h_reconstruct, "_claude_projects_dir", return_value=self.fake / "claude"),
            mock.patch.object(h_sources, "_kist_undo_path", return_value=self.kist_undo),
            mock.patch.object(h_sources, "_perslis_receipts_index", return_value=self.perslis_idx),
        ]
        for p in self._patches:
            p.start()

    def tearDown(self) -> None:
        for p in self._patches:
            p.stop()
        super().tearDown()

    def _claude_toolcall(self, name, inp, ts, tid=None):
        block = {"type": "tool_use", "name": name, "input": inp}
        if tid is not None:
            block["id"] = tid
        return {"timestamp": ts, "message": {"model": "claude-opus",
                "content": [block]}}

    def _tool_result(self, tid, ts, text="Applied", is_error=False, cwd=None):
        rec = {"timestamp": ts, "message": {"content": [
            {"type": "tool_result", "tool_use_id": tid, "is_error": is_error,
             "content": [{"type": "text", "text": text}]}]}}
        if cwd is not None:
            rec["cwd"] = cwd
        return rec

    def test_claude_edit_write_multiedit_captured_with_diffs(self) -> None:
        transcript = self.fake / "claude" / "-Users-luke-proj" / "sess1.jsonl"
        _write_jsonl(transcript, [
            self._claude_toolcall("Write", {"file_path": "/p/a.py", "content": "x = 1\ny = 2\n"},
                                  "2026-08-22T10:00:00Z"),
            self._claude_toolcall("Edit", {"file_path": "/p/a.py",
                                  "old_string": "x = 1", "new_string": "x = 42"},
                                  "2026-08-22T10:05:00Z"),
            self._claude_toolcall("MultiEdit", {"file_path": "/p/b.py", "edits": [
                {"old_string": "a", "new_string": "b"},
                {"old_string": "c", "new_string": "d"}]},
                "2026-08-22T10:06:00Z"),
        ])
        conn = ensure_db()
        counts = h.scan_ai_history(conn)
        self.assertEqual(counts[h.SOURCE_CLAUDE], 4)  # write + edit + 2 multiedits

        tl = h.file_timeline(conn, "/p/a.py")
        self.assertEqual(len(tl), 2)
        self.assertEqual(tl[0]["tool"], "Write")
        self.assertEqual(tl[0]["change_kind"], "create")
        self.assertEqual(tl[1]["tool"], "Edit")
        self.assertIn("x = 42", tl[1]["diff_text"])
        self.assertIn("-x = 1", tl[1]["diff_text"])
        self.assertTrue(all(r["coverage"] == "full" for r in tl))

    def test_kist_undo_epoch_normalized_and_partial_coverage(self) -> None:
        _write_jsonl(self.kist_undo, [
            {"at": 1783886724.15, "tool": "kist-write", "path": "/k/kist-loops/m.py",
             "op": "overwrite", "priorExisted": True, "snapshot": "old\n", "seq": 3},
        ])
        conn = ensure_db()
        counts = h.scan_ai_history(conn)
        self.assertEqual(counts[h.SOURCE_KIST], 1)
        rows = h.file_timeline(conn, "/k/kist-loops/m.py")
        self.assertEqual(rows[0]["coverage"], "partial")
        self.assertTrue(rows[0]["occurred_at"].startswith("2026-"))  # epoch -> ISO
        self.assertEqual(rows[0]["source"], "kist")

    def test_perslis_receipts_are_build_events(self) -> None:
        _write_jsonl(self.perslis_idx, [
            {"app": "Diablo II", "toolchain": "['Bink']", "sha256": "abc123def456",
             "at": "2026-07-29T20:16:04"},
        ])
        conn = ensure_db()
        counts = h.scan_ai_history(conn)
        self.assertEqual(counts[h.SOURCE_PERSLIS], 1)
        rows = h.project_timeline(conn, "Perslis")
        self.assertEqual(rows[0]["coverage"], "receipts")
        self.assertEqual(rows[0]["change_kind"], "build")
        self.assertIn("Diablo II", rows[0]["summary"])

    def test_scan_is_idempotent(self) -> None:
        transcript = self.fake / "claude" / "-Users-luke-proj" / "sess1.jsonl"
        _write_jsonl(transcript, [
            self._claude_toolcall("Write", {"file_path": "/p/a.py", "content": "x\n"},
                                  "2026-08-22T10:00:00Z"),
        ])
        conn = ensure_db()
        first = h.scan_ai_history(conn)
        second = h.scan_ai_history(conn)
        self.assertEqual(first[h.SOURCE_CLAUDE], 1)
        self.assertEqual(second[h.SOURCE_CLAUDE], 0)  # nothing new the second time

    def test_projects_rollup_counts_files_and_sources(self) -> None:
        transcript = self.fake / "claude" / "-Users-luke-proj" / "sess1.jsonl"
        _write_jsonl(transcript, [
            self._claude_toolcall("Write", {"file_path": "/p/a.py", "content": "x\n"},
                                  "2026-08-22T10:00:00Z"),
            self._claude_toolcall("Write", {"file_path": "/p/b.py", "content": "y\n"},
                                  "2026-08-22T10:01:00Z"),
        ])
        conn = ensure_db()
        h.scan_ai_history(conn)
        projects = h.history_projects(conn)
        proj = next(p for p in projects if p["project_name"] == "proj")
        self.assertEqual(proj["files"], 2)
        self.assertEqual(proj["edits"], 2)

    def test_norm_ts_and_unified_diff(self) -> None:
        self.assertTrue(h._norm_ts(1783886724.15).startswith("2026-"))
        self.assertEqual(h._norm_ts("2026-01-01T00:00:00"), "2026-01-01T00:00:00")
        self.assertEqual(h._norm_ts(None), "")
        diff, added, removed = h._unified("a\nb\n", "a\nc\n", "/x.py")
        self.assertEqual((added, removed), (1, 1))

    def test_hour_buckets_and_drilldown(self) -> None:
        transcript = self.fake / "claude" / "-Users-luke-proj" / "sess1.jsonl"
        _write_jsonl(transcript, [
            self._claude_toolcall("Write", {"file_path": "/p/a.py", "content": "x\n"},
                                  "2026-08-22T15:01:00Z"),
            self._claude_toolcall("Edit", {"file_path": "/p/a.py", "old_string": "x", "new_string": "y"},
                                  "2026-08-22T15:40:00Z"),
            self._claude_toolcall("Write", {"file_path": "/p/b.py", "content": "z\n"},
                                  "2026-08-22T18:05:00Z"),
        ])
        conn = ensure_db()
        h.scan_ai_history(conn)
        # Project key is the decoded transcript path (dir -Users-luke-proj).
        proj = "/Users/luke/proj"
        # Claude "…Z" UTC is normalized to LOCAL naive before bucketing, so the
        # expected hour buckets are derived from the same normalizer rather than
        # hardcoded (which would be wrong off-UTC machines / across DST).
        hour_a = h._iso_to_local_naive("2026-08-22T15:01:00Z")[:13]
        hour_b = h._iso_to_local_naive("2026-08-22T18:05:00Z")[:13]
        buckets = h.history_buckets(conn, project=proj, granularity="hour")
        by_hour = {b["bucket"]: b for b in buckets}
        self.assertIn(hour_a, by_hour)
        self.assertIn(hour_b, by_hour)
        self.assertEqual(by_hour[hour_a]["edits"], 2)   # two edits in the same hour
        self.assertEqual(by_hour[hour_b]["edits"], 1)

        # Drill into hour_a — only that hour's edits, second-timestamped.
        drilled = h.project_timeline(conn, proj, hour=hour_a)
        self.assertEqual(len(drilled), 2)
        self.assertTrue(all(r["occurred_at"].startswith(hour_a) for r in drilled))

    def test_day_granularity_buckets(self) -> None:
        transcript = self.fake / "claude" / "-Users-luke-proj" / "s.jsonl"
        _write_jsonl(transcript, [
            self._claude_toolcall("Write", {"file_path": "/p/a.py", "content": "1\n"},
                                  "2026-08-21T09:00:00Z"),
            self._claude_toolcall("Write", {"file_path": "/p/b.py", "content": "2\n"},
                                  "2026-08-22T09:00:00Z"),
        ])
        conn = ensure_db()
        h.scan_ai_history(conn)
        days = {b["bucket"] for b in h.history_buckets(conn, granularity="day")}
        self.assertIn("2026-08-21", days)
        self.assertIn("2026-08-22", days)

        project = "/Users/luke/proj"
        selected_day = h._iso_to_local_naive("2026-08-21T09:00:00Z")[:10]
        filtered_projects = h.history_projects(conn, day=selected_day)
        self.assertEqual(len(filtered_projects), 1)
        filtered_files = h.history_files(conn, project, day=selected_day)
        self.assertEqual([row["file_path"] for row in filtered_files], ["/p/a.py"])
        filtered_timeline = h.project_timeline(conn, project, day=selected_day)
        self.assertEqual([row["file_path"] for row in filtered_timeline], ["/p/a.py"])
        filtered_buckets = h.history_buckets(
            conn, project=project, granularity="hour", day=selected_day
        )
        self.assertTrue(filtered_buckets)
        self.assertTrue(all(row["bucket"].startswith(selected_day) for row in filtered_buckets))

    # ----- point-in-time reconstruction -----

    def _read_call(self, file_path, ts, tid, offset=None, limit=None):
        inp = {"file_path": file_path}
        if offset:
            inp["offset"] = offset
        if limit:
            inp["limit"] = limit
        return {"timestamp": ts, "message": {"content": [
            {"type": "tool_use", "id": tid, "name": "Read", "input": inp}]}}

    def _read_result(self, tid, text, ts):
        return {"timestamp": ts, "message": {"content": [
            {"type": "tool_result", "tool_use_id": tid,
             "content": [{"type": "text", "text": text}]}]}}

    def _sess(self, rows):
        path = self.fake / "claude" / "-Users-luke-proj" / "sess.jsonl"
        _write_jsonl(path, rows)

    def test_reconstruct_write_base_plus_edit_latest(self) -> None:
        self._sess([
            self._claude_toolcall("Write", {"file_path": "/p/a.py", "content": "l1\nl2\nl3\n"},
                                  "2026-08-22T10:00:00Z"),
            self._claude_toolcall("Edit", {"file_path": "/p/a.py",
                                  "old_string": "l2", "new_string": "L2"}, "2026-08-22T10:01:00Z"),
        ])
        r = h.reconstruct_file("/p/a.py")
        self.assertEqual(r["content"], "l1\nL2\nl3\n")
        self.assertEqual(r["confidence"], "exact")
        self.assertEqual(r["applied"], 1)

    def test_reconstruct_at_intermediate_instant(self) -> None:
        self._sess([
            self._claude_toolcall("Write", {"file_path": "/p/a.py", "content": "orig\n"},
                                  "2026-08-22T10:00:00Z"),
            self._claude_toolcall("Edit", {"file_path": "/p/a.py",
                                  "old_string": "orig", "new_string": "changed"},
                                  "2026-08-22T10:05:00Z"),
        ])
        # As of 10:02, the 10:05 edit hasn't happened yet.
        r = h.reconstruct_file("/p/a.py", at="2026-08-22T10:02:00Z")
        self.assertEqual(r["content"], "orig\n")
        self.assertEqual(r["applied"], 0)

    def test_reconstruct_uses_full_read_as_base(self) -> None:
        self._sess([
            self._read_call("/p/pre.py", "2026-08-22T10:00:00Z", "r1"),
            self._read_result("r1", "1\tfoo\n2\tbar\n", "2026-08-22T10:00:01Z"),
            self._claude_toolcall("Edit", {"file_path": "/p/pre.py",
                                  "old_string": "bar", "new_string": "BAZ"}, "2026-08-22T10:01:00Z"),
        ])
        r = h.reconstruct_file("/p/pre.py")
        self.assertIn("BAZ", r["content"])
        self.assertIn("foo", r["content"])
        self.assertEqual(r["confidence"], "exact")

    def test_partial_read_is_not_used_as_base(self) -> None:
        self._sess([
            self._read_call("/p/big.py", "2026-08-22T10:00:00Z", "r1", offset=100, limit=20),
            self._read_result("r1", "100\tpartial-line\n", "2026-08-22T10:00:01Z"),
        ])
        r = h.reconstruct_file("/p/big.py")
        self.assertIsNone(r["content"])            # no reliable base
        self.assertEqual(r["confidence"], "unavailable")

    def test_reconstruct_flags_drift_as_approximate(self) -> None:
        self._sess([
            self._claude_toolcall("Write", {"file_path": "/p/a.py", "content": "a\nb\n"},
                                  "2026-08-22T10:00:00Z"),
            self._claude_toolcall("Edit", {"file_path": "/p/a.py",
                                  "old_string": "zzz", "new_string": "x"}, "2026-08-22T10:01:00Z"),
        ])
        r = h.reconstruct_file("/p/a.py")
        self.assertEqual(r["confidence"], "approximate")
        self.assertEqual(r["skipped"], 1)
        self.assertTrue(r["warnings"])

    def test_reconstruct_respects_replace_all(self) -> None:
        self._sess([
            self._claude_toolcall("Write", {"file_path": "/p/a.py", "content": "x x x\n"},
                                  "2026-08-22T10:00:00Z"),
            self._claude_toolcall("Edit", {"file_path": "/p/a.py", "old_string": "x",
                                  "new_string": "y", "replace_all": True}, "2026-08-22T10:01:00Z"),
        ])
        self.assertEqual(h.reconstruct_file("/p/a.py")["content"], "y y y\n")

    def test_reconstruct_unavailable_without_history(self) -> None:
        self._sess([
            self._claude_toolcall("Write", {"file_path": "/p/other.py", "content": "z\n"},
                                  "2026-08-22T10:00:00Z"),
        ])
        r = h.reconstruct_file("/p/missing.py")
        self.assertIsNone(r["content"])
        self.assertEqual(r["confidence"], "unavailable")

    # ----- [P1] tool_use/tool_result correlation (multi-site: indexer + recon) -----

    def test_indexer_skips_denied_edit(self) -> None:
        # Site 1: iter_claude_edits / scan_ai_history. An Edit whose tool_result
        # is an error (user rejected) must NOT be recorded as an applied edit.
        transcript = self.fake / "claude" / "-Users-luke-proj" / "sess1.jsonl"
        _write_jsonl(transcript, [
            self._claude_toolcall("Write", {"file_path": "/p/a.py", "content": "x = 1\n"},
                                  "2026-08-22T10:00:00Z", tid="tw1"),
            self._tool_result("tw1", "2026-08-22T10:00:01Z", text="File written"),
            # This Edit is DENIED — its result is an error.
            self._claude_toolcall("Edit", {"file_path": "/p/a.py",
                                  "old_string": "x = 1", "new_string": "x = 999"},
                                  "2026-08-22T10:05:00Z", tid="te1"),
            self._tool_result("te1", "2026-08-22T10:05:01Z",
                              text="The user doesn't want to proceed with this tool use.",
                              is_error=True),
        ])
        conn = ensure_db()
        h.scan_ai_history(conn)
        tl = h.file_timeline(conn, "/p/a.py")
        tools = [r["tool"] for r in tl]
        self.assertEqual(tools, ["Write"])  # only the successful Write survived
        self.assertTrue(all("x = 999" not in (r.get("diff_text") or "") for r in tl))

    def test_indexer_drops_edit_with_no_result(self) -> None:
        # An id-bearing edit with NO matching tool_result never applied.
        transcript = self.fake / "claude" / "-Users-luke-proj" / "sess1.jsonl"
        _write_jsonl(transcript, [
            self._claude_toolcall("Write", {"file_path": "/p/a.py", "content": "seed\n"},
                                  "2026-08-22T10:00:00Z", tid="tw1"),
            self._tool_result("tw1", "2026-08-22T10:00:01Z"),
            self._claude_toolcall("Edit", {"file_path": "/p/a.py",
                                  "old_string": "seed", "new_string": "ghost"},
                                  "2026-08-22T10:05:00Z", tid="te-never"),
            # no tool_result for te-never
        ])
        conn = ensure_db()
        h.scan_ai_history(conn)
        tl = h.file_timeline(conn, "/p/a.py")
        self.assertEqual([r["tool"] for r in tl], ["Write"])

    def test_reconstruction_skips_denied_edit(self) -> None:
        # Site 2: _collect_file_events / reconstruct_file. A denied Edit must not
        # be replayed into the reconstructed content.
        self._sess([
            self._claude_toolcall("Write", {"file_path": "/p/a.py", "content": "keep\n"},
                                  "2026-08-22T10:00:00Z", tid="tw1"),
            self._tool_result("tw1", "2026-08-22T10:00:01Z"),
            self._claude_toolcall("Edit", {"file_path": "/p/a.py",
                                  "old_string": "keep", "new_string": "CORRUPT"},
                                  "2026-08-22T10:05:00Z", tid="te1"),
            self._tool_result("te1", "2026-08-22T10:05:01Z",
                              text="User rejected the edit.", is_error=True),
        ])
        r = h.reconstruct_file("/p/a.py")
        self.assertEqual(r["content"], "keep\n")   # denied edit NOT applied
        self.assertEqual(r["applied"], 0)

    def test_reconstruction_applies_confirmed_edit(self) -> None:
        # Control: a CONFIRMED (clean-result) edit IS applied — the correlation
        # gate doesn't drop legitimate edits.
        self._sess([
            self._claude_toolcall("Write", {"file_path": "/p/a.py", "content": "keep\n"},
                                  "2026-08-22T10:00:00Z", tid="tw1"),
            self._tool_result("tw1", "2026-08-22T10:00:01Z"),
            self._claude_toolcall("Edit", {"file_path": "/p/a.py",
                                  "old_string": "keep", "new_string": "kept"},
                                  "2026-08-22T10:05:00Z", tid="te1"),
            self._tool_result("te1", "2026-08-22T10:05:01Z", text="Applied"),
        ])
        r = h.reconstruct_file("/p/a.py")
        self.assertEqual(r["content"], "kept\n")
        self.assertEqual(r["applied"], 1)

    # ----- [P1] truncated Read must not anchor a full restore -----

    def test_truncated_read_base_is_approximate_and_write_refused(self) -> None:
        self._sess([
            self._read_call("/p/big.py", "2026-08-22T10:00:00Z", "r1"),  # full read
            self._read_result(
                "r1",
                "1\thead-line-1\n2\thead-line-2\n\n... (results truncated)",
                "2026-08-22T10:00:01Z"),
        ])
        r = h.reconstruct_file("/p/big.py")
        # A truncated Read is a prefix, not a whole-file base.
        self.assertTrue(r["base_truncated"])
        self.assertEqual(r["confidence"], "approximate")
        self.assertTrue(any("trunc" in w.lower() for w in r["warnings"]))
        # restore --write must be REFUSED unless forced.
        import io
        target = str(self.tmp / "big.py")
        (self.tmp / "big.py").write_text("A" * 5000)  # a large existing file
        self._sess_for(target)
        with mock.patch("sys.stdout", io.StringIO()):
            h.cmd_ai_history(argparse.Namespace(
                action="restore", target=target, at="", json=True,
                write=True, force=False))
        # The large file on disk was NOT overwritten by the prefix.
        self.assertEqual((self.tmp / "big.py").read_text(), "A" * 5000)

    def _sess_for(self, file_path):
        """A transcript with only a truncated full-Read of `file_path`."""
        self._sess([
            self._read_call(file_path, "2026-08-22T10:00:00Z", "r1"),
            self._read_result("r1", "1\tonly-a-prefix\n... (results truncated)",
                              "2026-08-22T10:00:01Z"),
        ])

    # ----- [P1] cross-source timestamp normalization -----

    def test_claude_utc_and_kist_epoch_share_hour_bucket(self) -> None:
        # A Claude "…Z" UTC edit and a kist epoch edit at the SAME real instant
        # must normalize to the same local clock and fall in the same hour.
        from datetime import datetime, timezone
        instant = datetime(2026, 8, 22, 15, 30, 0, tzinfo=timezone.utc)
        epoch = instant.timestamp()
        transcript = self.fake / "claude" / "-Users-luke-proj" / "sess1.jsonl"
        _write_jsonl(transcript, [
            self._claude_toolcall("Write", {"file_path": "/p/a.py", "content": "x\n"},
                                  "2026-08-22T15:30:00Z"),
        ])
        _write_jsonl(self.kist_undo, [
            {"at": epoch, "tool": "kist", "path": "/p/a.py", "op": "overwrite",
             "priorExisted": True, "snapshot": "old\n", "seq": 1},
        ])
        conn = ensure_db()
        h.scan_ai_history(conn)
        rows = h.file_timeline(conn, "/p/a.py")
        self.assertEqual(len(rows), 2)
        hours = {r["occurred_at"][:13] for r in rows}
        self.assertEqual(len(hours), 1, f"cross-source edits split across hours: {hours}")
        # And the buckets agree.
        expected_hour = h._iso_to_local_naive("2026-08-22T15:30:00Z")[:13]
        self.assertEqual(hours.pop(), expected_hour)

    def test_norm_ts_utc_z_matches_epoch(self) -> None:
        from datetime import datetime, timezone
        instant = datetime(2026, 8, 22, 15, 30, 0, tzinfo=timezone.utc)
        self.assertEqual(h._norm_ts("2026-08-22T15:30:00Z"),
                         h._norm_ts(instant.timestamp()))

    # ----- [P2] project path from transcript cwd (not lossy slug) -----

    def test_cwd_overrides_lossy_slug_decode(self) -> None:
        # Dir slug "-Users-luke-my-proj" would mis-decode to /Users/luke/my/proj
        # (a nonexistent nested path). The transcript's cwd is authoritative.
        bad_slug_dir = self.fake / "claude" / "-Users-luke-my-proj"
        transcript = bad_slug_dir / "sess.jsonl"
        rec = self._claude_toolcall("Write", {"file_path": "/x/a.py", "content": "x\n"},
                                    "2026-08-22T10:00:00Z")
        rec["cwd"] = "/Users/luke/my-proj"  # the REAL path
        _write_jsonl(transcript, [rec])
        conn = ensure_db()
        h.scan_ai_history(conn)
        projects = {p["project"] for p in h.history_projects(conn)}
        self.assertIn("/Users/luke/my-proj", projects)          # grouped under cwd
        self.assertNotIn("/Users/luke/my/proj", projects)        # not the mis-decode

    def test_slug_decode_used_when_cwd_absent(self) -> None:
        transcript = self.fake / "claude" / "-Users-luke-proj" / "sess.jsonl"
        _write_jsonl(transcript, [
            self._claude_toolcall("Write", {"file_path": "/x/a.py", "content": "x\n"},
                                  "2026-08-22T10:00:00Z"),
        ])
        conn = ensure_db()
        h.scan_ai_history(conn)
        projects = {p["project"] for p in h.history_projects(conn)}
        self.assertIn("/Users/luke/proj", projects)  # fallback slug decode

    # ----- [P2] skip current-disk check for historical (--at) reconstructions -----

    def test_historical_reconstruction_skips_disk_check(self) -> None:
        target = str(self.tmp / "hist.py")
        (self.tmp / "hist.py").write_text("current-on-disk\n")  # differs from past
        self._sess([
            self._claude_toolcall("Write", {"file_path": target, "content": "past\n"},
                                  "2026-08-22T10:00:00Z"),
        ])
        # Historical query: differing from disk is EXPECTED, not a warning.
        r_past = h.reconstruct_file(target, at="2026-08-22T11:00:00Z")
        self.assertEqual(r_past["content"], "past\n")
        self.assertIsNone(r_past["matches_current_disk"])
        self.assertFalse(any("outside the captured" in w for w in r_past["warnings"]))
        # Latest query (at=None) DOES cross-check and warns on the real mismatch.
        r_now = h.reconstruct_file(target)
        self.assertIs(r_now["matches_current_disk"], False)
        self.assertTrue(any("outside the captured" in w for w in r_now["warnings"]))

    # ----- [P2] incremental scan skips unchanged transcripts -----

    def test_second_scan_of_unchanged_transcripts_does_no_reparse(self) -> None:
        transcript = self.fake / "claude" / "-Users-luke-proj" / "sess1.jsonl"
        _write_jsonl(transcript, [
            self._claude_toolcall("Write", {"file_path": "/p/a.py", "content": "x\n"},
                                  "2026-08-22T10:00:00Z"),
        ])
        conn = ensure_db()
        first = h.scan_ai_history(conn)
        self.assertEqual(first["scanned_files"], 1)
        self.assertEqual(first["skipped_files"], 0)
        second = h.scan_ai_history(conn)
        # Unchanged transcript -> skipped, not reparsed.
        self.assertEqual(second["scanned_files"], 0)
        self.assertEqual(second["skipped_files"], 1)
        self.assertEqual(second[h.SOURCE_CLAUDE], 0)

    def test_changed_transcript_is_rescanned(self) -> None:
        transcript = self.fake / "claude" / "-Users-luke-proj" / "sess1.jsonl"
        _write_jsonl(transcript, [
            self._claude_toolcall("Write", {"file_path": "/p/a.py", "content": "x\n"},
                                  "2026-08-22T10:00:00Z"),
        ])
        conn = ensure_db()
        h.scan_ai_history(conn)
        # Append a new edit — mtime+size change, so it must be rescanned.
        with open(transcript, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(self._claude_toolcall(
                "Write", {"file_path": "/p/b.py", "content": "y\n"},
                "2026-08-22T11:00:00Z")) + "\n")
        again = h.scan_ai_history(conn)
        self.assertEqual(again["scanned_files"], 1)
        self.assertEqual(again[h.SOURCE_CLAUDE], 1)  # the new edit ingested

    def test_rebuild_reparses_everything(self) -> None:
        transcript = self.fake / "claude" / "-Users-luke-proj" / "sess1.jsonl"
        _write_jsonl(transcript, [
            self._claude_toolcall("Write", {"file_path": "/p/a.py", "content": "x\n"},
                                  "2026-08-22T10:00:00Z"),
        ])
        conn = ensure_db()
        h.scan_ai_history(conn)
        rebuilt = h.scan_ai_history(conn, rebuild=True)
        self.assertEqual(rebuilt["scanned_files"], 1)  # state ignored, reparsed
        self.assertEqual(rebuilt["skipped_files"], 0)

    def test_cli_actions_emit_json(self) -> None:
        transcript = self.fake / "claude" / "-Users-luke-proj" / "sess1.jsonl"
        _write_jsonl(transcript, [
            self._claude_toolcall("Write", {"file_path": "/p/a.py", "content": "x\n"},
                                  "2026-08-22T10:00:00Z"),
        ])
        import io
        for action, target in [("scan", ""), ("projects", ""), ("file", "/p/a.py")]:
            with mock.patch("sys.stdout", io.StringIO()) as out:
                h.cmd_ai_history(argparse.Namespace(
                    action=action, target=target, json=True, limit=0, rebuild=False))
            json.loads(out.getvalue().strip())  # must be valid JSON


if __name__ == "__main__":
    unittest.main()
