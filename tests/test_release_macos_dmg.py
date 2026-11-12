#!/usr/bin/env python3
"""scripts/release-macos-dmg.sh and the brain-bundling build path: hermetic pins.

Nothing here signs, notarizes, builds a DMG, or needs a network. The release
script runs only with --dry-run behind PATH shims (fake security / xcrun /
codesign / hdiutil), which pins the fail-fast messages the runbook promises.
Source contracts are asserted per site — one assertion per file that carries
the contract — so a missed sibling names itself instead of hiding.
"""

from __future__ import annotations

import os
import plistlib
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_DIR))

RELEASE_SCRIPT = PROJECT_DIR / "scripts" / "release-macos-dmg.sh"
BUILD_SCRIPT = PROJECT_DIR / "bar" / "build-filememory-bar.sh"
BACKEND_SWIFT = PROJECT_DIR / "bar" / "Backend.swift"
MONOLITH_SWIFT = PROJECT_DIR / "bar" / "FileMemoryBar.swift"
PROCESS_OUTPUT_SWIFT = PROJECT_DIR / "bar" / "BackendProcessOutput.swift"
BRAIN_PATH_HARNESS = PROJECT_DIR / "bar" / "tests" / "BackendBrainPathTests.swift"
ENTITLEMENTS_DIR = PROJECT_DIR / "packaging" / "macos" / "desktop-agent"
APP_ENTITLEMENTS = ENTITLEMENTS_DIR / "List.entitlements"
COLLECTOR_ENTITLEMENTS = ENTITLEMENTS_DIR / "ListActivityCollector.entitlements"
RUNBOOK = PROJECT_DIR / "docs" / "RELEASE_MACOS_DMG.md"
GITIGNORE = PROJECT_DIR / ".gitignore"

SCRIPTS = [("release", RELEASE_SCRIPT), ("build", BUILD_SCRIPT)]
ENTITLEMENT_FILES = [("app", APP_ENTITLEMENTS), ("collector", COLLECTOR_ENTITLEMENTS)]

FLAGS = ["--skip-notarize", "--dry-run", "--help"]
RELEASE_ENV_VARS = [
    "LIST_SIGNING_IDENTITY",
    "LIST_NOTARY_PROFILE",
    "LIST_MACOS_DEPLOYMENT_TARGET",
    "LIST_DIST_DIR",
]
BUILD_ENV_VARS = ["LIST_BUNDLE_BRAIN", "LIST_SKIP_ADHOC_SIGN", "LIST_MACOS_DEPLOYMENT_TARGET"]
PASSTHROUGH_ENV_VARS = [
    "PERSLIS_VIEWER_BINARY",
    "PERSLIS_DATA_EXCHANGE_BINARY",
    "PERSLIS_ESTATE_BINARY",
    "PERSLIS_TERMINAL_BINARY",
]

FAKE_IDENTITY = "Developer ID Application: Roll SEO LLC (VN5845CUT7)"
STORE_CREDENTIALS_COMMAND = (
    "xcrun notarytool store-credentials list-notary --apple-id <apple-id> "
    "--team-id VN5845CUT7 --password <app-specific-password>"
)
MISSING_IDENTITY_MESSAGE = 'no "Developer ID Application" signing identity found in the keychain'
MISSING_PROFILE_MESSAGE = 'notarytool keychain profile "list-notary" not found'

# Hardened-runtime exceptions that must never appear (each weakens the runtime).
FORBIDDEN_ENTITLEMENTS = [
    "com.apple.security.cs.disable-library-validation",
    "com.apple.security.cs.allow-unsigned-executable-memory",
    "com.apple.security.cs.allow-jit",
    "com.apple.security.cs.allow-dyld-environment-variables",
    "com.apple.security.cs.debugger",
    "com.apple.security.get-task-allow",
]

# Case names printed by bar/tests/BackendBrainPathTests.swift (PASS <name>).
SWIFT_BRAIN_PATH_CASES = [
    "bundled brain wins when Resources/brain/file_memory.py exists",
    "resolver probes exactly the brain entrypoint marker",
    "bundled brain entrypoint is <brain>/file_memory.py",
    "no bundled brain falls back to <bundle>/../..",
    "development checkout resolves to the repo root",
    "bundled brain is preferred even inside a checkout",
    "nil resourceURL never probes and falls back",
]

