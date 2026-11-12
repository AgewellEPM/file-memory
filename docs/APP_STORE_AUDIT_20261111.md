# LIST Mac App Store readiness audit

Reviewed November 11, 2026, against source `0cd5dcbc091113decc714c66761151301a8269ae`
on `swift/monolith-split`, the running native application, Luke's supplied
screenshot, public service responses, and Apple's current developer guidance.

**Assessment: not ready for App Store submission.** The native application
shown in the screenshot and the existing store client offer substantially
different products. Working local tests do not resolve the release blockers.
This was an analysis task; application behavior was not changed.

## Product and submission blockers

1. **The screenshot is not the store product.** The running process is
   `bar/List.app/Contents/MacOS/List`, bundle `com.list.memory`, version `0.6.1`.
   It has a Developer ID signature and no App Sandbox entitlement. The separate
   `apps/list-store` product is `com.list.memory.store`, version `0.1.0`, with
   Library, Ask, LIST Desktop, and Settings. It has no Days/journal interface.
   Its restricted entitlements, scoped bookmarks, and Keychain implementation
   are useful foundations. The store listing and screenshots must represent
   the store binary. `docs/STORE_APP.md` documents the existing two-build plan.
   Its blanket statement that background services are forbidden is too broad;
   specific sandbox, packaging, lifecycle, and consent constraints govern the
   actual design. Reusing sandbox-compatible native UI remains possible.

2. **Every checked public route returned HTTP 404.** GET
   `https://perslis.com/api/list/v1/google/start`, POST `{}` to
   `/api/list/v1/session`, POST `{}` to `/api/list/v1/ask`, and GET
   `/list/desktop` all returned Vercel `NOT_FOUND` responses. These probes
   supplied no credentials, questions, or file metadata. Sign-in/AI cannot
   currently complete against the client's production endpoint, and the
   advertised desktop link is broken. This is route-availability evidence,
   not a real-provider AI or Google authentication test.

3. **Signing prerequisites are missing on this Mac.** The read-only release
   checker was repeated outside the execution sandbox to ensure Keychain
   visibility. It found no matching App Store application signing identity,
   installer signing identity, or valid matching provisioning profile for
   team `VN5845CUT7` / `com.list.memory.store`. A Developer ID signature on
   the native app does not supply those store credentials. App Store Connect
   record existence and portal configuration were not inspected.

4. **Listing links are unfinished.** The pre-existing untracked
   `packaging/macos/store/submission.json` has empty `supportURL` and
   `privacyPolicyURL`. Store Settings shows explanatory paragraphs but no
   privacy-policy link. Complete the public policy, contact/support path,
   accurate feature description, screenshots, age rating, and review access.

5. **Google is the only public sign-in option in the client.** The other
   visible mechanism is an issued beta access code. Treat guideline 4.8
   compliance as unresolved; add an equivalent privacy-preserving login such
   as Sign in with Apple, or establish an applicable exception. Reframe the
   beta-code experience before a public release. There is no account-deletion
   action among the frontend or registered client commands. If this flow
   creates an app account, it needs an account-deletion entry point; local
   Sign out only erases local tokens.

6. **Privacy declarations require a completed review.** Ask discloses the
   question, conversation, and up to 400 catalog items sent to Perslis and
   its AI provider. Check the explicit permission flow, actual provider and
   retention settings, authentication identifiers, and privacy labels together.
   The old runbook's suggested "Data not collected" answer is not established
   by this audit; Apple's definition depends on retention by the developer
   and partners, not merely whether file contents are uploaded. No
   `PrivacyInfo.xcprivacy` appears in the store source or its packaging.
   Audit required-reason APIs and SDKs, including file timestamp access in
   `catalog.rs`, then inspect the final bundle and Apple's validation result.

## Functional and presentation findings

