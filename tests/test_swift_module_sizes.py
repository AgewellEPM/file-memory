#!/usr/bin/env python3
"""Pins for the bar/FileMemoryBar.swift monolith split (no behavior change).

One assertion per file, naming the file, so a regression tells you WHICH
module grew, lost its wrapper, or dropped out of the build — instead of
"the split broke". The same shape as tests/test_video_module_sizes.py.
"""

from __future__ import annotations

import unittest
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parent.parent
BAR = PROJECT_DIR / "bar"
BUILD_SCRIPT = BAR / "build-filememory-bar.sh"

# The 19 files the split produced. Each is held to the project's ≤1,000-line
# target; the rest of bar/ only has to stay out of the RED zone.
SPLIT_FILES = [
    "BackendModels.swift",
    "FileMemoryBar.swift",
    "MainViewController.swift",
    "MainViewController+Billing.swift",
    "MainViewController+Calendar.swift",
    "MainViewController+Chat.swift",
    "MainViewController+DayContent.swift",
    "MainViewController+Detail.swift",
    "MainViewController+Files.swift",
    "MainViewController+Home.swift",
    "MainViewController+Navigation.swift",
    "MainViewController+NetworkEstate.swift",
    "MainViewController+Search.swift",
    "MainViewController+Semantic.swift",
    "MainViewController+Shell.swift",
    "MainViewController+SystemStatus.swift",
    "MainViewController+VirtualMachines.swift",
    "SettingsView.swift",
    "UIPrimitives.swift",
]

SPLIT_MAX_LINES = 1000
OTHER_MAX_LINES = 1200
ENTRYPOINT_MAX_LINES = 400

# Pre-existing files that are already over OTHER_MAX_LINES. This split did not
# touch them; the pin freezes them at today's size so they cannot grow.
KNOWN_OVERSIZE = {"ProjectWorkspaceView.swift": 1238}

# Compiled into its own login-item binary, never into Contents/MacOS/List.
COLLECTOR = "ListActivityCollector.swift"


def line_count(path: Path) -> int:
    return len(path.read_text(encoding="utf-8").splitlines())


def bar_swift_names() -> set:
    return {p.name for p in BAR.glob("*.swift")}


class TestSplitFileSizes(unittest.TestCase):
    def test_every_split_file_exists(self) -> None:
        for name in SPLIT_FILES:
            with self.subTest(file=name):
                self.assertTrue(
                    (BAR / name).is_file(), f"bar/{name} is missing from the split"
                )

    def test_every_split_file_is_within_the_line_target(self) -> None:
        for name in SPLIT_FILES:
            with self.subTest(file=name):
                count = line_count(BAR / name)
                self.assertLessEqual(
                    count, SPLIT_MAX_LINES,
                    f"bar/{name} is {count} lines (> {SPLIT_MAX_LINES}); split it further",
                )


class TestRemainingBarModuleSizes(unittest.TestCase):
    def test_other_bar_modules_stay_out_of_the_red_zone(self) -> None:
        others = sorted(bar_swift_names() - set(SPLIT_FILES))
        self.assertTrue(others, "bar/ should still hold the pre-existing modules")
        for name in others:
            with self.subTest(file=name):
                count = line_count(BAR / name)
                cap = KNOWN_OVERSIZE.get(name, OTHER_MAX_LINES)
                self.assertLessEqual(
                    count, cap,
                    f"bar/{name} is {count} lines (> {cap}); refactor before adding to it",
                )

    def test_known_oversize_entries_are_still_real_and_still_oversize(self) -> None:
        # A stale allowance would silently raise the cap on a file that has
        # since been split, so the exemption must keep earning itself.
        for name, pinned in KNOWN_OVERSIZE.items():
            with self.subTest(file=name):
                path = BAR / name
                self.assertTrue(path.is_file(), f"bar/{name} in KNOWN_OVERSIZE does not exist")
                count = line_count(path)
                self.assertEqual(
                    count, pinned,
                    f"bar/{name} is {count} lines, pinned at {pinned}; "
                    "update KNOWN_OVERSIZE (down only) or drop the exemption",
                )