SECURITY_SHIM = """#!/bin/bash
# Fake `security`: answers find-identity from FAKE_IDENTITY_COUNT.
if [[ "${1:-}" == "find-identity" ]]; then
  if [[ "${FAKE_IDENTITY_COUNT:-1}" == "0" ]]; then
    echo "     0 valid identities found"
  else
    echo '  1) FB76E463D1E4E6C0D1E9325C7A227B077BD175C7 "Developer ID Application: Roll SEO LLC (VN5845CUT7)"'
    echo "     1 valid identities found"
  fi
  exit 0
fi
echo "security shim: unexpected invocation: $*" >&2
exit 97
"""

XCRUN_SHIM = """#!/bin/bash
# Fake `xcrun`: only `notarytool history` is legal during a dry run.
if [[ "${1:-}" == "notarytool" && "${2:-}" == "history" ]]; then
  if [[ "${FAKE_NOTARY_PROFILE_PRESENT:-1}" == "1" ]]; then
    echo '{"history": []}'
    exit 0
  fi
  echo "Error: No Keychain password item found for profile: ${4:-?}" >&2
  exit 69
fi
echo "xcrun shim: unexpected invocation: $*" >&2
exit 97
"""

NEVER_CALLED_SHIM = """#!/bin/bash
echo "$(basename "$0") shim: must not run during --dry-run: $*" >&2
exit 97
"""


def _run(cmd: list, **kwargs) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          universal_newlines=True, **kwargs)


class TestScriptSyntax(unittest.TestCase):
    def test_bash_syntax_per_script(self) -> None:
        for label, script in SCRIPTS:
            with self.subTest(script=label):
                result = _run(["bash", "-n", str(script)])
                self.assertEqual(result.returncode, 0, f"{script.name}: {result.stderr}")

    @unittest.skipUnless(shutil.which("shellcheck"), "shellcheck is not installed; CI installs it")
    def test_shellcheck_per_script(self) -> None:
        for label, script in SCRIPTS:
            with self.subTest(script=label):
                result = _run(["shellcheck", str(script)])
                self.assertEqual(result.returncode, 0, f"{script.name}:\n{result.stdout}{result.stderr}")

    def test_release_script_is_executable_and_fails_closed(self) -> None:
        mode = RELEASE_SCRIPT.stat().st_mode
        self.assertTrue(mode & stat.S_IXUSR, "scripts/release-macos-dmg.sh must be executable")
        source = RELEASE_SCRIPT.read_text(encoding="utf-8")
        self.assertIn("set -euo pipefail", source)


class TestReleaseHelp(unittest.TestCase):
    def setUp(self) -> None:
        result = _run(["bash", str(RELEASE_SCRIPT), "--help"])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.help_text = result.stdout

    def test_help_lists_every_flag(self) -> None:
        for flag in FLAGS:
            with self.subTest(flag=flag):
                self.assertIn(flag, self.help_text)

    def test_help_lists_every_env_var(self) -> None:
        for var in RELEASE_ENV_VARS + BUILD_ENV_VARS + PASSTHROUGH_ENV_VARS:
            with self.subTest(var=var):
                self.assertIn(var, self.help_text)

    def test_help_documents_every_env_var_the_script_reads(self) -> None:
        # A new LIST_*/PERSLIS_* knob cannot be added without documenting it.
        source = RELEASE_SCRIPT.read_text(encoding="utf-8")
        referenced = sorted(set(re.findall(r"\$\{((?:LIST|PERSLIS)_[A-Z_]+)", source)))
        self.assertTrue(referenced, "release script reads no LIST_* env vars?")
        for var in referenced:
            with self.subTest(var=var):
                self.assertIn(var, self.help_text)

    def test_help_carries_the_one_time_credential_command(self) -> None:
        self.assertIn(STORE_CREDENTIALS_COMMAND, self.help_text)


