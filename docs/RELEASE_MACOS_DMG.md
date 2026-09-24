# LIST Desktop Agent — macOS DMG release runbook

**Label — honest, per the global deliverable rules:**

- This document and `scripts/release-macos-dmg.sh` are the release **pipeline**
  (Developer ID signing with hardened runtime → DMG → notarization → stapling →
  receipt). The pipeline is exercised end-to-end locally with
  `--skip-notarize`; hermetic tests pin its preflight and contracts.
- A release built by it is **PILOT-READY only after a real notarization run
  returns `Accepted`** and the stapled DMG opens on a clean Mac. Until the
  owner stores the notarytool credentials and runs the pipeline without
  `--skip-notarize`, every artifact is `…-UNNOTARIZED.dmg` and **not
  releasable**.
- It is **not PRODUCTION-READY** for civilians yet: see "Known gaps" (CLT
  Python requirement, Ollama, Apple-silicon-only build, no update channel).

## What the pipeline produces

`dist/` (git-ignored) receives, per run:

| File | Meaning |
| --- | --- |
| `List-<version>.dmg` | Signed, notarized, stapled disk image: `List.app` + `Applications` symlink |
| `List-<version>.dmg.sha256` | `shasum -a 256` line; verify with `cd dist && shasum -c List-<version>.dmg.sha256` |
| `List-<version>.release.json` | Receipt (below) |
| `List-<version>.release.log` | Full log incl. `codesign -dv --entitlements -` and every signature dump |

With `--skip-notarize` the stem is `List-<version>-UNNOTARIZED` and the script
prints `NOT RELEASABLE`.

`<version>` is `CFBundleShortVersionString` in `bar/build-filememory-bar.sh`
(currently `0.6.1`). The Python brain reports its own `FILE_MEMORY_VERSION`
(`file_memory_config.py`, currently `0.6.0`); both are in the receipt and the
script warns when they differ. Align them before a public release.

## One-time owner setup

1. Developer ID Application certificate in the login keychain — present on the
   release Mac as `Developer ID Application: Roll SEO LLC (VN5845CUT7)`
   (`security find-identity -v -p codesigning`).
2. Notarization credentials (needs an app-specific password from
   appleid.apple.com for the Apple ID that owns team `VN5845CUT7`):

   ```bash
   xcrun notarytool store-credentials list-notary --apple-id <apple-id> --team-id VN5845CUT7 --password <app-specific-password>
   ```

   The profile name `list-notary` is the default (`LIST_NOTARY_PROFILE`
   overrides it). The pipeline refuses to start without it and prints this
   exact command.
