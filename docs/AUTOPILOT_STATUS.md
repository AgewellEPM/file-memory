# LIST, Kist, and Build Roulette

LIST's Autopilot control opens a live status panel. It shows the runtime heartbeat,
current observed work, next actions, recent activity, and the reasons automatic Kist
execution is unavailable. The panel refreshes every five seconds while open. Opening
it does not run a model, send a terminal command, change a task, or enable execution.

Worker status refreshes independently of the selected project's storage. A missing
or slow project cannot hide a fresh worker heartbeat or its recovery blockers.
An idle worker with unresolved outcomes shows **Idle — recovery review required**
and puts recovery review before saved next steps. Historical claims already proven
never started remain visible without being counted as effective blockers.

**Review evidence** expands the worker's observed receipt and permit metadata in
the same panel. It shows action and claim identifiers, the reported path when a
matching receipt supplies one, the retained record digest, limitations and review
steps. The latest 16 unresolved actions are shown with an explicit omitted count.
This is an inspection view: opening it does not resolve outcomes, clear blockers,
refund charges or replay work. A consumed permit alone cannot prove the outcome.

Review metadata requires the same fresh, verified worker as its action summary.
Older workers without the optional review, stale snapshots, mismatched counts or
unsupported action policies show the review as unavailable; existing blockers
remain. A currently dispatched action does not by itself indicate interrupted
work. Earlier unknown actions and omitted history remain visible as needing review.

The separate Pause/Resume suggestions control affects the existing Claude Stop hook.
It logs suggestions when an enrolled Claude session stops; it does not watch every
terminal or type replies. Open Build Roulette launches the existing FortuneWheel app,
where the operator can inspect its mission and use its existing controls. The installed
login worker owns started missions; closing the monitor or quitting the GUI leaves
the bounded worker run active. The user must remain logged in and the Mac awake.

## Read-only status command

Read the global worker without inspecting a project or the LIST catalog:

```sh
/usr/bin/python3 ~/file_memory/file_memory.py autopilot worker-status --json
```

The JSON includes advisory `recovery_review` metadata. LIST MCP's existing `status`
tool carries the same data under `worker_observation.recovery_review`; no new tool
or private receipt/journal endpoint is exposed. Reading a review never opens a
reported action path or executes its review steps.

Read the selected project's saved plan and observations separately:

```sh
python3 file_memory.py autopilot status \
  --project /Volumes/PRO-G40/kist-loops --json
```

This command does not initialize or migrate the LIST database. It reads bounded
status files, exact-project plans and LIST learning shelves. Source dates stay source
dates: a fresh snapshot cannot make an old heartbeat, observation, or task fresh.
Saved `inProgress` flags do not establish that a process is currently working.

Build Roulette missions retain their own identities and workspaces. Their reports
are advisory and do not become Kist acceptance receipts. Where shown alongside Kist,
they are explicitly identified as Build Roulette work.

## Suggestion inbox

LIST shows pending Kist suggestions from Build Roulette's persisted suggestion
inbox. The source status reports pending, reviewed and dismissed counts for the
selected project. Use **Open Build Roulette** to review its inbox. Reviewing or
dismissing a suggestion does not start a mission or authorize its proposed work.
Changed source revisions return to pending and are labeled as changed.

When Build Roulette reports a prepared investigation draft, LIST labels the exact
suggestion revision **Draft prepared — open Build Roulette**. Drafts awaiting
verification are labeled **Draft needs review**. These are preparation observations;
they do not mean the mission is queued, running, accepted, or allowed to start.
Existing worker blockers remain separate and unchanged.

Draft references must match the enrolled project, proposal and source-record
digest. LIST checks their bounded metadata and expected mission location without
opening packet files. Missing optional metadata on an older producer means no draft
information is available. Invalid or mismatched draft metadata becomes unavailable
while valid inbox decisions remain visible; an older draft cannot silently attach
to a changed suggestion. LIST never prepares a draft during a status refresh.

**Prepared investigation plan** expands the same inbox observation in Autopilot.
It shows the fixed three-stage sequence: Planner inspects the source and writes
`PLAN.md`; Architect assesses the evidence and writes `REVIEW.md`; Planner proposes
the next action in `ACTION_PLAN.md`. Each stage also publishes `HANDOFF.md`.
Reviewed draft references remain visible; dismissed suggestions are excluded.
The panel displays at most six references and reports how many were omitted.

