"""Validate a bounded worker-published review without opening journals or receipts.

This is a display projection of current observations, never recovery authority.
The caller supplies the already identity-joined worker and normalized claim journal.
"""
import re
import unicodedata

from file_memory_autopilot import ACTION_POLICY_SHA256, DIRECTOR_FRESH_SECONDS, _date, _iso, _text

_UUID = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\Z")
_SHA = re.compile(r"[0-9a-f]{64}\Z")
_MISSION = re.compile(r"[A-Za-z0-9_-]{1,100}\Z")
_CREDENTIAL_ASSIGNMENT = re.compile(r"(?i)\b(token|credential)(\s*[:=]\s*)([^\s,;]+)")
_OPERATIONS = {"read_file", "list_directory", "replace_file", "make_directory", "check"}
_SCOPES = {"workspace", "source", "packet"}
_REQUIRED = {"actionID", "claimID", "missionID", "scope", "operation", "state",
             "originalRecordSHA256", "actionPolicySHA256", "receiptVerified", "markerState", "explanation"}
_OPTIONAL = {"receiptCode", "path", "expectedSHA256"}


def unavailable_review(detail="No fresh worker-published action review is available. Existing blockers remain."):
    return {"schema_version": 1, "kind": "list-worker-recovery-review", "state": "unavailable",
            "authority": "advisory", "executable": False, "accepted": False,
            "summary": detail, "unresolved_actions": None, "omitted_actions": None,
            "actions": [], "limitations": [], "next_steps": []}


def _bounded(value, maximum, *, empty=False):
    if not isinstance(value, str) or not empty and not value:
        return False
    try:
        return len(value.encode("utf-8")) <= maximum
    except UnicodeError:
        return False


def _uuid(value):
    return value.lower() if isinstance(value, str) and _UUID.fullmatch(value) else None


def _sha(value):
    return isinstance(value, str) and _SHA.fullmatch(value) is not None


def _guidance(value):
    return (isinstance(value, list) and 1 <= len(value) <= 8
            and all(_bounded(row, 512) for row in value))


def _relative_path(value):
    # Validate text only. A review never resolves or reads its reported paths.
    return (_bounded(value, 2048) and value == unicodedata.normalize("NFC", value)
            and not value.startswith(("/", "~")) and "\\" not in value
            and not any(ord(c) < 32 or ord(c) == 127 for c in value)
            and (value == "." or all(part not in {"", ".", ".."} for part in value.split("/"))))


def _display(value, maximum):
    value = _CREDENTIAL_ASSIGNMENT.sub(r"\1\2[REDACTED SECRET]", value)
    return _text(value, maximum)