@unittest.skipUnless(sys.platform == "darwin", "dry run needs the macOS toolchain shims (plutil, spctl)")
class TestReleaseDryRun(unittest.TestCase):
    """--dry-run behind PATH shims: preflight decisions without any real tool."""

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="release_dry_"))
        self.shims = self.tmp / "shims"
        self.shims.mkdir()
        self.dist = self.tmp / "dist"
        self._shim("security", SECURITY_SHIM)
        self._shim("xcrun", XCRUN_SHIM)
        for never in ("codesign", "hdiutil"):
            self._shim(never, NEVER_CALLED_SHIM)

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _shim(self, name: str, body: str) -> None:
        path = self.shims / name
        path.write_text(body, encoding="utf-8")
        path.chmod(0o755)

    def _release(self, *args: str, **env_overrides: str) -> subprocess.CompletedProcess:
        env = {
            "PATH": f"{self.shims}:/usr/bin:/bin:/usr/sbin:/sbin",
            "HOME": str(self.tmp),
            "LC_ALL": "C",
            "LIST_DIST_DIR": str(self.dist),
        }
        env.update(env_overrides)
        return _run(["bash", str(RELEASE_SCRIPT), *args], cwd=str(PROJECT_DIR), env=env, timeout=120)

    def test_fails_fast_without_a_developer_id_identity(self) -> None:
        result = self._release("--dry-run", FAKE_IDENTITY_COUNT="0")
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn("ERROR: " + MISSING_IDENTITY_MESSAGE, result.stderr)
        self.assertIn("LIST_SIGNING_IDENTITY", result.stderr)
        self.assertFalse(self.dist.exists(), "a failed preflight must not create dist/")

    def test_fails_fast_without_the_notary_profile(self) -> None:
        result = self._release("--dry-run", FAKE_NOTARY_PROFILE_PRESENT="0")
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn("ERROR: " + MISSING_PROFILE_MESSAGE, result.stderr)
        self.assertIn(STORE_CREDENTIALS_COMMAND, result.stderr)
        self.assertFalse(self.dist.exists())

    def test_rejects_an_identity_override_that_is_not_in_the_keychain(self) -> None:
        result = self._release("--dry-run", LIST_SIGNING_IDENTITY="Developer ID Application: Nobody (0000000000)")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("LIST_SIGNING_IDENTITY", result.stderr)
        self.assertIn("is not a codesigning identity in the keychain", result.stderr)

    def test_happy_dry_run_prints_the_plan_and_writes_nothing(self) -> None:
        result = self._release("--dry-run")
        self.assertEqual(result.returncode, 0, result.stderr)
        plan = result.stdout
        for needle in (
            "macOS release plan",
            FAKE_IDENTITY,
            "team id:            VN5845CUT7",
            "version:            0.6.1",
            "keychain profile list-notary",
            "LIST_BUNDLE_BRAIN=1 LIST_SKIP_ADHOC_SIGN=1",
            "sign order:",
            "ListActivityCollector.app",
            "--options runtime --timestamp",
            "-format UDZO",
            str(self.dist / "List-0.6.1.dmg"),
            str(self.dist / "List-0.6.1.dmg.sha256"),
            str(self.dist / "List-0.6.1.release.json"),
            "DRY RUN: nothing was built, signed or written.",
        ):
            with self.subTest(needle=needle):
                self.assertIn(needle, plan)
        self.assertNotIn("UNNOTARIZED", plan)
        # codesign/hdiutil shims exit 97 if touched, so exit 0 above already
        # proves nothing was signed or packaged; the dist dir pins "written".
        self.assertFalse(self.dist.exists(), "dry run must not create the dist dir")

    def test_skip_notarize_dry_run_names_an_unnotarized_artifact(self) -> None:
        # The notary profile is absent here; --skip-notarize must not need it.
        result = self._release("--skip-notarize", "--dry-run", FAKE_NOTARY_PROFILE_PRESENT="0")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("SKIPPED (--skip-notarize)", result.stdout)
        self.assertIn("NOT releasable", result.stdout)
        self.assertIn(str(self.dist / "List-0.6.1-UNNOTARIZED.dmg"), result.stdout)
        self.assertFalse(self.dist.exists())

    def test_unknown_flag_is_rejected(self) -> None:
        result = self._release("--yolo")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("unknown argument: --yolo", result.stderr)