3. Xcode (or the Command Line Tools) for `swiftc`, `notarytool`, `stapler`.
   `/usr/bin/python3` must answer (it is the brain's interpreter).

## Release command

```bash
scripts/release-macos-dmg.sh --dry-run        # preflight + plan, writes nothing
scripts/release-macos-dmg.sh --skip-notarize  # local signed DMG, NOT releasable
scripts/release-macos-dmg.sh                  # the real thing
```

`--help` lists every flag and environment variable. Knobs:

| Variable | Default | Purpose |
| --- | --- | --- |
| `LIST_SIGNING_IDENTITY` | the single Developer ID Application identity | certificate name or SHA-1; fails when none or several exist |
| `LIST_NOTARY_PROFILE` | `list-notary` | notarytool keychain profile |
| `LIST_MACOS_DEPLOYMENT_TARGET` | `13.0` | macOS the app is compiled for and advertises |
| `LIST_DIST_DIR` | `<repo>/dist` | output directory |
| `PERSLIS_*_BINARY` | `~/perslis-vanilla-wt/.build/release/…` | optional helper tools bundled when present |

Expect two Apple round-trips (app, then DMG), typically a few minutes each.

## What happens, in order

1. **Preflight** — required tools, signing identity, notary profile (unless
   `--skip-notarize`), version, `git describe --always --dirty`, entitlements
   plists lint. Any failure exits before anything is built.
2. **Build** — `LIST_BUNDLE_BRAIN=1 LIST_SKIP_ADHOC_SIGN=1
   LIST_MACOS_DEPLOYMENT_TARGET=13.0 bash bar/build-filememory-bar.sh`. The
   brain (`file_memory.py`, every `file_memory_*.py`, `list_kist_mcp.py`,
   `list_outreach_mcp.py`, plus `docs/PRIVACY.md` and the menu-bar icon the app
   opens through `Backend.projectDir`) lands in `Contents/Resources/brain/`.
   `Backend.swift` prefers that copy; the development checkout layout
   (`<repo>/bar/List.app`) still works when it is absent.
3. **Brain smoke** — `PYTHONDONTWRITEBYTECODE=1 /usr/bin/python3
   …/brain/file_memory.py --version` from the brain dir and from `/`; the run
   fails if a `__pycache__` appears anywhere in the bundle (bytecode written
   next to sealed resources would invalidate the signature; the app sets the
   same variable for the brain it launches).
4. **Stage + sign inside-out** — `ditto` into `dist/.staging-…/dmgroot/`,
   `xattr -cr`, then `codesign --force --options runtime --timestamp` on:
   every Mach-O under `Contents/MacOS` except the main executables (the
   optional Perslis helpers), then
   `Contents/Library/LoginItems/ListActivityCollector.app`
   (`ListActivityCollector.entitlements`), then `List.app`
   (`List.entitlements`).
5. **Verify** — `codesign --verify --deep --strict --verbose=2`; for every
   signed object the log shows Identifier / Authority / TeamIdentifier /
   Timestamp / CodeDirectory and the run fails unless the hardened-runtime
   flag, team `VN5845CUT7` and a secure timestamp are present;
   `codesign -dv --entitlements -` is printed and must contain the Apple Events
   entitlement.
6. **Notarize + staple the app** — `ditto -c -k --keepParent` zip →
   `xcrun notarytool submit --keychain-profile … --wait --output-format json`.
   Anything but `Accepted` fetches `notarytool log` into `dist/` and fails.
   Then `stapler staple` + `stapler validate` on the app and a re-verify.
7. **DMG** — `hdiutil create -volname LIST -srcfolder dmgroot -ov -fs HFS+
   -format UDZO`, `codesign --timestamp` on the DMG, `codesign --verify`,
   `hdiutil verify`.
8. **Notarize + staple the DMG** — same submit/log/fail rule, then
   `stapler staple` + `stapler validate`.
9. **Gatekeeper** — `spctl -a -t exec -vv List.app` must say
   `source=Notarized Developer ID`; `spctl -a -t open --context
   context:primary-signature -v` on the DMG must accept. With
   `--skip-notarize` both run informationally and are expected to be rejected.
10. **Receipt + checksum**, staging removed. On failure the staging dir is
    kept and its path printed.

Why the app is notarized before the DMG: stapling only a DMG leaves the app
the user drags out without its own ticket, so an offline first launch is
refused. Both objects get a ticket.

## The receipt (`List-<version>.release.json`)

`product`, `bundle_id`, `artifact`, `sha256`, `size_bytes`, `version`,
`brain_version`, `git_revision`, `signing_identity`, `team_id`,
`hardened_runtime`, `app_entitlements`, `deployment_target`,
`binary_min_macos` (read back from the Mach-O with `otool`), `architectures`
(`lipo -archs`), `notarized` / `stapled` / `releasable` (all `false` for an
UNNOTARIZED build), `notary_profile`, `app_submission_id`,
`dmg_submission_id`, `started_at` / `finished_at` (UTC), `built_on` (macOS and
Xcode versions). Keep the receipt next to the DMG you publish.

## Verifying a DMG by hand

```bash
cd dist
shasum -c List-<version>.dmg.sha256
codesign --verify --verbose=2 List-<version>.dmg
spctl -a -t open --context context:primary-signature -v List-<version>.dmg
hdiutil attach List-<version>.dmg
codesign --verify --deep --strict --verbose=2 /Volumes/LIST/List.app
spctl -a -t exec -vv /Volumes/LIST/List.app        # expect source=Notarized Developer ID
xcrun stapler validate /Volumes/LIST/List.app
hdiutil detach /Volumes/LIST
```

Clean-machine check before announcing: download the DMG in Safari on a Mac
that has never seen it (so it carries the quarantine flag), open, drag to
Applications, launch. Gatekeeper must show no "cannot be opened" dialog.

## Rollback

Releases are immutable artifacts, not a service. Keep every published DMG,
its `.sha256` and its receipt. To roll back, republish the previous DMG (its
notarization ticket stays valid) and tell users to reinstall it: quit List,
drag the old `List.app` over `/Applications/List.app`, relaunch. User data
lives in `~/.file_memory` and is untouched by reinstalling the app. There is
no auto-update channel yet, so a rollback reaches only users who reinstall.

## Entitlements and why

`packaging/macos/desktop-agent/` holds the plists the signer applies
(hardened runtime is on for every signed object; `codesign -dv` shows
`flags=…(runtime)`):

- `List.entitlements` — exactly one key,
  `com.apple.security.automation.apple-events`. The bundled brain
  (`file_memory_tracker.py`) and all four optional Perslis helper tools run
  `/usr/bin/osascript` against System Events to read the front window title.
  Those children are attributed to List.app as the TCC responsible process,
  so the permission belongs to the app. The build script now also sets
  `NSAppleEventsUsageDescription` so the consent prompt has a real sentence.
- `ListActivityCollector.entitlements` — empty on purpose. Accessibility,
  Screen Recording and idle-time detection are TCC permissions (prompted at
  runtime), not hardened-runtime entitlements.
- Perslis helpers — signed with hardened runtime and no entitlements. They
  spawn osascript as children (same attribution rule) and load no plug-ins.
- Deliberately absent everywhere: `disable-library-validation`,
  `allow-unsigned-executable-memory`, `allow-jit`,
  `allow-dyld-environment-variables`. Nothing in the Swift sources or the
  brain needs them (no dlopen of third-party code, no JIT, no JavaScriptCore).
  Adding one requires a stated reason in this file.

## Known gaps (block civilian / PRODUCTION-READY status)

1. **Python 3 from the Command Line Tools is required.** The brain runs on
   `/usr/bin/python3`; a fresh Mac without the CLT shows Apple's "install the
   command line developer tools" dialog on first use. Bundling a Python
   runtime (or porting the brain) is out of scope for this pipeline.
2. **Ollama** must be installed and serving for the local AI features; the
   app degrades to non-AI behaviour without it. Not bundled.
3. **Apple silicon only.** Bare `swiftc` builds the host architecture
   (`arm64`); Intel Macs cannot run the DMG. A universal build needs a second
   `-target x86_64-apple-macos…` pass plus `lipo`. The receipt records
   `architectures`.
4. **Minimum macOS is 13.0**, not the `12.0` the plist used to claim. Bare
   `swiftc` targets the host OS (the binaries carried `minos 26.0`), which
   would refuse to launch anywhere below macOS 26. The release build sets
   `LIST_MACOS_DEPLOYMENT_TARGET=13.0`, the lowest version the sources compile
   for (one SwiftUI `strikethrough` call blocks 12.0), and the plist follows.
   The development build is unchanged (host target, plist `12.0`).
5. **Owner-specific usage string.** `NSRemovableVolumesUsageDescription` in
   `bar/build-filememory-bar.sh` mentions the owner's PRO-G40 drive. Generalize
   it before a public release; it is user-visible in the permission prompt.
6. **Version drift** between the app (`0.6.1`) and the brain (`0.6.0`) — see
   above; align `FILE_MEMORY_VERSION` and the plist.
7. **perslis.com download page** is a separate site change (kist-site repo);
   this pipeline only produces the artifact and receipt.
8. **No update channel** (no Sparkle/appcast); users learn about new versions
   from the download page and reinstall by hand. Rollback therefore reaches
   only users who reinstall.
9. **CLI-side paths inside the bundled brain** — `file_memory_agent.py`
   (`agent install`) and `file_memory_activity.py` locate `bar/List.app` next
   to the brain and would not find it inside `Contents/Resources/brain`. The
   app never calls these; a user running the bundled CLI by hand does. Left
   as-is (brain files are out of this pipeline's scope).
10. **Notarization has not been run yet** — no credentials were stored on the
    build Mac at the time this pipeline was written. Everything after the
    `--skip-notarize` boundary (submit, log fetch, staple, Gatekeeper accept)
    is implemented against the documented tool contracts but unexercised
    until the owner's first real run. That run upgrades the label to
    PILOT-READY; it does not make the artifact PRODUCTION-READY.

## Development loop (unchanged)

`bash bar/build-filememory-bar.sh` still builds an ad-hoc-signed `bar/List.app`
that runs the brain from the checkout, targeting the host macOS with the
`12.0` plist value, exactly as before. Only the three opt-in variables change
anything.

## Tests

- `python3 -m unittest discover -s tests` — `tests/test_release_macos_dmg.py`
  pins `bash -n` and `shellcheck` on both scripts, `--help` completeness,
  `--dry-run` fail-fast paths behind PATH shims (missing identity, missing
  notary profile, happy plan, `--skip-notarize` naming), per-site source
  contracts (Backend extraction, bundle globs, entitlements, deletions only
  under `dist/`), and compiles + runs
  `bar/tests/BackendBrainPathTests.swift` when `swiftc` is present.
- `bar/tests/BackendBrainPathTests.swift` follows the existing manual
  convention (`docs/APPLICATIONS.md`): there is no Swift test runner script in
  this repo; compile the harness with `bar/Backend.swift` and
  `bar/BackendProcessOutput.swift` and run the executable.
