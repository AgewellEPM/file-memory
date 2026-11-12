"""Global worker observation, independent of project storage availability.

Uses the same bounded identity/journal joins as Autopilot. It does not inspect
project directories, grant execution authority, or return worker transcript prose.
"""
from datetime import datetime, timezone
from pathlib import Path

from file_memory_autopilot import _date, _directory, _iso, _process, _worker, _item


def _presentation(result):
    """Display measured service/recovery state without changing admission or history."""
    worker = result.get("worker") or {}
    recovery = worker.get("recovery") or {}
    evidence = result.get("recovery_review") or {}
    # A displayed suffix cannot clear omitted history or hide an older unknown.
    evidence_attention = (evidence.get("state") == "runtime_reported" and
        (evidence.get("omitted_actions", 0) > 0 or
         any(row["state"] == "unknown" for row in evidence.get("actions", []))))
    review = recovery.get("state") == "review_required" or evidence_attention
    result["attention_required"] = review
    state = worker.get("state", "unknown")
    if review:
        result["summary"] = ("Idle — recovery review required." if state == "idle" else
                             "Worker recovery review required; unresolved outcomes remain.")
        result["next_actions"].append(_item("worker:recovery-review", "Review unresolved outcomes",
            "Review the worker's unresolved claims and actions before starting another mission. "
            "Unknown work must not be replayed; retained history and charges remain.",
            "Build Roulette worker", "review_required"))
    elif state == "idle" and worker.get("process_verified"):
        result["summary"] = "Worker is idle. No active mission is reported."
    elif state in {"working", "stopping"} and worker.get("explicit_mission_execution"):
        result["summary"] = "Worker is {} on an explicitly queued mission.".format(state)
    else:
        result["summary"] = "Worker status is unverified. Current work is unknown."
    mission = worker.get("mission")
    if (worker.get("process_verified") and worker.get("explicit_mission_execution")
            and state in {"working", "stopping"} and isinstance(mission, dict)):
        result["current_work"].append(_item(
            "wheelspin:" + mission["mission_id"] + ":" + mission["run_id"], mission["stage_title"],
            "Explicitly queued Build Roulette mission, stage {}. Global worker observation; "
            "no selected-project ownership or completion is inferred.".format(mission["stage_id"]),
            "Build Roulette worker", "stopping" if state == "stopping" else "running",
            _date(worker.get("updated_at"))))


def worker_observation_status(*, home=None, now=None, pid_probe=None):
    from file_memory_worker_recovery_review import unavailable_review
    instant = now or datetime.now(timezone.utc)
    if instant.tzinfo is None:
        instant = instant.replace(tzinfo=timezone.utc)
    result = {"schema_version": 1, "kind": "list-worker-observation", "generated_at": _iso(instant),
              "authority": "advisory", "executable": False, "accepted": False,
              "project_scope": None, "state": "unavailable", "worker": None,
              "heartbeat": {"state": "unknown"}, "sources": [], "blockers": [],
              "attention_required": False, "summary": "Worker status is unavailable. Current work is unknown.",
              "current_work": [], "next_actions": [], "recent_activity": [],
              "recovery_review": unavailable_review()}
    try:
        base = Path(home).expanduser() if home is not None else Path.home()
        if base == Path("/") or not _directory(base):
            raise ValueError("An owned account directory is required")
        # No selected project means no project directory validation or work claim.
        observed = {"sources": [], "blockers": [], "current_work": [],
                    "next_actions": [], "recent_activity": []}
        _worker(base, None, instant, pid_probe or _process, observed)
        result.update(state=observed["worker"]["state"], worker=observed["worker"],
                      heartbeat=observed.get("heartbeat", {"state": "unknown"}),
                      sources=observed["sources"], blockers=observed["blockers"],
                      recovery_review=observed["recovery_review"])
        _presentation(result)
    except (OSError, ValueError, TypeError, KeyError, OverflowError, RecursionError):
        result["blockers"] = ["Worker observation is unavailable; no execution or recovery is inferred."]
    return result