class TestBrainBundlingSources(unittest.TestCase):
    def setUp(self) -> None:
        self.build = BUILD_SCRIPT.read_text(encoding="utf-8")
        self.backend = BACKEND_SWIFT.read_text(encoding="utf-8")
        self.monolith = MONOLITH_SWIFT.read_text(encoding="utf-8")

    def _main_swiftc_line(self) -> str:
        lines = [line for line in self.build.splitlines()
                 if line.startswith("swiftc") and 'Contents/MacOS/List"' in line]
        self.assertEqual(len(lines), 1, "exactly one swiftc line builds the main executable")
        return lines[0]

    def test_build_script_compiles_backend_swift_before_the_monolith(self) -> None:
        line = self._main_swiftc_line()
        self.assertIn(" Backend.swift ", line)
        self.assertLess(line.index("Backend.swift"), line.index("FileMemoryBar.swift"))

    def test_monolith_no_longer_defines_enum_backend(self) -> None:
        self.assertNotIn("enum Backend", self.monolith)
        self.assertIn("enum Backend {", self.backend)
        # Call sites still compile against the same name and type.
        self.assertIn("static var projectDir: URL", self.backend)
        self.assertIn("Backend.projectDir", self.monolith)

    def test_backend_prefers_bundled_brain_then_falls_back_to_checkout(self) -> None:
        self.assertIn('bundledBrainDirectoryName = "brain"', self.backend)
        self.assertIn('brainEntrypointName = "file_memory.py"', self.backend)
        self.assertIn("Bundle.main.resourceURL", self.backend)
        self.assertIn("static func resolveBrainLocation(bundlePath: String, resourceURL: URL?,", self.backend)
        # Legacy fallback is exactly bundlePath/../.. (two hops), nothing else.
        self.assertEqual(self.backend.count(".deletingLastPathComponent()"), 2)

    def test_backend_never_writes_bytecode_into_the_signed_bundle(self) -> None:
        self.assertIn('environment["PYTHONDONTWRITEBYTECODE"] = "1"', self.backend)
        self.assertIn("if brain.isBundled {", self.backend)

    def test_build_script_bundles_the_brain_only_when_asked(self) -> None:
        self.assertRegex(self.build, r'if \[\[ "\$\{LIST_BUNDLE_BRAIN:-0\}" == "1" \]\]; then')
        for needle in (
            "Contents/Resources/brain",
            '"$REPO_ROOT/file_memory.py"',
            '"$REPO_ROOT"/file_memory_*.py',
            "list_kist_mcp.py",
            "list_outreach_mcp.py",
            "docs/PRIVACY.md",
            "bar/assets/menubar-icon.png",
        ):
            with self.subTest(needle=needle):
                self.assertIn(needle, self.build)

    def test_build_script_can_skip_adhoc_signing_for_the_release_signer(self) -> None:
        self.assertRegex(self.build, r'if \[\[ "\$\{LIST_SKIP_ADHOC_SIGN:-0\}" == "1" \]\]; then')
        self.assertIn('SIGNING_IDENTITY="${LIST_SIGNING_IDENTITY:--}"', self.build)
        self.assertIn('codesign -f -s "$SIGNING_IDENTITY" "$APP"', self.build)

    def test_build_script_deployment_target_is_explicit_and_matches_both_plists(self) -> None:
        self.assertIn('DEPLOYMENT_TARGET="${LIST_MACOS_DEPLOYMENT_TARGET:-13.0}"', self.build)
        self.assertIn('MIN_SYSTEM_VERSION="$DEPLOYMENT_TARGET"', self.build)
        self.assertEqual(self.build.count('<key>LSMinimumSystemVersion</key><string>${MIN_SYSTEM_VERSION}</string>'), 2)
        self.assertIn("<key>LSMinimumSystemVersion</key><string>${MIN_SYSTEM_VERSION}</string>", self.build)
        self.assertIn('-apple-macos${DEPLOYMENT_TARGET}', self.build)

    def test_apple_events_usage_string_matches_the_entitlement(self) -> None:
        # The entitlement without the usage string gives users a blank prompt.
        self.assertIn("NSAppleEventsUsageDescription", self.build)

    def test_every_top_level_module_is_covered_by_the_bundle_globs(self) -> None:
        # A new top-level module that is neither file_memory*.py nor one of the
        # two MCP bridges would silently be left out of the bundled brain.
        covered = {"file_memory.py", "list_kist_mcp.py", "list_outreach_mcp.py"}
        stray = sorted(
            path.name for path in PROJECT_DIR.glob("*.py")
            if path.name not in covered and not path.name.startswith("file_memory_")
        )
        self.assertEqual(stray, [], "add these to the LIST_BUNDLE_BRAIN copy list in bar/build-filememory-bar.sh")


