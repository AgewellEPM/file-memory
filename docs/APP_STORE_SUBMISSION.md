# Mac App Store submission

List now has a separate Mac App Store build. It is self-contained, uses App
Sandbox, asks the user to choose indexing folders, keeps activity collection
off until explicit consent, and exposes only local Ollama AI. The checkout
build remains available for development and enterprise use.

The codebase is technically buildable and bundle-valid. Uploading still needs
an Apple Developer team, distribution certificate, provisioning profiles, and
an App Store Connect record; those are account-bound and are not present on
this Mac.

## Store product shape

- Main app ID: `com.agewellepm.list`
- Activity helper ID: `com.agewellepm.list.activitycollector`
- Inherited backend ID: `com.agewellepm.list.backend`
- App Group: `group.com.agewellepm.list`
- Category: Productivity
- Minimum macOS: 13.0
- Current version/build: 0.6.0 (1)
- Architecture: native architecture of the build Mac. Release from Apple
  Silicon to publish the current arm64 edition.
- Data location: `Library/Application Support/List` in the App Group container
- Networking: localhost Ollama only; cloud providers and command-line provider
  discovery are disabled in the Store backend

The Store app embeds a standalone Python runtime at
`Contents/Helpers/ListBackend.app`, so it has no Command Line Tools, Homebrew, or
checkout-path dependency. Its optional activity collector is an embedded,
sandboxed login item managed with `SMAppService`.

## Reproduce the unsigned release build

Prerequisites are Xcode, XcodeGen 2.44.1 or newer, and Python 3.13:

```bash
/opt/homebrew/bin/python3.13 -m venv .build-tools/app-store
.build-tools/app-store/bin/python -m pip install -r requirements-app-store-build.txt
./scripts/generate-app-store-project.sh
xcodebuild \
  -project List.xcodeproj \
  -scheme List-AppStore \
  -configuration Release \
  -derivedDataPath bar/build/DerivedData \
  CODE_SIGNING_ALLOWED=NO \
  build
./scripts/validate-app-store-bundle.sh
```

The generated `List.xcodeproj` is committed so the project opens directly in
Xcode. Regenerate it after changing `project-app-store.yml`.

## One-time Apple account setup

1. Join or renew the Apple Developer Program for the publishing organization.
2. In Certificates, Identifiers & Profiles, register the three bundle IDs
   above. The inherited backend has no standalone capabilities or profile.
3. Register the App Group and enable it on the main and activity-helper IDs.
4. Create a **Mac App Distribution** certificate and Mac App Store
   provisioning profiles for both targets, or let Xcode manage them.
5. Open `List.xcodeproj`, select the organization Team under Signing &
   Capabilities for both `List` and `ListActivityCollector`, and confirm that
   each target resolves its App Sandbox and App Group capabilities.
6. Create the macOS app in App Store Connect with bundle ID
   `com.agewellepm.list`. Use a stable SKU such as `LIST-MAC-001`.

Do not substitute a Developer ID certificate: Developer ID is for direct
distribution, while the Mac App Store archive requires Mac App Distribution.

## Archive and validate the signed product

In Xcode, select **Any Mac (Apple Silicon)** and run **Product → Archive**.
From Organizer, run **Validate App** before **Distribute App → App Store
Connect**. Before upload, also validate the signed archive locally:

```bash
LIST_REQUIRE_STORE_SIGNING=1 \
  ./scripts/validate-app-store-bundle.sh \
  /path/to/List.xcarchive/Products/Applications/List.app
```

The signed validator checks the sandbox and inheritance entitlements, nested
code signatures, hardened runtime, architectures, privacy manifest, version,
embedded backend policy, helper placement, and absolute dynamic-library paths.
Increment `CURRENT_PROJECT_VERSION` for every new upload.

## App Store Connect answers

Use these as the submission baseline and re-check them whenever behavior
changes:

- App Privacy: **Data Not Collected**. List stores user-selected file metadata
  and optional activity evidence locally and does not transmit it off device.
- Tracking: **No**.
- Accounts/sign-in: none.
- Encryption/export compliance: only exempt/platform-standard behavior;
  `ITSAppUsesNonExemptEncryption` is `false`.
- Advertising identifier: none.
- Third-party analytics/crash SDKs: none.
- Content rights: the app indexes content the user owns or explicitly selects;
  it does not bundle third-party media.

App Privacy uses Apple's definition of collection (transmission off device),
not merely local storage. If a future build adds cloud AI, telemetry, crash
reporting, or sync, update both the privacy manifest and App Store Connect
before uploading.

## Metadata still requiring public assets

Complete these before submission:

- [ ] Publish `docs/app-store-privacy.html` at a public privacy-policy URL. A
  private repository link is not sufficient; the page is ready for GitHub
  Pages once public hosting is enabled.
- [ ] Publish a public support URL with a working contact path.
- [ ] Capture current macOS screenshots showing onboarding/folder consent,
  search, a file detail, and the Days view. Upload the sizes App Store Connect
  currently requests.
- [ ] Write the final subtitle, description, keywords, promotional text, and
  release notes.
- [ ] Complete age rating, pricing/availability, content rights, and the
  encryption questionnaire in App Store Connect.
- [ ] Test the signed archive from a fresh macOS user account with no developer
  tools, no prior permissions, and no existing List data.

Suggested subtitle: `Your private memory for files`

Suggested review notes:

> List is a menu bar file-memory app. On first launch it requires the reviewer
> to choose at least one folder through NSOpenPanel; it indexes only that
> folder. Activity Journal is optional and off by default. If enabled, macOS
> may request Accessibility and Input Monitoring so the embedded helper can
> record app/window context and interaction types locally; typed characters
> and pointer coordinates are never recorded. Screen capture remains off by
> default. No login is required. AI features are optional and connect only to
> a local Ollama instance; all core indexing and search work without Ollama.

Apple references: [App Review Guidelines](https://developer.apple.com/app-store/review/guidelines/),
[App Sandbox](https://developer.apple.com/documentation/security/app-sandbox),
[file access in the sandbox](https://developer.apple.com/documentation/security/accessing-files-from-the-macos-app-sandbox),
[privacy manifests](https://developer.apple.com/documentation/bundleresources/adding-a-privacy-manifest-to-your-app-or-third-party-sdk),
and [preparing an app for distribution](https://developer.apple.com/documentation/xcode/preparing-your-app-for-distribution).
