"""Read-only status cannot promote saved prose, stale state or a reused PID to live work."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from file_memory_autopilot import (autopilot_status, MAX_FILE, MAX_ITEMS, MAX_WORKER_JOURNAL,
                                  ACTION_POLICY_SHA256, CLAIM_RECOVERY_POLICY_SHA256)
from file_memory_config import set_base_dir
from file_memory_worker_observation import worker_observation_status


class AutopilotTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name).resolve()
        self.home = self.root / "home"
        self.home.mkdir()
        self.project = self.root / "project"
        self.project.mkdir()
        set_base_dir(self.root / "metadata")
        self.now = datetime(2026, 9, 9, 4, 0, tzinfo=timezone.utc)
        self.run_id = "07054E6F-D29F-41FD-ADD2-25433C7926B2"
        self.digest = "a" * 64

    def tearDown(self):
        self.temp.cleanup()

    def write(self, path, value, *, rows=False):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("".join(json.dumps(row) + "\n" for row in value) if rows else json.dumps(value))
        return path

    def status(self, probe=None):
        return autopilot_status(self.project, home=self.home, now=self.now, pid_probe=probe or (lambda _pid: None))

    def mode(self, mode="suggest"):
        return self.write(self.home / ".list/autopilot/config.json", {"mode": mode})

    def mission(self, *, status="running", heartbeat=True):
        root = self.home / "Library/Application Support/BuildRoulette/Missions/69E90EBC"
        state = {"mission_id": "69E90EBC", "run_id": self.run_id, "status": status,
                 "current_stage": 0, "current_attempt": 1, "goal_digest": self.digest,
                 "last_updated_at": self.now.isoformat(), "last_message": "Reviewing the current stage"}
        self.write(root / "DIRECTOR_STATE.json", state)
        self.write(root / "blueprint.json", {"id": "69E90EBC", "goalDigest": self.digest,
                                              "goal": "Build a fixture", "stages": [
                                                  {"id": 0, "title": "Inspect the fixture"},
                                                  {"id": 1, "title": "Propose one change", "objective": "Review a bounded diff"}]})
        beat = dict(state, schema_version=1, executor="BuildRoulette", process_id=123,
                    process_start_unix_microseconds="1700000000000001", updated_at=self.now.isoformat(),
                    heartbeat_interval_seconds=5)
        if heartbeat:
            self.write(root / "DIRECTOR_HEARTBEAT.json", beat)
        return root, beat

    def process(self, _pid):
        return {"process_id": 123, "process_start_unix_microseconds": "1700000000000001",
                "executable": str(self.home / "FortuneWheel/dist/FortuneWheel.app/Contents/MacOS/FortuneWheel")}

    def observation(self, summary="LIST observed a project edit"):
        row = {"id": "list:activity:event1", "observed_at": self.now.isoformat(),
               "summary": summary, "source_uri": "list://activity/event1", "source_path": str(self.project / "code.swift"),
               "authority": "advisory", "executable": False, "actor_attribution": "unknown",
               "content_sha256": hashlib.sha256(summary.encode()).hexdigest()}
        return {"id": "list-observation:1", "source": row["source_uri"], "body": json.dumps(row), "createdAt": self.now.timestamp()}

    def test_empty_status_never_creates_files_or_launches_processes(self):
        before = sorted(str(path) for path in self.root.rglob("*"))
        with patch("subprocess.Popen", side_effect=AssertionError("status must not launch anything")):
            result = self.status()
        self.assertEqual(result["schema_version"], 1)
        self.assertEqual(result["project_root"], str(self.project))
        self.assertEqual(result["mode"], "off")
        self.assertFalse(result["capabilities"]["execute"])
        self.assertFalse(result["capabilities"]["desktop"])
        self.assertEqual(result["current_work"], [])
        self.assertEqual(before, sorted(str(path) for path in self.root.rglob("*")))

    def test_exact_project_plan_and_versioned_shelves_only(self):
        self.mode()
        self.write(self.home / ".kist/plan.json", {"tasks": [{"title": "WRONG GLOBAL PLAN", "status": "inProgress"}]})
        self.write(self.project / ".kist/plan.json", {"tasks": [{"id": 1, "title": "Project task", "status": "inProgress"}]})
        self.write(self.project / ".kist/learning/knowledge-index.jsonl", [self.observation("WRONG GENERIC MEMORY")], rows=True)
        self.write(self.project / ".kist/learning/list-observations-v1.jsonl", [self.observation()], rows=True)
        result = self.status()
        text = json.dumps(result)
        self.assertNotIn("WRONG GLOBAL", text)
        self.assertNotIn("WRONG GENERIC", text)
        self.assertIn("Project task", text)
        self.assertIn("LIST observed a project edit", text)
        self.assertEqual(result["current_work"], [])
        self.assertEqual(result["next_actions"][0]["state"], "unconfirmed")
        self.assertNotIn("updated_at", result["next_actions"][0])

    def test_fresh_joined_director_is_live_but_not_kist_authority(self):
        self.mode()
        root, _ = self.mission()
        result = self.status(self.process)
        self.assertEqual(len(result["current_work"]), 1)
        current = result["current_work"][0]
        self.assertEqual(current["source"], "Build Roulette")
        self.assertIn(str(root / "Workspace"), current["detail"])
        self.assertIn("No Kist mission receipt", current["detail"])
        self.assertFalse(result["capabilities"]["execute"])
        self.assertTrue(any(row["title"] == "Propose one change" for row in result["next_actions"]))

    def test_pid_reuse_missing_birth_foreign_process_or_run_mismatch_never_live(self):
        root, beat = self.mission()
        variants = [dict(beat, process_start_unix_microseconds="different"),
                    dict(beat, process_start_unix_microseconds=None), dict(beat, run_id="wrong"),
                    dict(beat, mission_id="other"), dict(beat, process_id=True)]
        for value in variants:
            self.write(root / "DIRECTOR_HEARTBEAT.json", value)
            self.assertFalse(self.status(self.process)["current_work"])
        self.write(root / "DIRECTOR_HEARTBEAT.json", beat)
        self.assertFalse(self.status(lambda pid: dict(self.process(pid), executable="/bin/zsh"))["current_work"])
        self.assertFalse(self.status(lambda pid: dict(self.process(pid), executable="/tmp/FortuneWheel"))["current_work"])
        self.assertFalse(self.status(lambda pid: None)["current_work"])

    def test_stale_future_missing_or_stopped_director_is_not_running(self):
        root, beat = self.mission()
        for seconds in [-21, 1, 301]:
            self.write(root / "DIRECTOR_HEARTBEAT.json", dict(beat, updated_at=(self.now + timedelta(seconds=seconds)).isoformat()))
            self.assertFalse(self.status(self.process)["current_work"])
        (root / "DIRECTOR_HEARTBEAT.json").unlink()
        self.assertFalse(self.status(self.process)["current_work"])
        self.mission(status="stopped")
        result = self.status(self.process)
        self.assertFalse(result["current_work"])
        self.assertTrue(any(row["state"] == "stopped" for row in result["recent_activity"]))

    def test_runtime_heartbeat_never_implies_a_task_is_running(self):
        path = self.home / ".kist/runtime/heartbeat.json"
        heartbeat = {"at": self.now.isoformat(), "processId": 123, "state": "ok", "intervalSeconds": 300}
        self.write(path, heartbeat)
        result = self.status(self.process)
        self.assertEqual(result["heartbeat"]["state"], "fresh")
        self.assertFalse(result["current_work"])
        self.write(path, dict(heartbeat, at=(self.now - timedelta(hours=1)).isoformat()))
        self.assertEqual(self.status(self.process)["heartbeat"]["state"], "stale")
        self.write(path, dict(heartbeat, at=(self.now + timedelta(seconds=1)).isoformat()))
        self.assertNotIn("heartbeat", self.status(self.process))

    def test_proposals_and_hooks_remain_advisory_redacted_and_project_scoped(self):
        self.mode()
        secret = "password: verysecretvalue \x1b[31m API key=sk_12345678901234567890"
        self.write(self.project / ".kist/learning/list-proposals-v1.jsonl", [
            {"id": "list-proposal:1", "title": "Investigate a pattern", "summary": secret, "createdAt": self.now.timestamp()}], rows=True)
        self.write(self.home / ".list/autopilot/log/a.jsonl", [
            {"ts": self.now.isoformat(), "cwd": str(self.project), "session": "1", "suggestion": secret},
            {"ts": self.now.isoformat(), "cwd": str(self.root / "foreign"), "session": "2", "suggestion": "FOREIGN SECRET"}], rows=True)
        result = self.status()
        text = json.dumps(result)
        self.assertNotIn("verysecretvalue", text)
        self.assertNotIn("12345678901234567890", text)
        self.assertNotIn("FOREIGN SECRET", text)
        self.assertNotIn("\\u001b", text)
        # A raw proposal cannot override a persisted inbox decision or an
        # unavailable decision reader. This fixture has no installed inbox CLI.
        self.assertFalse(any(row["state"] == "proposed" for row in result["next_actions"]))
        self.assertEqual(next(row for row in result["sources"] if row["id"] == "list-proposals")["state"], "unavailable")
        self.assertFalse(result["current_work"])

    def test_project_suggestions_only_surface_current_pending_inbox_revisions(self):
        raw_path = self.project / ".kist/learning/list-proposals-v1.jsonl"
        self.write(raw_path, [{"id": "list-proposal:old", "title": "OLD RAW PROPOSAL",
                               "summary": "already reviewed", "createdAt": self.now.timestamp()}], rows=True)
        inbox = {"state": "available", "generated_at": self.now.isoformat(), "projects": [{
            "id": "a" * 64, "path": str(self.project), "state": "available", "items": [
                {"id": "list-proposal:" + "b" * 64, "title": "Pending inbox revision", "summary": "Review only",
                 "review_state": "pending", "changed": True, "updated_at": self.now.isoformat()},
                {"id": "list-proposal:" + "c" * 64, "title": "REVIEWED TITLE", "summary": "Saved decision",
                 "review_state": "reviewed", "changed": False, "updated_at": self.now.isoformat()},
                {"id": "list-proposal:" + "d" * 64, "title": "DISMISSED TITLE", "summary": "Saved decision",
                 "review_state": "dismissed", "changed": False, "updated_at": self.now.isoformat()}]}]}
        before = raw_path.read_bytes()
        with patch("file_memory_suggestion_inbox.suggestion_inbox_status", return_value=inbox) as reader:
            result = self.status()
        reader.assert_called_once_with(home=self.home)
        proposed = [row for row in result["next_actions"] if row["state"] == "proposed"]
        self.assertEqual([row["title"] for row in proposed], ["Pending inbox revision"])
        self.assertIn("Changed since its last review", proposed[0]["detail"])
        source = next(row for row in result["sources"] if row["id"] == "list-proposals")
        self.assertIn("1 pending; 1 reviewed; 1 dismissed", source["detail"])
        for private in ("OLD RAW PROPOSAL", "REVIEWED TITLE", "DISMISSED TITLE"):
            self.assertNotIn(private, json.dumps(result))
        self.assertEqual(raw_path.read_bytes(), before)
        self.assertFalse(result["capabilities"]["execute"])

    def test_symlink_roots_parents_files_and_oversized_sources_are_rejected(self):
        target = self.root / "foreign"
        target.mkdir()
        self.write(target / "plan.json", {"tasks": [{"title": "ESCAPED", "status": "todo"}]})
        (self.project / ".kist").symlink_to(target, target_is_directory=True)
        self.assertNotIn("ESCAPED", json.dumps(self.status()))
        alias = self.root / "alias"
        alias.symlink_to(self.project, target_is_directory=True)
        self.assertEqual(autopilot_status(alias, home=self.home, now=self.now)["mode"], "blocked")
        (self.project / ".kist").unlink()
        self.write(self.project / ".kist/plan.json", {"tasks": []})
        (self.project / ".kist/plan.json").write_bytes(b" " * (MAX_FILE + 1))
        self.assertFalse(self.status()["next_actions"])

    def test_malformed_duplicate_keys_future_events_and_unknown_mode_fail_closed(self):
        config = self.mode()
        config.write_text('{"mode":"off","mode":"suggest"}')
        self.assertEqual(self.status()["mode"], "blocked")
        self.mode("auto")
        self.assertEqual(self.status()["mode"], "blocked")
        event = self.observation()
        body = json.loads(event["body"])
        body["observed_at"] = (self.now + timedelta(days=1)).isoformat()
        event["body"] = json.dumps(body)
        self.write(self.project / ".kist/learning/list-observations-v1.jsonl", [event], rows=True)
        self.assertFalse(self.status()["recent_activity"])

    def test_many_plan_rows_are_bounded_and_reads_do_not_update_sources(self):
        self.mode()
        path = self.write(self.project / ".kist/plan.json", {"tasks": [
            {"id": index, "title": "Task {}".format(index), "status": "todo"} for index in range(500)]})
        original = path.read_bytes()
        stamp = path.stat().st_mtime_ns
        first = self.status()
        second = self.status()
        self.assertLessEqual(len(first["next_actions"]), MAX_ITEMS)
        self.assertEqual(first, second)
        self.assertEqual(original, path.read_bytes())
        self.assertEqual(stamp, path.stat().st_mtime_ns)

    def test_malformed_status_types_and_boolean_heartbeat_numbers_never_run(self):
        self.write(self.project / ".kist/plan.json", {"tasks": [{"title": "Malformed", "status": {"value": "todo"}}]})
        root, beat = self.mission()
        state = json.loads((root / "DIRECTOR_STATE.json").read_text())
        self.write(root / "DIRECTOR_STATE.json", dict(state, status=["running"]))
        self.assertFalse(self.status(self.process)["current_work"])
        self.assertFalse(self.status(self.process)["next_actions"])
        self.write(root / "DIRECTOR_STATE.json", state)
        for key in ["schema_version", "current_attempt"]:
            self.write(root / "DIRECTOR_HEARTBEAT.json", dict(beat, **{key: True}))
            self.assertFalse(self.status(self.process)["current_work"])
        self.write(root / "DIRECTOR_HEARTBEAT.json", beat)
        self.assertFalse(self.status(lambda pid: dict(self.process(pid), executable=None))["current_work"])

    def test_latest_mission_uses_event_time_and_writable_sources_are_rejected(self):
        root, _beat = self.mission(status="stopped")
        second = root.parent / "SECOND"
        state = json.loads((root / "DIRECTOR_STATE.json").read_text())
        blueprint = json.loads((root / "blueprint.json").read_text())
        self.write(second / "DIRECTOR_STATE.json", dict(state, mission_id="SECOND", last_updated_at=(self.now - timedelta(days=1)).isoformat()))
        self.write(second / "blueprint.json", dict(blueprint, id="SECOND", stages=[{"id": 0, "title": "OLD MISSION"}]))
        result = self.status()
        self.assertNotIn("OLD MISSION", json.dumps(result))
        path = self.write(self.project / ".kist/plan.json", {"tasks": [{"id": 1, "title": "WRITABLE", "status": "todo"}]})
        path.chmod(0o666)
        self.assertNotIn("WRITABLE", json.dumps(self.status()))

    def test_older_active_run_remains_visible_beside_newer_idle_mission(self):
        self.mode()
        root, beat = self.mission()
        state = json.loads((root / "DIRECTOR_STATE.json").read_text())
        blueprint = json.loads((root / "blueprint.json").read_text())
        self.write(root / "DIRECTOR_STATE.json", dict(state, last_updated_at=(self.now - timedelta(minutes=1)).isoformat()))
        newer = root.parent / "NEWER"
        self.write(newer / "DIRECTOR_STATE.json", dict(state, mission_id="NEWER", status="idle"))
        self.write(newer / "blueprint.json", dict(blueprint, id="NEWER", stages=[{"id": 0, "title": "New saved mission"}]))
        self.write(newer / "DIRECTOR_HEARTBEAT.json", dict(beat, mission_id="NEWER", status="idle"))
        result = self.status(self.process)
        self.assertEqual(len(result["current_work"]), 1)
        self.assertIn("69E90EBC", result["current_work"][0]["id"])
        self.assertTrue(any(row["title"] == "New saved mission" for row in result["next_actions"]))
        source = next(row for row in result["sources"] if row["id"] == "wheelspin")
        self.assertIn("2 mission folders inspected; 2 readable", source["detail"])
        self.assertIn("1 confirmed live runs and 1 saved mission", source["detail"])
        self.assertTrue(result["summary"].startswith("Observation mode."))
        self.assertNotIn("preparing", result["summary"])

    def test_stopped_failed_and_paused_current_stage_precedes_dependent_plans(self):
        for status in ["stopped", "failed", "paused"]:
            self.mission(status=status)
            rows = self.status(self.process)["next_actions"]
            self.assertEqual(rows[0]["state"], "resume_review")
            self.assertEqual(rows[0]["title"], "Resume review: Inspect the fixture")
            self.assertIn("Current stage is unfinished", rows[0]["detail"])
            self.assertEqual(rows[1]["title"], "Propose one change")
            self.assertIn("After the current stage passes", rows[1]["detail"])

    def test_completed_stage_claims_require_known_unique_integer_ids(self):
        root, _ = self.mission(status="stopped")
        state = json.loads((root / "DIRECTOR_STATE.json").read_text())
        for completed in [[True], [99], [0, 0], "0", {"0": True}]:
            self.write(root / "DIRECTOR_STATE.json", dict(state, completed_stages=completed))
            result = self.status(self.process)
            self.assertFalse(result["current_work"])
            self.assertFalse(result["next_actions"])
        self.write(root / "DIRECTOR_STATE.json", dict(state, completed_stages=[0]))
        self.assertFalse(any(row["state"] == "resume_review" for row in self.status()["next_actions"]))

    def worker(self, status="idle", *, active=False, outcome="active", select_workspace=False):
        root = self.home / "Library/Application Support/BuildRoulette/Worker"
        worker_id = "A2D6F2A1-7341-4105-A847-3F788C3C6216"
        claim_id = "94607B26-4DAC-4C4B-B795-FCE7D2C72538"
        request_id = "D0D12B41-C1CE-4972-8A58-10C22EF12F17"
        beat = {"schema_version": 1, "executor": "BuildRoulette", "worker_id": worker_id,
                "process_id": 123, "process_start_unix_microseconds": "1700000000000001",
                "updated_at": self.now.isoformat(), "heartbeat_interval_seconds": 5, "status": status}
        journal = {"schemaVersion": 1, "limits": {"missionSeconds": 1800, "claudeTurnsPerMission": 8,
                                                   "claudeTurnsPerDay": 24, "paidAPIMicroUSDPerDay": 0},
                   "requests": [], "claims": [], "controls": [], "turnReservations": []}
        projection = {"heartbeat": beat, "lastMessage": "password: worker-private-value"}
        if active:
            mission, _ = self.mission(heartbeat=False)
            (mission / "Workspace").mkdir(exist_ok=True)
            if select_workspace:
                self.project = mission / "Workspace"
            start = (self.now - timedelta(seconds=1)).isoformat()
            claim = {"id": claim_id, "requestID": request_id, "packetDirectory": str(mission),
                     "missionID": mission.name, "goalDigest": self.digest, "workerID": worker_id,
                     "claimedAt": start, "deadline": (self.now + timedelta(minutes=29)).isoformat(),
                     "turnsReserved": 1, "outcome": outcome, "detail": "secret journal prose"}
            request = {"id": request_id, "packetDirectory": str(mission), "missionID": mission.name,
                       "goalDigest": self.digest, "createdAt": start, "status": "claimed", "claimID": claim_id}
            journal["claims"].append(claim)
            journal["requests"].append(request)
            journal["turnReservations"].append({"claimID": claim_id, "createdAt": start,
                                                 "day": self.now.date().isoformat()})
            if status != "idle":
                beat["active_claim_id"] = claim_id
            projection["current"] = {"claimID": claim_id, "packetDirectory": str(mission),
                                     "state": json.loads((mission / "DIRECTOR_STATE.json").read_text()),
                                     "configuration": {"environment": "never expose me"},
                                     "entries": [{"text": "secret worker transcript"}]}
        self.write(root / "WORKER_HEARTBEAT.json", beat)
        self.write(root / "WORKER_STATUS.json", projection)
        self.write(root / "journal.json", journal)
        return root, beat, projection, journal

    def test_worker_idle_is_verified_service_not_current_work_or_action_authority(self):
        self.worker()
        result = self.status(self.process)
        worker = result["worker"]
        self.assertEqual(worker["state"], "idle")
        self.assertTrue(worker["process_verified"])
        self.assertFalse(worker["explicit_mission_execution"])
        self.assertFalse(worker["project_work_verified"])
        self.assertFalse(result["current_work"])
        for key in ("desktop", "model_initiative", "per_action_caps"):
            self.assertFalse(worker[key])
        self.assertFalse(result["capabilities"]["execute"])
        self.assertFalse(result["capabilities"]["desktop"])
        early_sources = result["sources"][:8]
        self.assertTrue(any(row["id"] == "worker-service" and row["state"] == "idle" for row in early_sources))
        limits = next(row for row in early_sources if row["id"] == "worker-limits")
        for phrase in ("8 Claude turns/mission", "24/day", "30 minutes/mission", "paid API $0/day", "no per-action cap"):
            self.assertIn(phrase, limits["detail"])
        self.assertNotIn("worker-private-value", json.dumps(result))

    def reviewed_worker(self, *, active=False):
        root, beat, projection, journal = self.worker("working" if active else "idle", active=True,
                                                     outcome="active" if active else "unknown")
        action_state = "dispatched" if active else "unknown"
        summary = self.action_summary(state=action_state, count=1)
        claim = journal["claims"][0]
        row = {"actionID": summary["currentActionID"], "claimID": claim["id"], "missionID": claim["missionID"],
               "scope": summary["currentScope"], "operation": summary["currentOperation"], "state": action_state,
               "originalRecordSHA256": "a" * 64, "actionPolicySHA256": ACTION_POLICY_SHA256,
               "receiptVerified": False, "markerState": "consumed", "explanation": "Outcome is unverified."}
        projection.update(hostActions=summary, actionReview={"schemaVersion": 1, "displayOnly": True,
            "unresolvedActions": 1, "omittedActions": 0, "actions": [row],
            "limitations": ["Review cannot clear an unknown outcome."], "nextSteps": ["Inspect independent evidence."]})
        self.write(root / "WORKER_STATUS.json", projection)
        return root, beat, projection, journal

    def test_recovery_evidence_flows_to_global_and_project_without_private_reads_or_mutation(self):
        self.reviewed_worker()
        before = {str(path): path.read_bytes() for path in self.home.rglob("*") if path.is_file()}
        with patch("subprocess.Popen", side_effect=AssertionError("No review process")):
            global_status = worker_observation_status(home=self.home, now=self.now, pid_probe=self.process)
            project_status = self.status(self.process)
        review = global_status["recovery_review"]
        self.assertEqual(review["state"], "runtime_reported")
        self.assertEqual(review, project_status["recovery_review"])
        self.assertEqual(review["unresolved_actions"], 1)
        self.assertEqual(review["actions"][0]["state"], "unknown")
        self.assertTrue(global_status["attention_required"])
        self.assertEqual(global_status["current_work"], [])
        self.assertEqual(before, {str(path): path.read_bytes() for path in self.home.rglob("*") if path.is_file()})
        self.assertNotIn("secret journal prose", json.dumps(global_status))

    def test_optional_missing_bad_and_stale_review_preserves_existing_worker_blockers(self):
        root, beat, projection, _journal = self.reviewed_worker()
        for data in (None, dict(projection["actionReview"], unresolvedActions=0)):
            changed = dict(projection)
            if data is None:
                del changed["actionReview"]
            else:
                changed["actionReview"] = data
            self.write(root / "WORKER_STATUS.json", changed)
            status = worker_observation_status(home=self.home, now=self.now, pid_probe=self.process)
            self.assertEqual(status["recovery_review"]["state"], "unavailable")
            self.assertTrue(status["attention_required"])
            self.assertEqual(status["worker"]["host_actions"]["unresolved_actions"], 1)
            self.assertEqual(status["state"], "idle")
        self.write(root / "WORKER_STATUS.json", projection)
        status = worker_observation_status(home=self.home, now=self.now + timedelta(seconds=21), pid_probe=self.process)
        self.assertEqual(status["recovery_review"]["state"], "unavailable")
        self.assertEqual(status["recovery_review"]["actions"], [])
        self.assertTrue(status["attention_required"])

    def test_active_dispatched_review_does_not_label_live_work_interrupted(self):
        self.reviewed_worker(active=True)
        status = worker_observation_status(home=self.home, now=self.now, pid_probe=self.process)
        self.assertEqual(status["recovery_review"]["state"], "runtime_reported")
        self.assertEqual(status["recovery_review"]["actions"][0]["state"], "dispatched")
        self.assertFalse(status["attention_required"])
        self.assertEqual(status["current_work"][0]["state"], "running")

    def test_global_worker_observation_does_not_inspect_project_or_catalog(self):
        self.worker()
        before = {str(path): path.read_bytes() for path in self.home.rglob("*") if path.is_file()}
        # A selected project or catalog can be unavailable without hiding the service.
        with patch("file_memory_autopilot._list_memory", side_effect=AssertionError("no project read")), \
                patch("file_memory_autopilot._plan", side_effect=AssertionError("no project plan")), \
                patch("subprocess.Popen", side_effect=AssertionError("observation cannot launch work")):
            result = worker_observation_status(home=self.home, now=self.now, pid_probe=self.process)
        self.assertEqual(result["state"], "idle")
        self.assertTrue(result["worker"]["process_verified"])
        self.assertIsNone(result["project_scope"])
        self.assertFalse(result["worker"]["project_work_verified"])
        self.assertFalse(result["executable"])
        self.assertFalse(result["accepted"])
        self.assertEqual(before, {str(path): path.read_bytes() for path in self.home.rglob("*") if path.is_file()})

    def test_global_worker_observation_joins_mission_without_exposing_transcript(self):
        self.worker("working", active=True)
        result = worker_observation_status(home=self.home, now=self.now, pid_probe=self.process)
        self.assertEqual(result["state"], "working")
        self.assertTrue(result["worker"]["explicit_mission_execution"])
        self.assertFalse(result["worker"]["project_work_verified"])
        self.assertEqual(result["worker"]["mission"]["stage_title"], "Inspect the fixture")
        self.assertFalse(result["worker"]["mission"]["accepted"])
        for secret in ("worker-private-value", "secret journal prose", "secret worker transcript", "never expose me"):
            self.assertNotIn(secret, json.dumps(result))

    def test_global_worker_observation_requires_fresh_original_process(self):
        self.worker("working", active=True)
        for instant, probe in ((self.now + timedelta(seconds=21), self.process),
                               (self.now, lambda _pid: dict(self.process(_pid), process_start_unix_microseconds="1"))):
            result = worker_observation_status(home=self.home, now=instant, pid_probe=probe)
            self.assertEqual(result["state"], "unknown")
            self.assertFalse(result["worker"]["process_verified"])
            self.assertNotIn("mission", result["worker"])
            self.assertEqual(result["current_work"], [])
            self.assertIn("unknown", result["summary"])

    def test_global_idle_blocker_and_review_survive_unavailable_project(self):
        root, _beat, projection, _journal = self.worker("idle", active=True, outcome="unknown")
        projection["hostActions"] = self.action_summary(state="unknown", count=1)
        self.write(root / "WORKER_STATUS.json", projection)
        self.project.rmdir()
        from file_memory_autopilot import _directory
        def local_directory(path):
            if path == self.project:
                raise AssertionError("A global read must never inspect the unavailable project")
            return _directory(path)
        before = {str(path): path.read_bytes() for path in self.home.rglob("*") if path.is_file()}
        with patch("file_memory_autopilot._directory", side_effect=local_directory), \
                patch("subprocess.Popen", side_effect=AssertionError("No work may start")):
            result = worker_observation_status(home=self.home, now=self.now, pid_probe=self.process)
        self.assertEqual(result["state"], "idle")
        self.assertEqual(result["summary"], "Idle — recovery review required.")
        self.assertTrue(result["attention_required"])
        self.assertEqual(result["current_work"], [])
        self.assertEqual(result["next_actions"][0]["state"], "review_required")
        self.assertIn("must not be replayed", result["next_actions"][0]["detail"])
        action = next(row for row in result["sources"] if row["id"] == "worker-current-action")
        self.assertEqual(action["state"], "review_required")
        self.assertEqual(before, {str(path): path.read_bytes() for path in self.home.rglob("*") if path.is_file()})

    def test_global_verified_never_started_history_does_not_make_idle_blocked(self):
        self.claim_recovery_fixture()
        result = worker_observation_status(home=self.home, now=self.now, pid_probe=self.process)
        self.assertEqual(result["worker"]["recovery"]["historical_unknown_claims"], 1)
        self.assertEqual(result["worker"]["recovery"]["effective_unresolved_claims"], 0)
        self.assertFalse(result["attention_required"])
        self.assertEqual(result["next_actions"], [])
        self.assertEqual(result["summary"], "Worker is idle. No active mission is reported.")
        self.assertTrue(any(row["state"] == "history_retained" for row in result["sources"]))

    def test_global_action_report_never_adds_a_second_running_item(self):
        root, _beat, projection, _journal = self.worker("working", active=True)
        self.write(root / "WORKER_STATUS.json", dict(projection, hostActions=self.action_summary(state="dispatched", count=1)))
        result = worker_observation_status(home=self.home, now=self.now, pid_probe=self.process)
        self.assertFalse(result["attention_required"])
        self.assertEqual(len(result["current_work"]), 1)
        self.assertIn("no selected-project ownership", result["current_work"][0]["detail"])
        self.assertEqual(result["current_work"][0]["updated_at"], self.now.isoformat(timespec="seconds"))
        self.assertFalse(result["accepted"])
        action = next(row for row in result["sources"] if row["id"] == "worker-current-action")
        self.assertEqual(action["state"], "runtime_reported")

    def action_summary(self, *, state=None, count=0):
        value = {"schemaVersion": 1, "policySHA256": ACTION_POLICY_SHA256,
                 "actionsPerMission": 64, "actionsPerDay": 256,
                 "totalReserved": count, "unresolvedActions": 0}
        if state:
            item = {"ActionID": "5965472D-AB33-4D0D-805B-FDB4931B17E5", "Operation": "check",
                    "Scope": "source", "State": state}
            value.update({"last" + key: val for key, val in item.items()})
            if state in {"reserved", "dispatched", "unknown"}:
                value["unresolvedActions"] = 1
                value.update({"current" + key: val for key, val in item.items()})
        return value

    def test_worker_reports_exact_host_action_caps_without_execution_or_acceptance_authority(self):
        root, _beat, projection, _journal = self.worker()
        self.write(root / "WORKER_STATUS.json", dict(projection, hostActions=self.action_summary()))
        result = self.status(self.process)
        worker = result["worker"]
        self.assertTrue(worker["per_action_caps"])
        self.assertEqual(worker["host_actions"]["state"], "runtime_reported")
        self.assertEqual(worker["host_actions"]["actions_per_mission"], 64)
        self.assertEqual(worker["host_actions"]["actions_per_day"], 256)
        self.assertFalse(worker["host_actions"]["hard_containment"])
        self.assertFalse(worker["host_actions"]["acceptance_verified"])
        self.assertFalse(result["capabilities"]["execute"])
        self.assertFalse(worker["desktop"])
        self.assertFalse(worker["model_initiative"])
        self.assertFalse(result["current_work"])
        source = next(row for row in result["sources"] if row["id"] == "worker-actions")
        self.assertIn("64 actions/mission", source["detail"])
        self.assertIn("256/day", source["detail"])
        self.assertNotIn("no per-action cap", next(row for row in result["sources"] if row["id"] == "worker-limits")["detail"])

    def test_worker_action_caps_require_fresh_exact_process_and_coherent_claim_projection(self):
        root, beat, projection, journal = self.worker("working", active=True, select_workspace=True)
        projection["hostActions"] = self.action_summary(state="dispatched", count=1)
        self.write(root / "WORKER_STATUS.json", projection)
        self.assertTrue(self.status(self.process)["worker"]["per_action_caps"])
        self.assertFalse(self.status(lambda pid: dict(self.process(pid), process_start_unix_microseconds="reused"))["worker"]["per_action_caps"])
        self.assertFalse(self.status(lambda pid: dict(self.process(pid), executable="/tmp/FortuneWheel"))["worker"]["per_action_caps"])
        for age in [-21, 1]:
            altered = dict(beat, updated_at=(self.now + timedelta(seconds=age)).isoformat())
            self.write(root / "WORKER_HEARTBEAT.json", altered)
            self.write(root / "WORKER_STATUS.json", dict(projection, heartbeat=altered))
            self.assertFalse(self.status(self.process)["worker"]["per_action_caps"])
        self.write(root / "WORKER_HEARTBEAT.json", beat)
        self.write(root / "WORKER_STATUS.json", projection)
        journal["claims"][0]["goalDigest"] = "b" * 64
        self.write(root / "journal.json", journal)
        self.assertFalse(self.status(self.process)["worker"]["per_action_caps"])

    def test_actual_worker_summary_policy_extension_keeps_unknown_action_visible(self):
        # Public metadata shape captured from the installed worker on Sept 10;
        # no action arguments, private journal records or live fixture reads.
        value = {"schemaVersion": 1, "policySHA256": ACTION_POLICY_SHA256,
                 "actionsPerDay": 256, "actionsPerMission": 64, "totalReserved": 8, "unresolvedActions": 1,
                 "currentActionID": "BDF24A93-8E3C-4746-AB01-357BB857BA3E", "currentOperation": "replace_file",
                 "currentScope": "packet", "currentState": "unknown", "currentPolicySHA256": ACTION_POLICY_SHA256,
                 "lastActionID": "BDF24A93-8E3C-4746-AB01-357BB857BA3E", "lastOperation": "replace_file",
                 "lastScope": "packet", "lastState": "unknown", "lastPolicySHA256": ACTION_POLICY_SHA256}
        root, _beat, projection, _journal = self.worker()
        for legacy in (False, True):
            sample = dict(value)
            if legacy:
                del sample["currentPolicySHA256"]
                del sample["lastPolicySHA256"]
            self.write(root / "WORKER_STATUS.json", dict(projection, hostActions=sample))
            result = worker_observation_status(home=self.home, now=self.now, pid_probe=self.process)
            self.assertTrue(result["worker"]["per_action_caps"], legacy)
            actions = result["worker"]["host_actions"]
            self.assertEqual(actions["total_reserved"], 8)
            self.assertEqual(actions["unresolved_actions"], 1)
            self.assertEqual(actions["current_action"]["state"], "unknown")
            if not legacy:
                self.assertEqual(actions["current_action"]["policy_sha256"], ACTION_POLICY_SHA256)
                self.assertEqual(actions["last_action"]["policy_sha256"], ACTION_POLICY_SHA256)
            self.assertTrue(result["attention_required"])
            self.assertEqual(result["current_work"], [])
            self.assertFalse(result["accepted"])
            self.assertFalse(actions["acceptance_verified"])

    def test_record_policy_extension_rejects_partial_unknown_and_foreign_actions(self):
        root, _beat, projection, _journal = self.worker()
        valid = dict(self.action_summary(state="unknown", count=1),
                     currentPolicySHA256=ACTION_POLICY_SHA256, lastPolicySHA256=ACTION_POLICY_SHA256)
        variants = []
        for name in ("currentPolicySHA256", "lastPolicySHA256"):
            for invalid in (None, True, [], "b" * 64, ACTION_POLICY_SHA256.upper()):
                variants.append(dict(valid, **{name: invalid}))
            partial = dict(valid)
            del partial[name]
            variants.append(partial)
        variants.extend([
            dict(self.action_summary(), currentPolicySHA256=ACTION_POLICY_SHA256),
            dict(self.action_summary(state="observed", count=1), currentPolicySHA256=ACTION_POLICY_SHA256),
            dict(valid, currentOperation="send_email", lastOperation="send_email"),
            dict(valid, currentScope="outreach", lastScope="outreach"),
            dict(valid, currentScope="outreach", lastScope="outreach",
                 currentPolicySHA256="b" * 64, lastPolicySHA256="b" * 64),
        ])
        for value in variants:
            with self.subTest(value=value):
                self.write(root / "WORKER_STATUS.json", dict(projection, hostActions=value))
                result = worker_observation_status(home=self.home, now=self.now, pid_probe=self.process)
                self.assertFalse(result["worker"]["per_action_caps"])
                self.assertNotIn("host_actions", result["worker"])
                self.assertEqual(result["current_work"], [])
                self.assertFalse(result["executable"])

    def test_record_policy_extension_accepts_completed_last_record_without_current(self):
        root, _beat, projection, _journal = self.worker()
        value = dict(self.action_summary(state="observed", count=1), lastPolicySHA256=ACTION_POLICY_SHA256)
        self.write(root / "WORKER_STATUS.json", dict(projection, hostActions=value))
        result = worker_observation_status(home=self.home, now=self.now, pid_probe=self.process)
        self.assertTrue(result["worker"]["per_action_caps"])
        self.assertNotIn("current_action", result["worker"]["host_actions"])
        self.assertEqual(result["worker"]["host_actions"]["last_action"]["policy_sha256"], ACTION_POLICY_SHA256)
        self.assertFalse(result["attention_required"])

    def test_worker_action_summary_rejects_policy_drift_types_extra_content_and_inconsistent_metadata(self):
        root, _beat, projection, _journal = self.worker()
        valid = self.action_summary(state="observed", count=1)
        variants = [dict(valid, **changes) for changes in (
            {"schemaVersion": True}, {"schemaVersion": 2}, {"policySHA256": "b" * 64},
            {"actionsPerMission": 65}, {"actionsPerDay": 257}, {"actionsPerDay": True},
            {"totalReserved": 4097}, {"totalReserved": -1}, {"totalReserved": True},
            {"unresolvedActions": 2}, {"unresolvedActions": False},
            {"arguments": {"content": "PRIVATE BODY"}}, {"path": "/PRIVATE SOURCE"},
            {"lastActionID": "bad"}, {"lastOperation": "Bash"}, {"lastScope": "authority"},
            {"lastState": "accepted"}, {"lastState": ["observed"]}, {"lastActionID": None},
            {"currentState": "unknown"}, {"totalReserved": 0})]
        missing = dict(valid)
        del missing["lastScope"]
        variants.extend([missing, {}, [], None])
        for value in variants:
            self.write(root / "WORKER_STATUS.json", dict(projection, hostActions=value))
            result = self.status(self.process)
            self.assertFalse(result["worker"]["per_action_caps"], value)
            self.assertNotIn("PRIVATE BODY", json.dumps(result))
            self.assertNotIn("PRIVATE SOURCE", json.dumps(result))

    def test_worker_unknown_action_is_recovery_metadata_not_active_project_work(self):
        root, _beat, projection, _journal = self.worker()
        self.write(root / "WORKER_STATUS.json", dict(projection, hostActions=self.action_summary(state="unknown", count=1)))
        # The public status reads no action arguments, permits, or unverified raw ledger bodies.
        self.write(root / "ACTIONS_V1.json", {"records": [{"arguments": "PRIVATE ACTION BODY"}]})
        before = {path.name: (path.read_bytes(), path.stat().st_mtime_ns) for path in root.iterdir()}
        with patch("subprocess.Popen", side_effect=AssertionError("status must remain read-only")):
            result = self.status(self.process)
        self.assertEqual(result["worker"]["host_actions"]["current_action"]["state"], "unknown")
        self.assertEqual(result["worker"]["recovery"]["state"], "review_required")
        self.assertEqual(result["worker"]["recovery"]["unresolved_actions"], 1)
        self.assertTrue(any("unresolved host action" in row for row in result["blockers"]))
        self.assertFalse(result["current_work"])
        self.assertNotIn("PRIVATE ACTION BODY", json.dumps(result))
        self.assertEqual(before, {path.name: (path.read_bytes(), path.stat().st_mtime_ns) for path in root.iterdir()})

    def test_worker_live_pending_action_and_recent_observation_remain_runtime_reported(self):
        root, _beat, projection, _journal = self.worker("working", active=True, select_workspace=True)
        self.write(root / "WORKER_STATUS.json", dict(projection, hostActions=self.action_summary(state="dispatched", count=1)))
        result = self.status(self.process)
        self.assertEqual(len(result["current_work"]), 1)  # joined mission only, never another action claim
        self.assertEqual(result["worker"]["recovery"]["state"], "clear")
        current = next(row for row in result["sources"] if row["id"] == "worker-current-action")
        self.assertEqual(current["state"], "runtime_reported")
        self.assertIn("No selected-project execution", current["detail"])
        self.write(root / "WORKER_STATUS.json", dict(projection, hostActions=self.action_summary(state="observed", count=1)))
        result = self.status(self.process)
        self.assertNotIn("current_action", result["worker"]["host_actions"])
        self.assertEqual(result["worker"]["host_actions"]["last_action"]["state"], "observed")
        self.assertTrue(any(row["id"] == "worker-last-action" for row in result["sources"]))
        self.assertFalse(result["worker"]["host_actions"]["acceptance_verified"])

    def test_worker_fresh_exact_join_shows_only_matching_workspace_current_work(self):
        self.worker("working", active=True, select_workspace=True)
        result = self.status(self.process)
        worker = result["worker"]
        self.assertEqual(worker["state"], "working")
        self.assertTrue(worker["explicit_mission_execution"])
        self.assertTrue(worker["project_work_verified"])
        self.assertEqual(len(result["current_work"]), 1)
        self.assertEqual(result["current_work"][0]["source"], "Build Roulette worker")
        self.assertIn("completion is unverified", result["current_work"][0]["detail"])
        text = json.dumps(result)
        for secret in ("secret journal prose", "never expose me", "secret worker transcript"):
            self.assertNotIn(secret, text)
        self.assertFalse(result["capabilities"]["execute"])

    def test_worker_foreign_mission_is_global_service_only(self):
        self.worker("working", active=True)
        result = self.status(self.process)
        self.assertEqual(result["worker"]["state"], "working")
        self.assertTrue(result["worker"]["explicit_mission_execution"])
        self.assertFalse(result["worker"]["project_work_verified"])
        self.assertFalse(result["current_work"])
        source = next(row for row in result["sources"] if row["id"] == "worker-service")
        self.assertIn("Separate workspace", source["detail"])

    def test_worker_pid_reuse_stale_future_missing_or_mismatched_projection_is_unknown(self):
        root, beat, projection, _journal = self.worker()
        for process in (lambda _: None, lambda pid: dict(self.process(pid), process_start_unix_microseconds="reused"),
                        lambda pid: dict(self.process(pid), executable="/tmp/FortuneWheel"),
                        lambda pid: dict(self.process(pid), process_id=999)):
            self.assertEqual(self.status(process)["worker"]["state"], "unknown")
        for changes in ({"updated_at": (self.now - timedelta(seconds=21)).isoformat()},
                        {"updated_at": (self.now + timedelta(seconds=1)).isoformat()},
                        {"process_id": True}, {"schema_version": True}, {"heartbeat_interval_seconds": True},
                        {"process_start_unix_microseconds": None}, {"worker_id": "not-a-uuid"}, {"status": []}):
            altered = dict(beat, **changes)
            self.write(root / "WORKER_HEARTBEAT.json", altered)
            self.write(root / "WORKER_STATUS.json", dict(projection, heartbeat=altered))
            self.assertEqual(self.status(self.process)["worker"]["state"], "unknown")
        self.write(root / "WORKER_HEARTBEAT.json", beat)
        self.write(root / "WORKER_STATUS.json", dict(projection, heartbeat=dict(beat, schema_version=True)))
        self.assertEqual(self.status(self.process)["worker"]["state"], "unknown")
        (root / "WORKER_STATUS.json").unlink()
        self.assertEqual(self.status(self.process)["worker"]["state"], "unknown")

    def test_worker_claim_goal_request_run_and_packet_mismatch_never_current(self):
        root, _beat, projection, journal = self.worker("working", active=True, select_workspace=True)
        for key, value in (("goalDigest", "b" * 64), ("requestID", self.run_id),
                           ("workerID", self.run_id), ("packetDirectory", str(self.home)), ("turnsReserved", 2)):
            altered = json.loads(json.dumps(journal))
            altered["claims"][0][key] = value
            self.write(root / "journal.json", altered)
            result = self.status(self.process)
            self.assertEqual(result["worker"]["state"], "unknown")
            self.assertFalse(result["worker"]["explicit_mission_execution"])
            self.assertFalse(result["current_work"])
        self.write(root / "journal.json", journal)
        for key, value in (("run_id", "12345678-1234-4123-8123-123456789012"),
                           ("goal_digest", "b" * 64), ("current_stage", True), ("status", "completed")):
            altered = json.loads(json.dumps(projection))
            altered["current"]["state"][key] = value
            self.write(root / "WORKER_STATUS.json", altered)
            self.assertFalse(self.status(self.process)["current_work"])
        self.write(root / "WORKER_STATUS.json", projection)
        workspace = self.project
        workspace.rmdir()
        workspace.symlink_to(self.root, target_is_directory=True)
        result = autopilot_status(workspace, home=self.home, now=self.now, pid_probe=self.process)
        self.assertEqual(result["mode"], "blocked")

    def test_worker_unknown_recovery_claims_do_not_replay_or_disappear(self):
        root, _beat, _projection, _journal = self.worker("idle", active=True, outcome="unknown")
        original = {path.name: (path.read_bytes(), path.stat().st_mtime_ns) for path in root.iterdir()}
        with patch("subprocess.Popen", side_effect=AssertionError("No worker launch or replay")):
            result = self.status(self.process)
        self.assertEqual(result["worker"]["state"], "idle")
        self.assertEqual(result["worker"]["recovery"], {"state": "review_required", "unknown_claims": 1})
        self.assertTrue(any(row["id"] == "worker-recovery" and row["state"] == "unknown" for row in result["sources"][:8]))
        self.assertTrue(any("reconciliation" in item for item in result["blockers"]))
        self.assertFalse(result["current_work"])
        self.assertEqual(original, {path.name: (path.read_bytes(), path.stat().st_mtime_ns) for path in root.iterdir()})

    def claim_recovery_fixture(self):
        root, beat, projection, journal = self.worker("idle", active=True, outcome="unknown")
        claim = journal["claims"][0]
        claim["turnsReserved"] = 0
        journal["turnReservations"] = []
        boot = "F4BFBA98-3275-4374-A81A-3B97B88021D8"
        claim["origin"] = {"schemaVersion": 1, "policySHA256": CLAIM_RECOVERY_POLICY_SHA256,
            "workerID": claim["workerID"], "processID": 122, "processStartUnixMicroseconds": "1700000000000000",
            "executablePath": str(self.home / "FortuneWheel/dist/FortuneWheel.app/Contents/MacOS/FortuneWheel"),
            "bootID": boot, "storePath": str(root), "storeDevice": str(root.stat().st_dev), "storeInode": str(root.stat().st_ino)}
        journal["claimRecoveries"] = [{"schemaVersion": 1, "recoveryID": "5E523F51-FB36-4E61-944A-47AED986829E",
            "claimID": claim["id"], "originalClaimSHA256": "a" * 64, "originSHA256": "b" * 64,
            "policySHA256": CLAIM_RECOVERY_POLICY_SHA256, "recordedAt": self.now.isoformat(),
            "formerWorker": {"basis": "pidAbsent", "observedBootID": boot}, "modelTurnsReserved": 0,
            "actionReservations": 0, "runtimeNeverEntered": True, "requestReplayed": False, "budgetsRefunded": False,
            "accepted": False, "hardContainment": False, "externalRollbackWitness": False}]
        projection["claimRecovery"] = {"schemaVersion": 1, "policySHA256": CLAIM_RECOVERY_POLICY_SHA256,
            "historicalUnknownClaims": 1, "effectiveUnresolvedClaims": 0, "verifiedNeverStartedClaims": 1,
            "accepted": False, "hardContainment": False, "externalRollbackWitness": False}
        self.write(root / "journal.json", journal)
        self.write(root / "WORKER_STATUS.json", projection)
        return root, beat, projection, journal

    def test_runtime_recovery_preserves_history_and_removes_only_effective_claim_blockers(self):
        root, _beat, _projection, _journal = self.claim_recovery_fixture()
        before = {path.name: path.read_bytes() for path in root.iterdir() if path.is_file()}
        with patch("subprocess.Popen", side_effect=AssertionError("No recovery execution")):
            result = self.status(self.process)
        recovery = result["worker"]["recovery"]
        self.assertEqual(recovery["unknown_claims"], 1)
        self.assertEqual(recovery["historical_unknown_claims"], 1)
        self.assertEqual(recovery["effective_unresolved_claims"], 0)
        self.assertEqual(recovery["verified_never_started_claims"], 1)
        self.assertEqual(recovery["evidence_state"], "runtime_reported")
        self.assertEqual(recovery["state"], "clear")
        for key in ("accepted", "hard_containment", "external_rollback_witness"):
            self.assertFalse(recovery[key])
        self.assertFalse(result["current_work"])
        self.assertFalse(any("unresolved claim" in blocker for blocker in result["blockers"]))
        source = next(row for row in result["sources"] if row["id"] == "worker-recovery")
        self.assertEqual(source["state"], "history_retained")
        self.assertIn("History and charges remain", source["detail"])
        self.assertEqual(before, {path.name: path.read_bytes() for path in root.iterdir() if path.is_file()})

    def test_malformed_recovery_projection_never_subtracts_historical_uncertainty(self):
        root, _beat, projection, _journal = self.claim_recovery_fixture()
        good = projection["claimRecovery"]
        changes = [{key: value} for key, value in (
            ("schemaVersion", True), ("policySHA256", "0" * 64), ("historicalUnknownClaims", 0),
            ("effectiveUnresolvedClaims", 1), ("verifiedNeverStartedClaims", True),
            ("accepted", 0), ("hardContainment", True), ("externalRollbackWitness", True), ("extra", 0))]
        bad = [None, {}, dict(good, **changes[0])] + [dict(good, **change) for change in changes[1:]]
        for value in bad:
            with self.subTest(value=value):
                self.write(root / "WORKER_STATUS.json", dict(projection, claimRecovery=value))
                recovery = self.status(self.process)["worker"]["recovery"]
                self.assertEqual(recovery, {"state": "review_required", "unknown_claims": 1})

    def test_missing_or_malformed_recovery_evidence_keeps_claim_blocked(self):
        root, _beat, _projection, journal = self.claim_recovery_fixture()
        callbacks = [lambda rows: rows.update(claimRecoveries=[]), lambda rows: rows.pop("claimRecoveries"),
            lambda rows: rows.update(claimRecoveries={}),
            lambda rows: rows["claimRecoveries"].append(rows["claimRecoveries"][0]),
            lambda rows: rows["claimRecoveries"][0].update(actionReservations=1),
            lambda rows: rows["claimRecoveries"][0].update(modelTurnsReserved=False),
            lambda rows: rows["claimRecoveries"][0].update(runtimeNeverEntered=False),
            lambda rows: rows["claimRecoveries"][0].update(requestReplayed=True),
            lambda rows: rows["claimRecoveries"][0].update(budgetsRefunded=True),
            lambda rows: rows["claimRecoveries"][0].update(originalClaimSHA256="invalid"),
            lambda rows: rows["claimRecoveries"][0].update(recordedAt=(self.now + timedelta(seconds=1)).isoformat()),
            lambda rows: rows["claimRecoveries"][0].update(claimID="B5744195-6212-460B-9149-47EA27DA7256"),
            lambda rows: rows["claims"][0].update(runtimeEnteredAt=self.now.isoformat()),
            lambda rows: rows["claims"][0].update(outcome="reconciled"),
            lambda rows: rows["claims"][0].pop("origin"),
            lambda rows: rows["claims"][0]["origin"].update(storeInode="1"),
            lambda rows: rows["claims"][0]["origin"].update(executablePath="/bad/\ud800"),
            lambda rows: rows["claimRecoveries"][0]["formerWorker"].update(basis="pidReused"),
            lambda rows: rows["claimRecoveries"][0]["formerWorker"].update(observedBootID="75D4C0AD-213E-4247-8C97-C7D7475E47CF")]
        for callback in callbacks:
            with self.subTest(callback=callback):
                current = json.loads(json.dumps(journal))
                callback(current)
                self.write(root / "journal.json", current)
                result = self.status(self.process)
                self.assertEqual(result["worker"]["recovery"], {"state": "review_required", "unknown_claims": 1})
                self.assertTrue(any("unresolved claim" in blocker for blocker in result["blockers"]))

    def test_stale_or_wrong_worker_cannot_claim_effective_recovery(self):
        root, beat, projection, _journal = self.claim_recovery_fixture()
        process = lambda pid: dict(self.process(pid), process_start_unix_microseconds="2")
        self.assertEqual(self.status(process)["worker"]["recovery"], {"state": "review_required", "unknown_claims": 1})
        beat = dict(beat, updated_at=(self.now - timedelta(seconds=21)).isoformat())
        self.write(root / "WORKER_HEARTBEAT.json", beat)
        self.write(root / "WORKER_STATUS.json", dict(projection, heartbeat=beat))
        self.assertEqual(self.status(self.process)["worker"]["recovery"], {"state": "review_required", "unknown_claims": 1})

    def test_partial_recovery_keeps_legacy_reconciled_claim_as_effective_blocker(self):
        root, _beat, projection, journal = self.claim_recovery_fixture()
        second_claim = dict(journal["claims"][0], id="BE5787AD-2337-4C99-B29F-F36C57857459",
                            requestID="A162C73E-851E-4763-8189-0DBECFAEA100", outcome="reconciled")
        second_claim.pop("origin")
        second_request = dict(journal["requests"][0], id=second_claim["requestID"], claimID=second_claim["id"])
        journal["claims"].append(second_claim)
        journal["requests"].append(second_request)
        projection["claimRecovery"].update(historicalUnknownClaims=2, effectiveUnresolvedClaims=1)
        self.write(root / "journal.json", journal)
        self.write(root / "WORKER_STATUS.json", projection)
        result = self.status(self.process)
        recovery = result["worker"]["recovery"]
        self.assertEqual(recovery["historical_unknown_claims"], 2)
        self.assertEqual(recovery["verified_never_started_claims"], 1)
        self.assertEqual(recovery["effective_unresolved_claims"], 1)
        self.assertEqual(recovery["state"], "review_required")
        self.assertTrue(any("1 unresolved claim" in row for row in result["blockers"]))

    def test_reported_prior_boot_and_pid_reuse_evidence_use_exact_identity_relationships(self):
        root, _beat, _projection, journal = self.claim_recovery_fixture()
        former = journal["claimRecoveries"][0]["formerWorker"]
        for changes in ({"basis": "pidReused", "observedProcessStartUnixMicroseconds": "1700000000000001"},
                        {"basis": "priorBootEnded", "observedBootID": "F152740C-33D3-4B9D-9046-568A1EADEB72"}):
            current = json.loads(json.dumps(journal))
            current["claimRecoveries"][0]["formerWorker"] = dict(former, **changes)
            self.write(root / "journal.json", current)
            self.assertEqual(self.status(self.process)["worker"]["recovery"]["effective_unresolved_claims"], 0)

    def test_legacy_note_reconciliation_stays_unresolved_and_action_blocks_survive_claim_recovery(self):
        self.worker("idle", active=True, outcome="reconciled")
        self.assertEqual(self.status(self.process)["worker"]["recovery"], {"state": "review_required", "unknown_claims": 1})
        root, _beat, projection, _journal = self.claim_recovery_fixture()
        projection["hostActions"] = self.action_summary(state="unknown", count=1)
        self.write(root / "WORKER_STATUS.json", projection)
        result = self.status(self.process)
        self.assertEqual(result["worker"]["recovery"]["effective_unresolved_claims"], 0)
        self.assertEqual(result["worker"]["recovery"]["state"], "review_required")
        self.assertTrue(any("unresolved host action" in blocker for blocker in result["blockers"]))

    def test_worker_journal_one_mib_bound_does_not_expand_other_source_limits(self):
        root, _beat, _projection, journal = self.worker()
        self.write(root / "journal.json", dict(journal, padding=" " * (MAX_FILE + 1)))
        self.assertIsNotNone(self.status(self.process)["worker"]["limits"])
        with (root / "journal.json").open("wb") as stream:
            stream.truncate(MAX_WORKER_JOURNAL + 1)
        self.assertIsNone(self.status(self.process)["worker"]["limits"])
        self.write(self.project / ".kist/plan.json", {"tasks": [], "padding": " " * (MAX_FILE + 1)})
        self.assertEqual(next(row for row in self.status()["sources"] if row["id"] == "kist-plan")["state"], "unavailable")

    def test_worker_malformed_duplicate_symlink_and_looser_limits_fail_closed(self):
        root, _beat, _projection, journal = self.worker()
        for changes in ({"claudeTurnsPerMission": 9}, {"claudeTurnsPerDay": 25}, {"missionSeconds": 1801},
                        {"paidAPIMicroUSDPerDay": 1}, {"paidAPIMicroUSDPerDay": False}):
            self.write(root / "journal.json", dict(journal, limits=dict(journal["limits"], **changes)))
            self.assertIsNone(self.status(self.process)["worker"]["limits"])
        (root / "journal.json").write_text('{"schemaVersion":1,"schemaVersion":1}')
        self.assertIsNone(self.status(self.process)["worker"]["limits"])
        self.write(root / "journal.json", journal)
        (root / "WORKER_HEARTBEAT.json").chmod(0o666)
        self.assertFalse(self.status(self.process)["worker"]["process_verified"])
        (root / "journal.json").unlink()
        target = self.write(self.root / "journal.json", journal)
        (root / "journal.json").symlink_to(target)
        self.assertIsNone(self.status(self.process)["worker"]["limits"])

    def test_operator_observations_default_has_no_terminal_enrollment(self):
        result = self.status()
        observation = result["operator_observations"]
        self.assertEqual(observation["schema_version"], 1)
        self.assertEqual(observation["project_root"], str(self.project))
        self.assertFalse(observation["sessions"])
        self.assertFalse(observation["executable"])

    def test_worker_heartbeat_heads_monitor_without_hiding_kist_runtime_source(self):
        self.worker()
        self.write(self.home / ".kist/runtime/heartbeat.json", {"at": (self.now - timedelta(minutes=2)).isoformat(),
                                                               "processId": 123, "state": "ok", "intervalSeconds": 300})
        result = self.status(self.process)
        self.assertTrue(result["heartbeat"]["detail"].startswith("Persistent worker checked in"))
        self.assertEqual(result["heartbeat"]["age_seconds"], 0)
        self.assertTrue(any(source["id"] == "kist-runtime" for source in result["sources"]))


if __name__ == "__main__":
    unittest.main()
