# LIST build status

LIST is one product. The native `List.app` remains the canonical macOS
experience shown in the approved design. Shared contracts and LIST Core run
behind it; the shared desktop client exists to bring the same LIST information
architecture to Windows and Linux, not to introduce another product.

## Platform boundary

- **macOS:** native `bar/List.app` is the shipped interface.
- **Windows and Linux:** shared LIST desktop consumes the same Core contracts.
- **LIST Core:** indexing, deterministic Days evidence, durable jobs,
  provenance, audit, exports, and Perslis communication.
- **Platform adapters:** file watching, window observation, screenshots,
  notifications, shortcuts, startup, and credentials.

The native Mac app continues to work when Core is unavailable. When Core is
healthy, the app may merge exact read-only receipts and filtered activity
events into its existing UI; Core must not replace native presentation,
thumbnails, journal prose, or Git-backed project-change facts.

## Implemented now

- Versioned event, evidence, claim, query-job, job-event, bridge-system,
  heartbeat, read-only receipt, authenticated bridge-evidence, search, preview,
  and Days contracts.
- Rust `list-core` with durable jobs, pause/resume/cancel, restart recovery,
  immutable evidence and claims, append-only audit history, and zero-write
  receipts.
- Deterministic day reconstruction that distinguishes engaged, focused,
  runtime, observed, session, and unknown time instead of inventing activity.
- Read-only catalog and activity-project retrieval with isolated source
  deadlines and partial-result behavior.
- Perslis estate import from the existing legacy registry without modifying it.
- Enforced system lifecycle: discovered, identified, awaiting authorization,
  authorized, read-only verified, available for extraction, and offline.
- Authenticated Perslis Bridge heartbeat and isolated-artifact ingestion with
  before/after hashing and signed read-only receipts.
- Analyst jobs that combine local modern evidence with authenticated legacy
  evidence while reporting verified read-only and isolated-copy counts
  separately.
- Native Mac LIST adapter for health and Days evidence; Core absence leaves the
  existing Python/native path intact.
- Shared Windows/Linux LIST client for Systems, Jobs, Evidence, Search, Files,
  previews, and contract-backed Days.
- Versioned macOS Core deployment with atomic activation, health check, and
  rollback, plus Linux systemd and Windows Service installers.

## Safety boundary

LIST Core v1 accepts Observe jobs only. Unknown operations are denied. A system
cannot become extractable until an external Perslis Bridge receipt proves:

- its before and after source-state identifiers match;
- the bridge write gate was active;
- unknown operations were denied; and
- credentials were read-only or the source was an isolated copy.

Registry discovery and system identity never grant source access.

For an explicitly authorized isolated-lab source, the bridge command is:

```bash
perslis-bridge ingest-isolated-artifact \
  --system-id system-perslis-win98 \
  --path /approved/read-only/capture.png \
  --title "KistMart inventory export proof" \
  --summary "Visible Windows 98 inventory record; isolated lab artifact."
```

The command fails closed unless the system is already authorized in LIST.

## Verification

Run locally:

```bash
cargo test --workspace
python3 -m unittest discover -s tests
cd apps/list-desktop && npm ci && npm run build
cd apps/list-store && npm ci && npm run build          # sandboxed Mac App Store build (docs/STORE_APP.md)
apps/list-store/scripts/verify-sandbox.sh              # proves the store build runs inside the App Sandbox
cd bar && ./build-filememory-bar.sh && codesign --verify --deep --strict List.app
```

Ship channels are documented in `docs/STORE_APP.md` (Mac App Store build),
`docs/RELEASE_MACOS_DMG.md` (notarized Desktop Agent DMG), and
`docs/PERSLIS_AI.md` (the Perslis-hosted AI lane the store build uses).

CI tests Core on macOS, Windows, and Linux. It builds the native Mac adapter on
macOS and the shared LIST desktop only on Windows and Linux. A build on one
operating system is not treated as proof that another platform is shipped.

## Still ahead

- Clean-machine Windows and Linux installer smoke tests.
- Production signing credentials and configured signed updater publication.
- Remote Perslis transport encryption and organization-scoped identity beyond
  the current authenticated local bridge.
- Managed policy administration, multi-user tenancy, and retention controls.
- Additional analyst calculations and legacy application extractors.
- Contract-backed Overview, Topics, People, Chat, and evidence inspector parity.
