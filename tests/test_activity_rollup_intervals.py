#!/usr/bin/env python3
"""Collector migration overlaps retain the same evidence after the sweep fix."""
import random
import unittest
from datetime import datetime, timedelta

from file_memory_activity_rollup import _visible_segments


class TestActivityIntervals(unittest.TestCase):
    def test_sweep_matches_exhaustive_selection_for_overlaps_ties_and_gaps(self):
        randomizer = random.Random(27)
        epoch = datetime(2026, 11, 7)
        for trial in range(30):
            segments = []
            for identifier in range(100):
                start = randomizer.randrange(0, 1000)
                end = start + randomizer.randrange(1, 100)
                segments.append({"start": epoch + timedelta(seconds=start),
                                 "end": epoch + timedelta(seconds=end),
                                 "priority": randomizer.randrange(1, 4), "row": identifier})
            boundaries = sorted({p for s in segments for p in (s["start"], s["end"])})
            expected = []
            for start, end in zip(boundaries, boundaries[1:]):
                candidates = [s for s in segments if s["start"] <= start and s["end"] >= end]
                if candidates:
                    expected.append((start, end, max(candidates, key=lambda s: s["priority"])["row"]))
            with self.subTest(trial=trial):
                self.assertEqual(_visible_segments(segments), expected)
        self.assertEqual(_visible_segments([]), [])