class TestEntitlements(unittest.TestCase):
    @unittest.skipUnless(shutil.which("plutil"), "plutil is macOS-only")
    def test_each_entitlements_file_lints(self) -> None:
        for label, path in ENTITLEMENT_FILES:
            with self.subTest(file=label):
                result = _run(["plutil", "-lint", str(path)])
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_main_app_requests_only_apple_events(self) -> None:
        with APP_ENTITLEMENTS.open("rb") as fh:
            entitlements = plistlib.load(fh)
        self.assertEqual(entitlements, {"com.apple.security.automation.apple-events": True})

    def test_collector_requests_nothing(self) -> None:
        with COLLECTOR_ENTITLEMENTS.open("rb") as fh:
            entitlements = plistlib.load(fh)
        self.assertEqual(entitlements, {})

    def test_no_runtime_weakening_entitlement_in_any_file(self) -> None:
        for label, path in ENTITLEMENT_FILES:
            with path.open("rb") as fh:
                keys = set(plistlib.load(fh))
            for forbidden in FORBIDDEN_ENTITLEMENTS:
                with self.subTest(file=label, key=forbidden):
                    self.assertNotIn(forbidden, keys)


class TestReleaseScriptContract(unittest.TestCase):
    def setUp(self) -> None:
        self.source = RELEASE_SCRIPT.read_text(encoding="utf-8")

    def test_signs_with_hardened_runtime_timestamp_and_force(self) -> None:
        self.assertIn("codesign --force --options runtime --timestamp --sign", self.source)
        self.assertIn("--entitlements", self.source)

    def test_signs_inside_out_helpers_then_login_item_then_app(self) -> None:
        body = self.source[self.source.index("sign_app() {"):]
        body = body[:body.index("\n}\n")]
        order = [body.index(token) for token in (
            'sign_loose_machos "$collector"',
            'sign_loose_machos "$APP"',
            'sign_code "$collector" "$COLLECTOR_ENTITLEMENTS"',
            'sign_code "$APP" "$APP_ENTITLEMENTS"',
        )]
        self.assertEqual(order, sorted(order), "sign order must be helpers → login item → app")

    def test_verifies_deep_strict_and_prints_entitlements(self) -> None:
        self.assertIn("codesign --verify --deep --strict --verbose=2", self.source)
        self.assertIn("codesign -dv --entitlements -", self.source)
        self.assertIn("flags=.*runtime", self.source)

    def test_notarizes_with_keychain_profile_wait_json_and_fetches_the_log(self) -> None:
        self.assertIn('--keychain-profile "$NOTARY_PROFILE" --wait --output-format json', self.source)
        self.assertIn('xcrun notarytool log', self.source)
        self.assertIn('!= "Accepted"', self.source)

    def test_staples_and_validates_both_the_app_and_the_dmg(self) -> None:
        self.assertIn('xcrun stapler staple "$APP"', self.source)
        self.assertIn('xcrun stapler validate "$APP"', self.source)
        self.assertIn('xcrun stapler staple "$DMG_PATH"', self.source)
        self.assertIn('xcrun stapler validate "$DMG_PATH"', self.source)
        self.assertIn("spctl -a -t open --context context:primary-signature -v", self.source)

    def test_dmg_is_udzo_with_an_applications_symlink_and_is_signed(self) -> None:
        self.assertIn('-ov -fs "HFS+" -format UDZO', self.source)
        self.assertIn('-volname "$VOLUME_NAME"', self.source)
        self.assertIn('ln -s /Applications', self.source)
        self.assertIn('codesign --force --timestamp --sign "$SIGNING_IDENTITY" "$DMG_PATH"', self.source)
        self.assertIn('hdiutil verify "$DMG_PATH"', self.source)

    def test_hdiutil_create_retries_the_resource_busy_race_but_stays_bounded(self) -> None:
        # Seen live: the first `hdiutil create` after signing failed with
        # "Resource busy" and the identical command succeeded seconds later.
        self.assertIn("HDIUTIL_CREATE_ATTEMPTS=5", self.source)
        self.assertIn("hdiutil_create_with_retry", self.source)
        self.assertRegex(self.source, r'die "hdiutil create failed \$HDIUTIL_CREATE_ATTEMPTS times')

    def test_unnotarized_artifacts_are_named_and_called_out(self) -> None:
        self.assertIn('ARTIFACT_STEM="$ARTIFACT_STEM-UNNOTARIZED"', self.source)
        self.assertIn("NOT RELEASABLE:", self.source)

    def test_builds_with_the_release_knobs(self) -> None:
        self.assertIn('LIST_BUNDLE_BRAIN=1 LIST_SKIP_ADHOC_SIGN=1 LIST_MACOS_DEPLOYMENT_TARGET="$DEPLOYMENT_TARGET"', self.source)

    def test_bundled_brain_smoke_runs_version_and_forbids_pycache(self) -> None:
        self.assertIn('PYTHONDONTWRITEBYTECODE=1 "$PYTHON" file_memory.py --version', self.source)
        self.assertIn("-name __pycache__", self.source)

    def test_receipt_and_checksum_are_written(self) -> None:
        self.assertIn('shasum -a 256 "$DMG_NAME" > "$SHA_PATH"', self.source)
        for key in ("signing_identity", "git_revision", "notarized", "app_submission_id",
                    "dmg_submission_id", "started_at", "finished_at", "binary_min_macos"):
            with self.subTest(key=key):
                self.assertIn(f'"{key}"', self.source)

    def test_only_deletes_under_dist(self) -> None:
        deletions = [line.strip() for line in self.source.splitlines() if re.search(r"\brm -r?f\b", line)]
        self.assertTrue(deletions)
        for line in deletions:
            with self.subTest(line=line):
                self.assertRegex(line, r'rm -r?f "\$(STAGING_DIR|DMG_PATH)"')

    def test_gitignore_excludes_release_outputs(self) -> None:
        lines = GITIGNORE.read_text(encoding="utf-8").splitlines()
        self.assertIn("dist/", lines)
        self.assertIn("*.dmg", lines)