def worker_recovery_review(value, *, worker, journal, now):
    """Return a sanitized, all-or-unavailable review; never modify supplied state."""
    failure = unavailable_review("Worker action review is unavailable or inconsistent. Existing blockers remain.")
    if value is None:
        return unavailable_review()
    at = _date(worker.get("updated_at")) if isinstance(worker, dict) else None
    if (not isinstance(worker, dict) or worker.get("process_verified") is not True
            or worker.get("state") not in {"idle", "working", "stopping"}
            or at is None or not 0 <= (now - at).total_seconds() <= DIRECTOR_FRESH_SECONDS
            or not isinstance(journal, dict) or not isinstance(journal.get("claims"), dict)):
        return failure
    summary = worker.get("host_actions")
    if not isinstance(summary, dict):
        return failure
    if (not isinstance(value, dict) or set(value) != {"schemaVersion", "displayOnly", "unresolvedActions",
            "omittedActions", "actions", "limitations", "nextSteps"}
            or type(value["schemaVersion"]) is not int or value["schemaVersion"] != 1
            or value["displayOnly"] is not True
            or type(value["unresolvedActions"]) is not int or not 0 <= value["unresolvedActions"] <= 4096
            or type(value["omittedActions"]) is not int
            or not isinstance(value["actions"], list)
            or not _guidance(value["limitations"]) or not _guidance(value["nextSteps"])):
        return failure
    count = value["unresolvedActions"]
    if (type(summary.get("unresolved_actions")) is not int or count != summary["unresolved_actions"]
            or value["omittedActions"] != max(0, count - 16) or len(value["actions"]) != min(count, 16)):
        return failure
    rows, seen = [], set()
    for row in value["actions"]:
        if not isinstance(row, dict) or not _REQUIRED <= set(row) or set(row) - (_REQUIRED | _OPTIONAL):
            return failure
        action_id, claim_id = _uuid(row["actionID"]), _uuid(row["claimID"])
        claim = journal["claims"].get(claim_id)
        if (not action_id or action_id in seen or not claim_id or not isinstance(claim, dict)
                or not isinstance(row["missionID"], str) or not _MISSION.fullmatch(row["missionID"])
                or claim.get("missionID") != row["missionID"]
                or not _sha(row["originalRecordSHA256"]) or row["actionPolicySHA256"] != ACTION_POLICY_SHA256
                or not isinstance(row["scope"], str) or row["scope"] not in _SCOPES
                or not isinstance(row["operation"], str) or row["operation"] not in _OPERATIONS
                or row["scope"] == "packet" and row["operation"] == "check"
                or not isinstance(row["state"], str) or row["state"] not in {"reserved", "dispatched", "unknown"}
                or type(row["receiptVerified"]) is not bool
                or not isinstance(row["markerState"], str)
                or row["markerState"] not in {"consumed", "revoked", "absent", "unverified"}
                or not _bounded(row["explanation"], 512)):
            return failure
        optional = set(row) & _OPTIONAL
        if (not row["receiptVerified"] and optional
                or row["receiptVerified"] and row["state"] != "unknown"
                or "receiptCode" in row and not _bounded(row["receiptCode"], 2048)
                or "path" in row and (row["operation"] == "check" or not _relative_path(row["path"]))
                or "expectedSHA256" in row and (row["operation"] != "replace_file"
                    or row["expectedSHA256"] != "missing" and not _sha(row["expectedSHA256"]))):
            return failure
        seen.add(action_id)
        normalized = {"action_id": action_id, "claim_id": claim_id, "mission_id": row["missionID"],
                      "scope": row["scope"], "operation": row["operation"], "state": row["state"],
                      "original_record_sha256": row["originalRecordSHA256"],
                      "action_policy_sha256": row["actionPolicySHA256"],
                      "receipt_verified": row["receiptVerified"], "marker_state": row["markerState"],
                      "explanation": _display(row["explanation"], 512)}
        for incoming, outgoing in (("receiptCode", "receipt_code"), ("path", "path"),
                                   ("expectedSHA256", "expected_sha256")):
            if incoming in row:
                normalized[outgoing] = _display(row[incoming], 2048)
        rows.append(normalized)
    current = summary.get("current_action")
    if rows:
        final = rows[-1]
        if (not isinstance(current, dict) or _uuid(current.get("id")) != final["action_id"]
                or any(current.get(key) != final[key] for key in ("scope", "operation", "state"))
                or current.get("policy_sha256", ACTION_POLICY_SHA256) != ACTION_POLICY_SHA256):
            return failure
    elif current is not None:
        return failure
    return {"schema_version": 1, "kind": "list-worker-recovery-review", "state": "runtime_reported",
            "authority": "advisory", "executable": False, "accepted": False, "observed_at": _iso(at),
            "summary": "Worker reports {} unresolved action(s); {} shown. These observations do not resolve outcomes.".format(count, len(rows)),
            "unresolved_actions": count, "omitted_actions": value["omittedActions"], "actions": rows,
            "limitations": [_display(row, 512) for row in value["limitations"]],
            "next_steps": [_display(row, 512) for row in value["nextSteps"]]}
