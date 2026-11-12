# LIST connection to Kist

LIST's existing collector keeps recording its authorized activity while it is
running. Kist can read those saved observations through a narrow local MCP
server, with no new screen capture or model calls:

```sh
/usr/bin/python3 scripts/connect-kist-mcp.py --install --project-root /path/to/project
```

The installer proves `initialize`, `tools/list`, `status`, and
`recent_observations` over stdio before adding the `list` entry to `~/.mcp.json`.
It preserves other entries and makes an owner-only backup. Omit `--install` for
a read-only protocol probe that reports counts and source times without private
observation text. Start a new Kist session to load the connection.

`list__recent_observations` accepts an absolute `project_root`, optional ISO
`since`, and `limit` (1–64). It opens the existing LIST catalog in SQLite read-only
mode and merges the latest bounded tail of its native collector spool, returning
at most 64 observations. This keeps new activity available even when the native
app's Fetch Journal action has not ingested it yet. It never creates or migrates a catalog,
starts a collector, analyzes video, calls a model, changes source files, or
enables Kist autonomy. Each query has a three-second SQLite work deadline and a
512-row scan ceiling per source. The spool read is capped at 1 MiB and 512 rows;
partial final lines and omitted intervals are reported, never presented as full
coverage. `status` separately reports the live collector heartbeat's age.

Observations carry stable LIST IDs (event UUIDs survive spool-to-catalog ingestion), original event times, source paths and
locators, and SHA-256 digests of bounded, redacted summaries. They are unsigned
advisory data with unknown actor attribution. Repeated reads do not refresh their
evidence time. `.kist` learning files, credential locations, and paths outside the
exact project are excluded. LIST's video associations currently name projects
without physical-root identity, so global video captions and inferred workflow
claims are not automatically attached to an exact Kist project.

Kist's session integration refreshes this context before turns and keeps a
bounded advisory backlog. Its deterministic `--list-learning-sync` command also
supports a periodic observation service while no terminal session is open; that
service reads LIST and updates advisory memory without model calls. Its
`--list-learning-status` command reports the local backlog, and `--no-memory`
disables consumption for that Kist invocation. The observer does not build code
in the background. Workflow proposals remain suggestions
until a separate governed action accepts and verifies them. Capture gaps and
stale collector heartbeats are absence of evidence, not user inactivity.

To disconnect future Kist sessions, remove only `mcpServers.list` from
`~/.mcp.json`. Removing this connection does not stop LIST's independent collector
or alter existing LIST records.