class TestBuildScriptCompilesEverySplitFile(unittest.TestCase):
    def setUp(self) -> None:
        self.build = BUILD_SCRIPT.read_text(encoding="utf-8")

    def _main_swiftc_line(self) -> str:
        # Selected exactly the way tests/test_release_macos_dmg.py selects it,
        # so the two pins can never disagree about which line is the build.
        lines = [line for line in self.build.splitlines()
                 if line.startswith("swiftc") and 'Contents/MacOS/List"' in line]
        self.assertEqual(len(lines), 1, "exactly one swiftc line builds the main executable")
        return lines[0]

    def test_swiftc_line_lists_every_bar_module_except_the_collector(self) -> None:
        listed = [tok for tok in self._main_swiftc_line().split() if tok.endswith(".swift")]
        self.assertEqual(
            len(listed), len(set(listed)), "a source file is listed twice on the swiftc line"
        )
        expected = bar_swift_names() - {COLLECTOR}
        for name in sorted(expected):
            with self.subTest(file=name):
                self.assertIn(name, listed, f"bar/{name} is never compiled into List")
        for name in sorted(set(listed) - expected):
            with self.subTest(file=name):
                self.fail(f"swiftc line compiles {name}, which is not a bar/*.swift module")

    def test_collector_is_not_compiled_into_the_main_binary(self) -> None:
        listed = [tok for tok in self._main_swiftc_line().split() if tok.endswith(".swift")]
        self.assertNotIn(COLLECTOR, listed)

    def test_swiftc_line_ends_with_the_entrypoint(self) -> None:
        listed = [tok for tok in self._main_swiftc_line().split() if tok.endswith(".swift")]
        self.assertEqual(listed[-1], "FileMemoryBar.swift")


class TestEntrypointFile(unittest.TestCase):
    def setUp(self) -> None:
        self.source = (BAR / "FileMemoryBar.swift").read_text(encoding="utf-8")

    def test_entrypoint_stays_small(self) -> None:
        count = line_count(BAR / "FileMemoryBar.swift")
        self.assertLessEqual(
            count, ENTRYPOINT_MAX_LINES,
            f"bar/FileMemoryBar.swift is {count} lines; it holds only the app entrypoint",
        )

    def test_entrypoint_owns_the_app_lifecycle(self) -> None:
        for marker in ("@main", "final class AppDelegate", "weak var gAppDelegate"):
            with self.subTest(marker=marker):
                self.assertIn(
                    marker, self.source, f"bar/FileMemoryBar.swift lost {marker!r}"
                )

    def test_entrypoint_declares_no_view_controllers(self) -> None:
        for marker in ("class MainViewController", "class SettingsViewController"):
            with self.subTest(marker=marker):
                self.assertNotIn(
                    marker, self.source,
                    f"bar/FileMemoryBar.swift still declares {marker!r}; "
                    "it belongs in its own module",
                )


class TestMainViewControllerLayout(unittest.TestCase):
    def test_exactly_one_file_declares_the_class(self) -> None:
        owners = sorted(
            p.name for p in BAR.glob("*.swift")
            if "final class MainViewController" in p.read_text(encoding="utf-8")
        )
        self.assertEqual(
            owners, ["MainViewController.swift"],
            f"MainViewController must be declared once; found in {owners}",
        )

    def test_every_extension_file_is_only_an_extension(self) -> None:
        parts = sorted(p.name for p in BAR.glob("MainViewController+*.swift"))
        self.assertEqual(
            parts, sorted(n for n in SPLIT_FILES if n.startswith("MainViewController+")),
            "bar/ holds a MainViewController+ file the pins do not know about",
        )
        for name in parts:
            source = (BAR / name).read_text(encoding="utf-8")
            with self.subTest(file=name):
                self.assertIn(
                    "extension MainViewController {", source,
                    f"bar/{name} must wrap its members in an extension",
                )
                self.assertNotIn(
                    "final class", source,
                    f"bar/{name} declares a class; extensions hold no stored state",
                )
                self.assertNotIn(
                    "struct FM", source,
                    f"bar/{name} declares a backend model; those live in BackendModels.swift",
                )


if __name__ == "__main__":
    unittest.main()