- **Journal load failure appears as an empty day.** The screenshot shows
  six sidebar items, zero captured items, and "Journal loaded with limited
  metadata." In `bar/MainViewController+Calendar.swift:45`, a failed decode
  becomes a nil digest. With no saved fallback, the view is rebuilt with it.
  `MainViewController+DayContent.swift:438` then uses empty entries and zero
  metrics. It should display unavailable/error state, preserve available
  evidence, and expose a retry. Sidebar counts also include broader evidence
  than captured entries (`file_memory_cli_activity.py:121`); six sidebar
  items do not by themselves prove six missing captures. The precise backend
  failure or decode error in the supplied screenshot remains undiagnosed.

- **LIVE does not represent collection health.**
  `MainViewController+DayContent.swift:492` chooses LIVE solely when the date
  equals `loadedToday`, independently of digest success or collector health.
  The screenshot simultaneously labels Fetch Journal "Manual only". Use
  actual collection state and last successful refresh time.

- **Store search replaces its own focused input.** At
  `apps/list-store/src/main.ts:235`, every input event calls `run()`, which
  immediately calls `render()` at line 114. `render()` replaces the entire
  root at line 513, including the focused search input. Continuous typing
  therefore loses the input node. Preserve the control/focus while updating
  results. This is a source-derived defect; no fresh GUI run was performed.

- **The desktop screenshot needs a clearer public experience.** Move Reset
  IsolatedTester and RAM controls to developer/support settings. Reduce
  competing toolbar actions, give the journal one clear refresh action, and
  consolidate empty sections into a useful empty/error state. Review small
  muted text and spacing in both appearances. These are design judgments
  from the supplied screenshot, not measured accessibility results.

- **The installed native binary's deployment claim is wrong.** Its plist
  advertises macOS 12.0, while its Mach-O signature metadata reports a minimum
  of macOS 26.0 (`VersionMin=1703936`); it is arm64 only. This finding applies
  to the inspected native development app, not a finished store package.
  `docs/RELEASE_MACOS_DMG.md` already describes the release-target correction.

## Verification and limits

- `cargo test --locked --offline -p list-contracts -p list-store`: 46 passed,
  zero failed, one Keychain test ignored. Five initial failures were caused
  by the execution sandbox blocking local HTTP listeners; the authorized
  rerun outside that sandbox passed.
- `npm run build` in `apps/list-store`: TypeScript and Vite build passed.
- The native LIST application was already running and was left open.
  No VM, isolated session, browser runtime, or app relaunch was used.
- No store release bundle or `dist-mas` package was present at the checked
  paths. Real Apple upload validation, sandboxed relaunch/rescan, physical
  clean-Mac installation, Google/provider integration, and current store
  client visual acceptance remain unverified.
- Do not run `apps/list-store/scripts/verify-sandbox.sh` casually: its normal
  launch path removes the existing store container. It was inspected, not run.
- Existing untracked release files were preserved. The audit does not
  establish that those files are complete or backed up.

## Recommended next work

First settle the consumer product against the existing two-build plan: the
current store client is a file catalog, while the distinctive desktop value
is work memory and the journal. Preserve that distinction in claims and
decide whether a sandbox-compatible journal belongs in the store edition.
Then repair the hosted routes and journal/error/search behavior, finish
authentication/privacy, obtain signing credentials, and validate the exact
signed store artifact from folder selection through relaunch and asking.
Use the resulting store interface for listing screenshots and review access.

## Apple references

- [App Review Guidelines](https://developer.apple.com/app-store/review/guidelines/):
  2.1, 2.3, 2.4.5, 4.8, 5.1.1, and 5.1.2.
- [App privacy details](https://developer.apple.com/app-store/app-privacy-details/).
- [Offering account deletion](https://developer.apple.com/support/offering-account-deletion-in-your-app/).
- [Adding a privacy manifest](https://developer.apple.com/documentation/bundleresources/adding-a-privacy-manifest-to-your-app-or-third-party-sdk).