class TestRunbook(unittest.TestCase):
    def test_runbook_labels_honestly_and_documents_the_one_time_step(self) -> None:
        text = RUNBOOK.read_text(encoding="utf-8")
        head = "\n".join(text.splitlines()[:20])
        self.assertIn("PILOT-READY", head)
        self.assertIn(STORE_CREDENTIALS_COMMAND, text)
        for section in ("Rollback", "Known gaps", "receipt", "python3", "Ollama", "PRO-G40", "perslis.com"):
            with self.subTest(section=section):
                self.assertIn(section, text)


class TestSwiftBrainPathResolver(unittest.TestCase):
    @unittest.skipUnless(shutil.which("swiftc"), "swiftc not on PATH; the Swift cases run where the app builds")
    def test_resolver_cases_pass(self) -> None:
        # Same convention as docs/APPLICATIONS.md for BackendProcessOutputTests:
        # compile the unit with its harness, run the executable.
        with tempfile.TemporaryDirectory(prefix="brainpath_") as tmp:
            exe = Path(tmp) / "BackendBrainPathTests"
            compile_result = _run(
                ["swiftc", "-o", str(exe), str(BACKEND_SWIFT), str(PROCESS_OUTPUT_SWIFT), str(BRAIN_PATH_HARNESS)],
                timeout=600,
            )
            self.assertEqual(compile_result.returncode, 0, compile_result.stderr)
            run_result = _run([str(exe)], timeout=60)
            self.assertEqual(run_result.returncode, 0, run_result.stdout + run_result.stderr)
            for case in SWIFT_BRAIN_PATH_CASES:
                with self.subTest(case=case):
                    self.assertIn("PASS " + case, run_result.stdout)
            self.assertNotIn("FAIL ", run_result.stdout)
            self.assertIn(f"{len(SWIFT_BRAIN_PATH_CASES)} brain-path resolution checks passed.", run_result.stdout)


if __name__ == "__main__":
    unittest.main()
