# Distribution roadmap — prototype → every Mac user

Honest staging. Each stage names its audience, its blockers, and who owns
them. (Research basis: Homebrew tap/cask policy incl. the 5.0 un-notarized
cask purge, Gatekeeper behavior on Sequoia+, and r/macapps / Show HN launch
post-mortems, 2025–2026.)

## Stage 0 — now (private repo)

State: PILOT-READY CLI + watcher, PROTOTYPE menu bar app. 63 tests.
Repo: https://github.com/AgewellEPM/file-memory (private).

## Stage 1 — dev audience: public repo + Homebrew tap  ← NEXT

Audience: r/macapps + HN dev crowd (Homebrew users, CLT installed).

Mechanics (owner: me, on go-signal):
- [ ] Flip repo public (Luke's click), tag `v0.5.0`, GitHub Release.
- [ ] Create `AgewellEPM/homebrew-filememory` tap; move
      `packaging/homebrew/file-memory.rb` into `Formula/`, fill sha256.
- [ ] Why this shape: **build-from-source formula = never quarantined =
      no Gatekeeper wall, no notarization, ad-hoc swiftc signature is
      fine** (SketchyBar precedent). Casks without notarization are dying
      in Homebrew 5.0 — do not ship a cask before Stage 2.

Launch checklist (research-backed table stakes):
- [ ] **GIF demo in README** — the single highest-leverage asset
      ("loved the screenshot section… followed by zero screenshots" is a
      real HN quote). Show: file lands → agent captures → ask "what did I
      do today" → menu bar → Reveal in Finder. (Luke records; tool-assisted
      capture possible.)
- [ ] Privacy statement front and center — done (docs/PRIVACY.md), link it
      in README top section and in any launch post.
- [ ] Lead the post with the differentiators that resonate: **100% local
      AI (Ollama vision) by default, zero telemetry (verify with Little
      Snitch), native Swift menu bar (no Electron), free, MIT, no upsell
      coming.**
- [ ] Never offer curl|bash as the primary install; brew + git clone only.
- [ ] Answer the "why not Spotlight?" comment before it's asked: Spotlight
      finds files; this remembers *why* they mattered and *what you were
      doing* — and feeds Spotlight tags rather than competing with it.

## Stage 2 — civilians: notarized .app (needs Luke's Apple Developer ID)

Audience: "every Mac user" — no Homebrew, no CLT.

Blockers, in dependency order:
- [ ] **Standalone app**: FileMemoryBar currently resolves the python brain
      relative to its own bundle (works from checkout/libexec only; breaks
      silently if moved to /Applications). Bundle the brain inside the .app
      (Resources) or embed a runtime.
- [ ] **Runtime**: /usr/bin/python3 pops the CLT install dialog on a fresh
      Mac. Options: bundle python, or port the brain to Swift (bigger, but
      kills the dependency and the TCC-identity awkwardness in one move).
- [ ] **Signing + notarization** (Apple Developer Program, $99/yr — Luke):
      Developer ID cert → hardened runtime → `notarytool` → staple.
      Sequoia+ has no control-click bypass; unsigned prebuilt apps are
      dead on arrival, both technically and reputationally.
- [ ] DMG on GitHub Releases + Sparkle auto-update + (optionally) a
      notarized cask — the current gold-standard trio.
- [ ] First-run onboarding: guided TCC grant flow, agent opt-in.

## Stage 3 — durability

- [ ] FSEvents watcher (current polling re-walks watched trees each
      interval — fine for Desktop/Downloads, wrong for --all).
- [ ] Split file_memory_storage.py (RED zone, ~1.4k lines).
- [ ] Non-ASCII tokenization (search quality for non-English content).
- [ ] CI (GitHub Actions: unittest matrix on macOS runners) before
      accepting outside contributions.

## Positioning line (for the post title)

"Your Mac remembers every file — what it is, why you saved it — locally.
Ask in plain English. Native menu bar. Zero cloud by default."