The observed waiting reason and saved stage are separate from the independent
worker heartbeat. Saved completed stages are reported progress, not independent
completion evidence. An unknown state does not become stage one, and a prepared
packet does not mean Start is allowed. Execution preflight is explicitly unchecked;
**Open Build Roulette** provides the existing review and explicit Start route.
Missing, stale or malformed optional observations leave the prepared reference
available while its progress and Start status are unknown. This adds no command,
packet read, automatic launch or inbox mutation to LIST status polling.

Only explicitly enrolled projects appear. If the inbox or selected project is
unavailable, LIST shows that uncertainty and does not revive raw proposal rows as
new suggestions. Counts cover currently readable proposals; unavailable projects
may still contain suggestions and retain their review decisions.

Project status makes one bounded read through the installed app's metadata CLI.
LIST checks its version marker and executable digest while holding the shared
deployment lock. Older or changing installations return unavailable without
launching an unsupported command. The existing LIST MCP `status` tool includes
the same advisory `suggestion_inbox` snapshot; `recent_observations` does not launch
this reader. Worker heartbeat status stays independent of inbox availability.

## Wheelspin integration

The existing app is `~/FortuneWheel/dist/FortuneWheel.app`, branded Build Roulette.
Its Ollama director guides Claude Code through the ordered stages in a mission
blueprint. Mission state is stored under
`~/Library/Application Support/BuildRoulette/Missions/<ID>/`.

The director now publishes `DIRECTOR_HEARTBEAT.json` during its actual owned run.
The record binds the run and mission, current stage, status, process identity and
original heartbeat time. Paused/stopped/completed runs publish inactive state; the
panel checks freshness and process identity before describing work as active.
This is operational status, not a signed result or hard containment guarantee.

The director checks Stop and Pause again after awaited work and before starting a
new Claude process. This closes the race where a stop during Ollama inference could
still be followed by a new worker launch. It does not turn the existing process
runner into verified containment.

The host worker reserves each typed Kist action before execution. Its default limits
are 64 actions per mission, 256 per UTC day, eight Claude turns per mission, 24 per
day and 30 minutes per mission. New paid API allowance is zero. The supported actions
are scoped reads, listings, conditional file replacements, directory creation and
fixed Git/Swift checks; the model has no direct shell, file-edit or MCP tools.
LIST reports these action limits only when the live worker's matching process
identity and fresh action summary validate. Interrupted or unknown effects block
further dispatch. The internal recovery certificate API does not clear those blocks.

The worker can separately clear future admission for a claim proven never to have
entered its runtime, with no model or action reservations and its original worker
verified gone. It retains the unknown history and charges, and requires a new
explicit request. LIST distinguishes historical unknown claims from the worker's
reported effective blockers. Post-start, legacy or ambiguous claims and unknown
actions still require recovery; a note does not clear them.

## Explicit terminal metadata enrollment

Terminal producers can opt in to bounded metadata observation. Registration starts
pending; a separate heartbeat from the same actual producer establishes liveness.
LIST checks the process owner, PID, kernel birth, executable identity, host boot,
project identity and expiry. It does not read terminal contents. Provider, session
and project labels remain caller declarations, not proof of task ownership.

The CLI enrolls its verified direct parent, so run registration and heartbeat from
the same terminal producer. Supply an explicit session label and metadata privacy:

```sh
/usr/bin/python3 file_memory.py terminal-observation register \
  --project /path/to/project --provider shell --session-id my-session \
  --privacy metadata --ttl-seconds 900 --json
/usr/bin/python3 file_memory.py terminal-observation heartbeat \
  --enrollment-id <returned-enrollment-id> --json
/usr/bin/python3 file_memory.py terminal-observation status \
  --project /path/to/project --json
/usr/bin/python3 file_memory.py terminal-observation revoke \
  --enrollment-id <returned-enrollment-id> --json
```

Heartbeats become stale after 30 seconds; metadata enrollment lasts at most one hour.
Status reads never refresh either time. Revocation does not stop the terminal.
The bounded registry lives under `~/.list/autopilot/terminal-observations-v1`.
No producer is enrolled automatically, and saved sessions remain historical.
Autopilot displays producer metadata separately from confirmed current work.

## Observe an interactive terminal session

Start the session through LIST to forward its redacted output into Autopilot and
the existing `recent_observations` MCP tool:

```sh
/usr/bin/python3 ~/file_memory/file_memory.py terminal-observation run \
  --project /path/to/project --provider kist --session-id kist-main \
  --privacy redacted-output --ttl-seconds 3600 -- ~/bin/kist
```

