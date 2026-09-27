# Peel journal bridge

**Label: PILOT-READY.** Pushes what LIST saw you do into the journal of your
perslis.com/peel account, so the account page shows your desktop work next to
your floor work, day by day. Server side: kist-site `api/_lib/accounts/devices.py`
+ `observations.py` (`/api/me?op=devices|observations`). LIST side: this repo's
`file_memory_peel.py`, tests in `tests/test_peel.py`.

## Connect (once)

1. perslis.com/peel/account → **Connected devices → Connect LIST Desktop**. The page
   shows a `peel_dt_…` token exactly once, inside the command to paste.
2. In Terminal on the Mac that runs LIST:

       /usr/bin/python3 "/Applications/List.app/Contents/Resources/brain/file_memory.py" peel connect peel_dt_…
       # or from a checkout:  file_memory.py peel connect peel_dt_…

   The token is verified against `/api/me?op=health`, then stored at
   `~/Library/Application Support/LIST/Secrets/peel-device-token` (0600, next to
   LIST's other secret). A device token can only **push observations**; it can read
   nothing from the account, and the account page can revoke it any time.
3. `file_memory.py peel agent install` arms a launchd agent (`com.list.peel-sync`)
   that runs `peel sync` every 15 minutes (`--interval`, min 300 s). `peel agent status`
   / `uninstall`; `peel status`; `peel disconnect` forgets the token locally.

## What leaves the Mac

Compact, derived rows — never the raw 5-second stream, never window titles:

| kind | one row per | text |
|---|---|---|
| `files` | closed 15-min bucket × project (git root, else the folder under `~`) | `Edited 4 files in kist-site` (+ up to 5 relative paths as refs); > 200 distinct files → `… (bulk, likely automated)` |
| `app` | bucket × front app with ≥ 60 s of samples (max 4 per bucket) | `Xcode · 12 min` |
| `shell` | bucket × working directory (`list-shell` command_start rows) | `6 commands in kist-site (git, npm)` |
| `terminal` | Claude Code session (`list-terminal` row) quiet for ≥ 30 min | `Claude Code in kist-site (main): <summary>` |
| `commit` | `list-reconstruction` git marker | `Committed to repo: <subject>` |
| `capture` | `entries` row | `Captured plan.md: <summary>` |

Noise is dropped before counting: `~/Library`, `/private`, `/tmp`, hidden dirs,
`node_modules`, build output; temp names (`.tmp`, `.swp`, `~`) are counted but never
listed. Only buckets that have **closed** (end ≤ now − 2 min) are sent, so the
server's dedupe (`source|at|kind|text|project`) makes every re-run a no-op; the
cursor in `~/.file_memory/peel/state.json` makes each run read only what is new
(first run: last 24 h; never more than 7 days back).

## Read-only on LIST's stores

`peel sync` opens `catalog.sqlite` with `mode=ro` + `PRAGMA query_only` and reads
the spool (`activity/activity-events.jsonl`) from the loader's byte offset
(`activity_ingest_state`) — the events the catalog has not loaded yet — bounded
to 128 MB (32 MB tail when no offset is known). It never runs `day-summary`,
never inserts, never prunes. Catalog times are host-local-naive and converted
through the host zone; spool times are UTC.

Known gap: `list-terminal` session rows only exist when LIST's own journal
(`day-summary`) has run for that day, so Claude Code session summaries appear
in the Peel journal only on machines where that runs (the scribe agent is
dead on the author's machine — see `docs/…`); files/apps/shell/commits do not
depend on it.

## Verify

    file_memory.py peel sync --dry-run | head        # JSON of what WOULD be pushed, no token needed
    file_memory.py peel sync --verbose               # pushes; prints server-side rejections
    python3 -m unittest discover -s tests -p test_peel.py

Measured on the author's machine: ~185k raw events/day → 246 observations, 7 s.
