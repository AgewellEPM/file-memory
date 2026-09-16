"""Pure projection fixtures: no processes, journals, receipts or model calls."""
import copy
from datetime import datetime, timedelta, timezone
import json
import unittest
import uuid
from unittest.mock import patch

from file_memory_autopilot import ACTION_POLICY_SHA256
from file_memory_worker_observation import _presentation
from file_memory_worker_recovery_review import worker_recovery_review


class WorkerRecoveryReviewTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 9, 10, 4, tzinfo=timezone.utc)
        self.claim_id = str(uuid.UUID(int=1))
        self.action_id = str(uuid.UUID(int=2))
        self.row = {"actionID": self.action_id.upper(), "claimID": self.claim_id.upper(), "missionID": "Fixture",
                    "scope": "packet", "operation": "replace_file", "state": "unknown",
                    "originalRecordSHA256": "a" * 64, "actionPolicySHA256": ACTION_POLICY_SHA256,
                    "receiptVerified": True, "receiptCode": "effect_unconfirmed", "path": "HANDOFF.md",
                    "expectedSHA256": "missing", "markerState": "consumed",
                    "explanation": "Consumption does not establish the operation's outcome."}
        self.review = {"schemaVersion": 1, "displayOnly": True, "unresolvedActions": 1, "omittedActions": 0,
                       "actions": [self.row], "limitations": ["No replay or recovery authority."],
                       "nextSteps": ["Inspect independently verified outcome and cleanup evidence."]}
        self.worker = {"process_verified": True, "state": "idle", "updated_at": self.now.isoformat(),
                       "host_actions": {"unresolved_actions": 1, "current_action": {
                           "id": self.action_id, "scope": "packet", "operation": "replace_file", "state": "unknown"}},
                       "recovery": {"state": "review_required", "unknown_claims": 1}}
        self.journal = {"claims": {self.claim_id: {"missionID": "Fixture", "outcome": "unknown"}}}

    def read(self, value=None, *, missing=False):
        return worker_recovery_review(None if missing else value or self.review,
            worker=self.worker, journal=self.journal, now=self.now)

    def refused(self, value):
        result = self.read(value)
        self.assertEqual(result["state"], "unavailable", value)
        self.assertEqual(result["actions"], [])
        self.assertIsNone(result["unresolved_actions"])
        self.assertFalse(result["accepted"])
        self.assertFalse(result["executable"])

    def test_actual_current_shape_is_display_only_and_inputs_and_storage_untouched(self):
        before = copy.deepcopy((self.review, self.worker, self.journal))
        with patch("builtins.open", side_effect=AssertionError("review cannot open private files")), \
                patch("subprocess.Popen", side_effect=AssertionError("review cannot execute")):
            result = self.read()
        self.assertEqual(result["state"], "runtime_reported")
        self.assertEqual(result["observed_at"], self.now.isoformat())
        self.assertEqual(result["actions"][0]["path"], "HANDOFF.md")
        self.assertEqual(result["actions"][0]["original_record_sha256"], "a" * 64)
        self.assertFalse(result["accepted"])
        self.assertEqual(before, (self.review, self.worker, self.journal))

    def test_absent_older_producer_has_no_inferred_zero_or_clearance(self):
        result = self.read(missing=True)
        self.assertIsNone(result["unresolved_actions"])
        self.assertEqual(result["actions"], [])
        self.assertEqual(self.worker["recovery"]["unknown_claims"], 1)

    def test_schema_integer_boolean_and_count_bounds_are_exact(self):
        for key, values in {
            "schemaVersion": [True, 1.0, "1", 2], "displayOnly": [1, False, "true"],
            "unresolvedActions": [True, 1.0, -1, 4097, 0, 2],
            "omittedActions": [False, 0.0, -1, 1], "actions": [None, [], [self.row, self.row]],
            "limitations": [[], "text", ["x" * 513], ["x"] * 9], "nextSteps": [None, [False]],
        }.items():
            for value in values:
                with self.subTest(key=key, value=value):
                    self.refused(dict(self.review, **{key: value}))
        self.refused(dict(self.review, accepted=True))
        for key in self.review:
            changed = dict(self.review)
            del changed[key]
            self.refused(changed)

    def test_unsupported_policy_scope_state_and_unbound_identity_fail_whole_review(self):
        for key, values in {
            "actionID": ["wrong", self.action_id.replace("-", ""), None],
            "claimID": [str(uuid.UUID(int=99)), None], "missionID": ["Other", "../Fixture"],
            "originalRecordSHA256": ["A" * 64, "a" * 63, True],
            "actionPolicySHA256": ["b" * 64, None], "scope": ["outreach", [], "source"],
            "operation": ["send_email", [], "read_file"], "state": ["observed", "denied", [], "dispatched"],
            "markerState": ["not_applicable", "completed", []], "explanation": ["x" * 513, None],
        }.items():
            for value in values:
                with self.subTest(key=key, value=value):
                    self.refused(dict(self.review, actions=[dict(self.row, **{key: value})]))
        self.refused(dict(self.review, actions=[dict(self.row, extra="private content")]))

    def test_receipt_fields_and_conditional_hash_never_detach_from_receipt(self):
        for change in ({"receiptVerified": False}, {"receiptVerified": 1}, {"receiptCode": None},
                       {"expectedSHA256": "wrong"}, {"path": "/tmp/file"}, {"path": "../secret"},
                       {"path": "x/../secret"}, {"path": "x\nsecret"}, {"path": "x" * 2049}):
            self.refused(dict(self.review, actions=[dict(self.row, **change)]))
        no_receipt = {key: value for key, value in self.row.items()
                      if key not in {"path", "expectedSHA256", "receiptCode"}}
        no_receipt["receiptVerified"] = False
        self.assertEqual(self.read(dict(self.review, actions=[no_receipt]))["state"], "runtime_reported")

    def test_all_human_readable_fields_are_redacted_and_control_sequences_removed(self):
        row = dict(self.row, explanation="password: secret-explanation", receiptCode="token: secret-code",
                   path="password: secret-path")
        result = self.read(dict(self.review, actions=[row], limitations=["password: secret-limit"],
                                nextSteps=["\x1b[31mpassword: secret-next"]))
        self.assertEqual(result["state"], "runtime_reported")
        serialized = json.dumps(result)
        for secret in ("secret-explanation", "secret-code", "secret-path", "secret-limit", "secret-next", "\\u001b"):
            self.assertNotIn(secret, serialized)

    def test_stale_future_wrong_process_and_unknown_worker_never_expose_review(self):
        for key, value in (("process_verified", False), ("process_verified", 1), ("state", "unknown"),
                           ("updated_at", (self.now - timedelta(seconds=21)).isoformat()),
                           ("updated_at", (self.now + timedelta(seconds=1)).isoformat()),
                           ("updated_at", None), ("host_actions", None)):
            previous = self.worker[key]
            self.worker[key] = value
            self.refused(self.review)
            self.worker[key] = previous

    def test_marker_observations_never_clear_claims_or_unknowns(self):
        for marker in ("consumed", "revoked", "absent", "unverified"):
            self.assertEqual(self.read(dict(self.review, actions=[dict(self.row, markerState=marker)]))["state"],
                             "runtime_reported")
            self.assertEqual(self.worker["recovery"], {"state": "review_required", "unknown_claims": 1})

    def presentation(self, review):
        result = {"worker": self.worker, "recovery_review": review, "next_actions": [], "current_work": []}
        _presentation(result)
        return result

    def test_active_dispatched_is_not_marked_interrupted_but_older_unknown_is_visible(self):
        self.worker.update(state="working", recovery={"state": "clear", "unknown_claims": 0})
        self.worker["host_actions"]["current_action"]["state"] = "dispatched"
        active = {key: value for key, value in self.row.items() if key not in {"path", "receiptCode", "expectedSHA256"}}
        active.update(state="dispatched", receiptVerified=False)
        review = self.read(dict(self.review, actions=[active]))
        self.assertEqual(review["state"], "runtime_reported")
        self.assertFalse(self.presentation(review)["attention_required"])
        older = dict(self.row, actionID=str(uuid.UUID(int=3)))
        self.worker["host_actions"]["unresolved_actions"] = 2
        review = self.read(dict(self.review, unresolvedActions=2, actions=[older, active]))
        self.assertEqual(review["state"], "runtime_reported")
        self.assertTrue(self.presentation(review)["attention_required"])
        self.assertEqual(self.worker["recovery"]["state"], "clear")

    def test_bounded_suffix_counts_and_unique_ids_preserve_omitted_uncertainty(self):
        rows = [dict(self.row, actionID=str(uuid.UUID(int=n + 10))) for n in range(16)]
        self.worker["host_actions"]["unresolved_actions"] = 17
        self.worker["host_actions"]["current_action"]["id"] = rows[-1]["actionID"]
        value = dict(self.review, unresolvedActions=17, omittedActions=1, actions=rows)
        result = self.read(value)
        self.assertEqual(result["omitted_actions"], 1)
        self.assertEqual(len(result["actions"]), 16)
        self.assertTrue(self.presentation(result)["attention_required"])
        self.refused(dict(value, omittedActions=0))
        self.refused(dict(value, actions=[rows[-1]] + rows[1:]))
        self.refused(dict(value, actions=list(reversed(rows))))

    def test_zero_actions_is_a_valid_empty_action_review_not_claim_recovery(self):
        self.worker["host_actions"] = {"unresolved_actions": 0}
        result = self.read(dict(self.review, actions=[], unresolvedActions=0))
        self.assertEqual(result["state"], "runtime_reported")
        self.assertEqual(result["actions"], [])
        self.assertTrue(self.presentation(result)["attention_required"])


if __name__ == "__main__":
    unittest.main()