To observe that exact terminal session until it exits, opt in explicitly:

```sh
/usr/bin/python3 ~/file_memory/file_memory.py terminal-observation run \
  --project /path/to/project --provider kist --session-id kist-main \
  --privacy redacted-output --until-exit -- ~/bin/kist
```

`--until-exit` and `--ttl-seconds` are mutually exclusive. Without either flag,
capture still uses the fixed 900-second lifetime; explicit fixed lifetimes remain
limited to 3,600 seconds. Session lifetime is available only for a new explicit
`redacted-output` enrollment. It binds the original producer's PID, birth, boot,
executable and project identity. It does not extend a metadata grant, renew a timed
grant, enroll another process or follow a terminal after that producer exits.

The command runs in an interactive PTY with its original argument boundaries and
the chosen project as its working directory. The wrapper publishes complete,
bounded output messages and heartbeats from its own verified process. It never
reads other terminals or the input stream for publication. Applications can echo
input in their output. Known credentials and private-key material are redacted
before storage; arbitrary application output is still untrusted context.

Each enrollment retains at most 16 events in an 8 KiB ring, with at most 512 UTF-8
bytes of text per event. Incomplete or oversized lines and queue overflow produce
observation gaps. Original output still reaches the terminal. Timed capture ends
at its original expiry. Session capture has no fabricated expiry time; status
reports `lifetime_mode: "until_exit"` and `expires_at: null`. Both modes retain
revocation and identity/publication checks, and the manually operated terminal may
continue after observation stops. The wrapper does not renew or re-enroll itself.
Session output stops supplying new prompt context when its heartbeat is stale
(after 30 seconds), its original producer exits, or its identity becomes invalid.

At exit the wrapper restores terminal settings, requests revocation, and checks
cleanup of its direct child and original process group. Publisher shutdown and
confirmed enrollment revocation are separate facts: a failed storage or revoke
operation must remain unconfirmed, with stale-heartbeat/process-death checks
limiting subsequent context. It does not claim immediate revocation from merely
stopping publication, or containment of descendants that create a different session.

Custom producers can instead register with `--privacy redacted-output` and either
`--until-exit` or a fixed `--ttl-seconds`, then use
`terminal-observation publish --enrollment-id ID --json`. Publication accepts one
JSON object through stdin, at most 32 KiB, with a five-second read deadline:

```json
{"schema_version":1,"stream_id":"UUID returned by registration","sequence":1,"observed_at":"2026-09-09T12:00:00Z","kind":"output","text":"Complete producer message"}
```

Use the returned stream ID and next sequence, and the actual source timestamp.
The publishing CLI must have the same enrolled direct parent. A publication also
updates its heartbeat. Metadata-only grants cannot publish output. LIST preserves
source times and marks all events as producer-reported advisory activity, with
unknown actor attribution and no accepted task result. Revoked or expired streams
stop supplying new MCP context. A custom session-lifetime producer must continue
its own heartbeat; neither status reads nor publication errors renew or replace
the original enrollment. The session option is unavailable on heartbeat, publish,
status and revoke commands, so those operations cannot upgrade an existing grant.

After upgrading, restart older LIST MCP reader processes before the first
`--until-exit` enrollment. Older readers with exact-key validation deliberately
reject the new lifetime record instead of treating it as a timed grant. There is
no automatic migration or re-enrollment.

## What remains for unattended computer operation

The existing pieces do not yet form a qualified 24-hour computer driver:

- Build Roulette has durable task intake, one persistent worker owner, bounded
  execution and cancellation. Whole-mission acceptance and verified recovery from
  unknown effects still need evidence; interrupted work is not automatically replayed.
- Broader execution needs application-specific authority and verified descendant
  cleanup. Current action limits do not establish hard process containment.
- Automatic proposals need admission before execution. Observed terminal text and
  stored memories cannot grant permissions, answer approval prompts, or create goals
  with authority by themselves.
- Desktop operations need verified actions through the configured Tinky,
  IsolatedTester, and Perslis/GhostBridge boundaries, with observable results and a
  reliable stop control. Hook logs do not provide complete terminal coverage.
- Video understanding, project observations, and personal preferences need distinct
  provenance. This panel does not start capture or turn a file event into a preference.
- Self-modification additionally remains behind Kist's six production evolution
  gates. The status panel does not change those gates or the runtime autonomy flags.

The current attachment continuously gathers bounded project observations and makes
the available execution state visible. It does not claim that the computer is being
driven when only the observer or suggestion hook is running.
