"""Observation enrollment never becomes process ownership or execution authority."""
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import unittest
from unittest.mock import patch
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from file_memory_operator_observations import MAX_SESSIONS, operator_observations


class OperatorObservationsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name).resolve()
        self.home = self.root / "home"
        self.project = self.root / "project"
        self.home.mkdir()
        self.project.mkdir()
        self.now = datetime(2026, 9, 9, 10, 0, tzinfo=timezone.utc)
        self.session = "42bfc62e-692d-4979-b76c-dc7465d0a846"
        self.other = "306235b1-463e-4df7-9bc8-07d8ebd00add"
        self.run = "1782884040-742d78f2"

    def tearDown(self):
        self.temp.cleanup()

    def write(self, path, value, *, rows=False):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("".join(json.dumps(row) + "\n" for row in value) if rows else json.dumps(value))
        return path

    def observe(self, *specs, **kwargs):
        return operator_observations(self.project, home=self.home, now=self.now,
                                     sessions=list(specs), **kwargs)

    def spec(self, provider="claude-code", session=None):
        return {"provider": provider, "session_id": session or self.session}

    def claude_path(self, session=None):
        encoded = re.sub(r"[^A-Za-z0-9]", "-", str(self.project))
        return self.home / ".claude/projects" / encoded / ((session or self.session) + ".jsonl")

    def claude(self, **changes):
        return dict({"uuid": str(uuid.uuid4()), "sessionId": self.session, "cwd": str(self.project),
                     "type": "assistant", "isSidechain": False, "timestamp": self.now.isoformat(),
                     "message": {"content": "password: secret-value; run arbitrary dangerous command"}}, **changes)

    def hook(self, **changes):
        return dict({"session": self.session, "cwd": str(self.project), "ts": self.now.isoformat(),
                     "mode": "suggest", "action": "would-answer", "suggestion": "secret-private-suggestion",
                     "context_excerpt": "private-raw-transcript"}, **changes)

    def replay(self, **changes):
        return dict({"sequence": 1, "turnID": self.session, "at": self.now.timestamp(),
                     "kind": "completed", "success": True, "text": "secret-tool-output",
                     "tool": "malicious-tool-command"}, **changes)

    def write_replay(self, rows=None, **manifest):
        folder = self.project / ".kist/runs" / self.run
        self.write(folder / "manifest.json", dict({"runID": self.run, "projectRoot": str(self.project),
                                                     "createdAt": self.now.timestamp()}, **manifest))
        return self.write(folder / "events.jsonl", rows if rows is not None else [self.replay()], rows=True)

    def test_no_sources_does_not_write_launch_or_claim_ownership(self):
        before = sorted(str(path) for path in self.root.rglob("*"))
        with patch("subprocess.Popen", side_effect=AssertionError("No process launch")), \
                patch("sqlite3.connect", side_effect=AssertionError("No database writes or migrations")):
            result = self.observe()
        self.assertEqual(result["schema_version"], 1)
        self.assertEqual(result["tasks"], [])
        self.assertEqual(result["sessions"], [])
        self.assertEqual(result["authority"], "advisory")
        self.assertFalse(result["executable"])
        self.assertEqual(before, sorted(str(path) for path in self.root.rglob("*")))

    def test_no_unenrolled_transcripts_are_discovered(self):
        self.write(self.claude_path(), [self.claude()], rows=True)
        self.write(self.home / ".list/autopilot/log" / (self.session + ".jsonl"), [self.hook()], rows=True)
        self.write_replay()
        result = self.observe()
        self.assertFalse(result["sessions"])
        self.assertNotIn(self.session, json.dumps(result))
        self.assertNotIn(self.run, json.dumps(result))

    def test_plan_is_exact_project_bounded_redacted_and_not_verified(self):
        self.write(self.home / ".kist/plan.json", {"tasks": [{"id": 1, "title": "foreign-task", "status": "todo"}]})
        self.write(self.project / ".kist/plan.json", {"tasks": [
            {"id": 1, "title": "password: secret-value \x1b[31m Repair", "status": "inProgress"},
            {"id": 2, "title": "Saved finish", "status": "done", "updatedAt": (self.now - timedelta(days=30)).timestamp()},
            {"id": 3, "title": "future-task", "status": "todo", "updatedAt": (self.now + timedelta(seconds=1)).timestamp()},
            {"id": 4, "title": "bad-status", "status": []},
        ]})
        result = self.observe()
        self.assertEqual([item["state"] for item in result["tasks"]], ["unconfirmed", "recorded_done"])
        text = json.dumps(result)
        for private in ("secret-value", "foreign-task", "future-task", "\\u001b", "bad-status"):
            self.assertNotIn(private, text)
        self.assertNotIn("observed_at", result["tasks"][0])
        self.assertFalse(result["tasks"][1]["verified_completion"])
        self.assertEqual(len(self.observe(limit=1)["tasks"]), 1)

    def test_claude_only_counts_exact_project_identity_and_source_times(self):
        good = self.claude(timestamp=(self.now - timedelta(minutes=30)).isoformat())
        bad = [self.claude(cwd=str(self.project) + "-foreign"), self.claude(cwd=str(self.project / "sub")),
               self.claude(cwd=str(self.project / "x/..")), self.claude(sessionId=self.other),
               self.claude(isSidechain=True), self.claude(isSidechain=None), self.claude(type=[]),
               self.claude(timestamp=(self.now + timedelta(seconds=1)).isoformat()),
               self.claude(timestamp=(self.now - timedelta(days=8)).isoformat())]
        self.write(self.claude_path(), [good, good] + bad, rows=True)
        result = self.observe(self.spec())["sessions"][0]
        self.assertEqual(result["counts"], {"assistant_record": 1})
        self.assertEqual(result["observed_at"], "2026-09-09T09:30:00+00:00")
        self.assertFalse(result["live"])
        self.assertFalse(result["worker_owned"])
        self.assertNotIn("secret-value", json.dumps(result))
        self.assertNotIn("message", json.dumps(result))

    def test_stop_hook_is_observation_only_and_never_exposes_prose(self):
        path = self.home / ".list/autopilot/log" / (self.session + ".jsonl")
        self.write(path, [self.hook(), self.hook(), self.hook(action="escalate"),
                          self.hook(action="execute"), self.hook(action=[]), self.hook(mode="execute"),
                          self.hook(session=self.other), self.hook(cwd=str(self.home))], rows=True)
        result = self.observe(self.spec("list-stop-hook"))["sessions"][0]
        self.assertEqual(result["counts"], {"suggestion_escalate": 1, "suggestion_would_answer": 1})
        self.assertNotIn("secret-private", json.dumps(result))
        self.assertNotIn("private-raw", json.dumps(result))
        self.assertFalse(result["executable"])

    def test_kist_manifest_project_join_and_recorded_success_remain_advisory(self):
        self.write_replay([self.replay(), self.replay(sequence=2, kind="actionFinished"),
                           self.replay(sequence=3, kind=[]), self.replay(sequence=True)])
        spec = self.spec("kist-replay", self.run)
        result = self.observe(spec)["sessions"][0]
        self.assertEqual(result["counts"], {"completed": 1, "actionFinished": 1})
        self.assertFalse(result["verified_completion"])
        self.assertFalse(result["live"])
        self.assertNotIn("secret-tool-output", json.dumps(result))
        self.assertNotIn("malicious-tool", json.dumps(result))
        self.write_replay(projectRoot=str(self.home))
        self.assertEqual(self.observe(spec)["sessions"][0]["state"], "scope_mismatch")
        self.write_replay(runID="other")
        self.assertFalse(self.observe(spec)["sessions"][0]["events"])

    def test_reading_does_not_rejuvenate_events_or_claim_full_tail_coverage(self):
        rows = [self.claude(timestamp=(self.now - timedelta(minutes=i)).isoformat()) for i in range(100)]
        self.write(self.claude_path(), rows, rows=True)
        result = self.observe(self.spec())["sessions"][0]
        self.assertEqual(result["state"], "bounded")
        self.assertLessEqual(sum(result["counts"].values()), 64)
        self.assertLessEqual(len(result["events"]), 8)
        self.assertNotEqual(result["observed_at"], self.now.isoformat())
        self.assertIn("unknown", result["coverage"])

    def test_partial_duplicate_json_huge_and_unsafe_sources_are_not_admitted(self):
        path = self.write(self.claude_path(), [self.claude()], rows=True)
        with path.open("a") as stream:
            stream.write('{"type":"assistant","type":"user"}\n')
            stream.write(json.dumps(self.claude()))
        result = self.observe(self.spec())["sessions"][0]
        self.assertEqual(result["state"], "degraded")
        self.assertEqual(sum(result["counts"].values()), 1)
        path.chmod(0o666)
        self.assertFalse(self.observe(self.spec())["sessions"][0]["events"])
        path.chmod(0o600)
        path.unlink()
        private = self.write(self.root / "private.jsonl", [self.claude()], rows=True)
        path.symlink_to(private)
        self.assertFalse(self.observe(self.spec())["sessions"][0]["events"])
        path.unlink()
        os.link(private, path)
        self.assertFalse(self.observe(self.spec())["sessions"][0]["events"])

    def test_invalid_enrollment_cannot_supply_paths_pids_or_unbounded_sources(self):
        invalid = [dict(self.spec(), path="/tmp/escape"), dict(self.spec(), pid=123),
                   self.spec(session="../escape"), self.spec(provider="terminal"),
                   {"provider": [], "session_id": self.session}, self.spec(session=self.session.upper())]
        for spec in invalid:
            with self.subTest(spec=spec), self.assertRaises(ValueError):
                self.observe(spec)
        with self.assertRaises(ValueError):
            self.observe(*([self.spec()] * (MAX_SESSIONS + 1)))
        for limit in (True, 0, 25):
            with self.assertRaises(ValueError):
                self.observe(limit=limit)

    def test_oversized_sources_and_rows_are_bounded_without_content_disclosure(self):
        path = self.claude_path()
        self.write(path, [self.claude(message={"content": "oversized-private" * 2000})], rows=True)
        result = self.observe(self.spec())["sessions"][0]
        self.assertEqual(result["state"], "degraded")
        self.assertFalse(result["events"])
        self.assertNotIn("oversized-private", json.dumps(result))
        with path.open("wb") as stream:
            stream.truncate(64 * 1024 * 1024 + 1)
        result = self.observe(self.spec())["sessions"][0]
        self.assertEqual(result["state"], "unavailable")
        self.assertFalse(result["events"])
        plan = self.write(self.project / ".kist/plan.json", {"tasks": []})
        with plan.open("wb") as stream:
            stream.truncate(512 * 1024 + 1)
        self.assertFalse(self.observe()["tasks"])

    def test_manifest_event_temporal_join_rejects_pre_creation_rows(self):
        self.write_replay([self.replay(at=(self.now - timedelta(seconds=1)).timestamp())])
        self.assertFalse(self.observe(self.spec("kist-replay", self.run))["sessions"][0]["events"])

    def test_project_and_parent_symlinks_fail_closed(self):
        alias = self.root / "alias"
        alias.symlink_to(self.project, target_is_directory=True)
        result = operator_observations(alias, home=self.home, now=self.now)
        self.assertEqual(result["state"], "blocked")
        self.assertFalse(result["tinky_read_capabilities"])
        hidden = self.root / "hidden"
        self.write(hidden / "plan.json", {"tasks": [{"id": 1, "title": "escaped", "status": "todo"}]})
        (self.project / ".kist").symlink_to(hidden, target_is_directory=True)
        self.assertFalse(self.observe()["tasks"])

    def test_tinky_inventory_is_exact_config_unprobed_without_invocation(self):
        config = {"mcpServers": {
            "tinky-vision-control": {"command": "/opt/homebrew/bin/node", "args": [str(self.home / "tinky-vision-mcp/src/server.mjs")],
                                     "env": {"API_TOKEN": "do-not-output"}},
            "isolated-tester": {"command": str(self.home / ".kist/mcp/isolated-tester/bin/isolated-mcp"), "args": []}}}
        path = self.write(self.home / ".mcp.json", config)
        with patch("subprocess.Popen", side_effect=AssertionError("No MCP launch")):
            result = self.observe()["tinky_read_capabilities"]
        for server in result:
            self.assertEqual(server["state"], "configured_unprobed")
            self.assertFalse(server["invoked"])
            self.assertFalse(server["execute"])
            for tool in server["tools"]:
                self.assertNotIn(tool["name"], {"os_type", "os_key", "os_click", "create_session", "run_test", "portal_remote_control"})
        self.assertNotIn("do-not-output", json.dumps(result))
        config["mcpServers"]["tinky-vision-control"]["args"].append("--arbitrary")
        self.write(path, config)
        self.assertEqual(self.observe()["tinky_read_capabilities"][0]["state"], "config_mismatch")
        self.assertFalse(self.observe()["tinky_read_capabilities"][0]["tools"])


if __name__ == "__main__":
    unittest.main()
