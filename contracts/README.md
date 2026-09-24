# LIST contracts

These schemas are the stable boundary between LIST Desktop, `list-core`, and
Perslis Bridge. They use JSON Schema draft 2020-12 and are versioned by folder.

`search/v1/search-response.schema.json` is the direct retrieval boundary used
by Files and Search. It returns the same evidence objects used by durable jobs,
always includes a zero-write receipt, and never creates an analysis job by
itself.

`file-preview/v1/file-preview.schema.json` is the on-demand preview boundary.
It reads only an already indexed absolute location in an isolated helper,
returns at most 6,500 text characters, and always reports zero source writes.

`days/v1/day-index.schema.json` lists dates using captured-item and immutable
collector-event counts. `days/v1/day-summary.schema.json` returns the
deterministic journal, captured items, activity timeline, and the exact
observed/engaged/session/unknown-time evidence receipt without turning gaps
into idle time.

`perslis-ai/v1/*.schema.json` is the boundary between the sandboxed Mac App
Store build of LIST (`apps/list-store`) and the AI lane hosted on perslis.com.
The store client ships zero local models. `session-request` → `session` opens
a bearer session for one installation with exactly one credential — a beta
access code, the short-lived grant the perslis.com Google sign-in hands back
through the app's URL scheme, or a refresh token from an earlier sign-in — and
returns the exact bounds, the answering model, the account the session belongs
to, and a data policy that must state `storedByPerslis: false` and
`usedForTraining: false`. Sign-in sessions also carry a refresh token. `ask-request` carries
one question (≤2,000 characters), at most 12 prior turns, and a bounded
catalog projection (≤400 items, relative paths only, never file contents);
`answer` returns the text, provider token usage, and only references whose
path appears verbatim in the answer. `error` fixes retryability by code so a
client can never be talked into retrying a refusal. One serialized ask
request is capped at 1 MiB on both sides (`PERSLIS_AI_MAX_REQUEST_BYTES`),
above the sum of every per-field bound. Endpoints:
`POST /api/list/v1/session` and `POST /api/list/v1/ask`.

Rules:

- Existing versions are immutable after release.
- Additive compatible fields must remain optional.
- Breaking changes create a new version folder.
- Every payload carries its exact `schemaVersion`.
- Unknown operations and unknown write state fail closed.
- A newer desktop must negotiate the bridge/core contract before sending work.

The Rust mirror is in `crates/list-contracts`. Fixtures in `fixtures/` are
deserialized by the Rust test suite so schema examples and runtime types cannot
silently drift apart.
