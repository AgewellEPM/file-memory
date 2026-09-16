"""Format saved application records as Markdown without consulting external state."""


def _quoted(value, fallback="Not recorded"):
    text = fallback if value is None or value == "" else str(value)
    return "\n".join("> " + line for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"))


def _field(lines, label, value):
    lines.extend(["**" + label + "**", "", _quoted(value), ""])


def _records(value, label):
    if value is None:
        return []
    if not isinstance(value, list) or any(not isinstance(item, dict) for item in value):
        raise ValueError(label + " must contain saved record objects")
    return value


def render_release_brief(app: dict) -> str:
    """Return the complete saved checklist and evidence metadata; perform no I/O."""
    if not isinstance(app, dict):
        raise ValueError("Application must be a saved record object")
    steps = _records(app.get("steps"), "Release steps")
    completed = sum(step.get("done") is True for step in steps)
    total = len(steps)
    percent = completed * 100 // total if total else 0
    lines = [
        "# Release brief", "",
        "This brief describes saved application records and user-reported checklist completion.", "",
        "Attachment references and import hashes are stored metadata. Attachment content, results, "
        "and release readiness are not verified by this export.", "",
        "## Application", "",
    ]
    for label, key in (
        ("Product name", "name"), ("Application ID", "id"), ("Source path", "project_path"),
        ("Platform", "platform"), ("Product brief", "brief"), ("Current focus", "focus"),
    ):
        _field(lines, label, app.get(key))

    lines.extend([
        "## Release checklist", "",
        f"**Recorded progress:** {completed}/{total} steps · {completed * 100}/{total * 100} XP · {percent}%", "",
    ])
    if not steps:
        lines.extend(["No release steps are recorded. An empty checklist does not establish release readiness.", ""])
    for number, step in enumerate(steps, 1):
        lines.extend([f"### Step {number}", ""])
        _field(lines, "Title", step.get("title"))
        _field(lines, "Step ID", step.get("id"))
        lines.extend(["**User-reported complete:** " + ("Yes" if step.get("done") is True else "No"), ""])
        for label, key in (("Reviewed at", "reviewed_at"), ("Notes", "notes"), ("Blocker", "blocker")):
            _field(lines, label, step.get(key))
        evidence = _records(step.get("evidence"), "Step evidence")
        if not evidence:
            lines.extend(["No evidence references are recorded for this step.", ""])
        for evidence_number, item in enumerate(evidence, 1):
            lines.extend([f"#### Evidence {evidence_number}", ""])
            for label, key in (
                ("Evidence ID", "id"), ("Kind", "kind"), ("Target", "target"),
                ("Label", "label"), ("SHA-256", "sha256"), ("Added at", "added_at"),
            ):
                _field(lines, label, item.get(key))

    lines.extend(["## Mission references", "", "These are saved references; no mission packets were read for this export.", ""])
    missions = []
    if app.get("mission") is not None:
        if not isinstance(app["mission"], dict):
            raise ValueError("Current mission must be a saved record object")
        missions.append((app["mission"], True))
    missions.extend((item, False) for item in _records(app.get("mission_history"), "Mission history"))
    seen = set()
    for mission, current in missions:
        packet = mission.get("packet")
        if not isinstance(packet, str) or not packet or packet in seen:
            continue
        seen.add(packet)
        lines.extend(["### " + ("Current mission" if current else "Historical mission"), ""])
        for label, key in (
            ("Mission ID", "mission_id"), ("Packet", "packet"), ("Mode", "mode"), ("Saved at", "saved_at"),
        ):
            _field(lines, label, mission.get(key))
    if not seen:
        lines.extend(["No current or historical mission references are recorded.", ""])
    if app.get("analysis_packet"):
        _field(lines, "Analysis packet", app["analysis_packet"])
    return "\n".join(lines)
