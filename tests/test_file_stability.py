import unittest

from dataclasses import replace
from pathlib import Path

from src.wildlife_station.ingestion.file_snapshot import (
    FileSnapshot,
)

from src.wildlife_station.ingestion.file_stability import (
    FileStabilityTracker,
    StabilityStatus,
)


class TestFileStabilityTracker(unittest.TestCase):

    def setUp(self):
        self.path = Path("/storage/video.mp4")

        self.snapshot = FileSnapshot(
            device=1,
            inode=100,
            size=50000000,
            mtime_ns=1000,
            ctime_ns=1000,
        )

        self.tracker = FileStabilityTracker(
            stability_seconds=15,
            max_observation_gap=60,
        )

    def observe(self, now, snapshot=None):
        if snapshot is None:
            snapshot = self.snapshot

        observations = self.tracker.observe(
            {self.path: snapshot},
            now=now,
        )

        return observations[self.path]

    def test_first_observation(self):
        result = self.observe(0)

        self.assertEqual(
            result.status,
            StabilityStatus.OBSERVING,
        )

        self.assertEqual(result.stable_seconds, 0)

    def test_before_stability_threshold(self):
        self.observe(0)

        result = self.observe(14.999)

        self.assertEqual(
            result.status,
            StabilityStatus.OBSERVING,
        )

    def test_exact_stability_threshold(self):
        self.observe(0)

        result = self.observe(15)

        self.assertEqual(
            result.status,
            StabilityStatus.STABLE,
        )

        self.assertEqual(result.stable_seconds, 15)

    def test_stability_is_preserved(self):
        self.observe(0)
        self.observe(15)

        result = self.observe(30)

        self.assertEqual(
            result.status,
            StabilityStatus.STABLE,
        )

        self.assertEqual(result.stable_seconds, 30)

    def test_growing_file_resets_timer(self):
        self.observe(0)
        self.observe(10)

        changed = replace(
            self.snapshot,
            size=self.snapshot.size + 100,
        )

        result = self.observe(15, changed)

        self.assertEqual(
            result.status,
            StabilityStatus.OBSERVING,
        )

        self.assertEqual(result.stable_seconds, 0)

        result = self.observe(30, changed)

        self.assertEqual(
            result.status,
            StabilityStatus.STABLE,
        )

    def test_physical_identity_changes_reset_timer(self):
        changes = (
            {"device": 2},
            {"inode": 101},
            {"mtime_ns": 2000},
            {"ctime_ns": 2000},
        )

        for change in changes:
            with self.subTest(change=change):

                self.tracker.reset()
                self.observe(0)
                self.observe(15)

                changed = replace(
                    self.snapshot,
                    **change,
                )

                result = self.observe(20, changed)

                self.assertEqual(
                    result.status,
                    StabilityStatus.OBSERVING,
                )

                self.assertEqual(
                    result.stable_seconds,
                    0,
                )

    def test_empty_file_never_becomes_stable(self):
        empty = replace(
            self.snapshot,
            size=0,
        )

        self.observe(0, empty)
        result = self.observe(30, empty)

        self.assertEqual(
            result.status,
            StabilityStatus.EMPTY,
        )

        self.assertEqual(result.stable_seconds, 0)

    def test_empty_file_discards_previous_history(self):
        self.observe(0)
        self.observe(15)

        empty = replace(
            self.snapshot,
            size=0,
        )

        self.observe(20, empty)

        result = self.observe(25)

        self.assertEqual(
            result.status,
            StabilityStatus.OBSERVING,
        )

        self.assertEqual(result.stable_seconds, 0)

    def test_missing_file_loses_history(self):
        self.observe(0)
        self.observe(15)

        self.tracker.observe({}, now=20)

        result = self.observe(25)

        self.assertEqual(
            result.status,
            StabilityStatus.OBSERVING,
        )

        self.assertEqual(result.stable_seconds, 0)

    def test_multiple_files_are_independent(self):
        other = Path("/storage/other.mp4")

        other_snapshot = replace(
            self.snapshot,
            inode=200,
        )

        self.tracker.observe({
            self.path: self.snapshot,
            other: other_snapshot,
        }, now=0)

        changed = replace(
            other_snapshot,
            size=60000000,
        )

        results = self.tracker.observe({
            self.path: self.snapshot,
            other: changed,
        }, now=15)

        self.assertEqual(
            results[self.path].status,
            StabilityStatus.STABLE,
        )

        self.assertEqual(
            results[other].status,
            StabilityStatus.OBSERVING,
        )

    def test_long_observation_gap_resets_history(self):
        self.observe(0)

        result = self.observe(61)

        self.assertEqual(
            result.status,
            StabilityStatus.OBSERVING,
        )

        self.assertEqual(result.stable_seconds, 0)

    def test_exact_maximum_gap_is_allowed(self):
        self.observe(0)

        result = self.observe(60)

        self.assertEqual(
            result.status,
            StabilityStatus.STABLE,
        )

        self.assertEqual(result.stable_seconds, 60)

    def test_clock_regression_resets_history(self):
        self.observe(100)
        self.observe(115)

        result = self.observe(90)

        self.assertEqual(
            result.status,
            StabilityStatus.OBSERVING,
        )

        self.assertEqual(result.stable_seconds, 0)

    def test_repeated_timestamp_does_not_add_time(self):
        self.observe(0)

        for _ in range(10):
            result = self.observe(0)

        self.assertEqual(
            result.status,
            StabilityStatus.OBSERVING,
        )

        self.assertEqual(result.stable_seconds, 0)

    def test_explicit_reset(self):
        self.observe(0)
        self.observe(15)

        self.tracker.reset()

        result = self.observe(20)

        self.assertEqual(
            result.status,
            StabilityStatus.OBSERVING,
        )

        self.assertEqual(result.stable_seconds, 0)

    def test_invalid_configuration(self):
        values = (
            -1,
            0,
            True,
            None,
            "15",
            float("nan"),
            float("inf"),
        )

        for value in values:
            with self.subTest(value=value):

                with self.assertRaises(ValueError):
                    FileStabilityTracker(
                        stability_seconds=value
                    )

                with self.assertRaises(ValueError):
                    FileStabilityTracker(
                        max_observation_gap=value
                    )

    def test_invalid_observation_time(self):
        values = (
            -1,
            True,
            "15",
            float("nan"),
            float("inf"),
        )

        for value in values:
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    self.observe(value)

    def test_invalid_paths(self):
        paths = (
            "video.mp4",
            "../video.mp4",
            "/storage/../video.mp4",
        )

        for path in paths:
            with self.subTest(path=path):

                with self.assertRaises(ValueError):
                    self.tracker.observe(
                        {path: self.snapshot},
                        now=0,
                    )

    def test_invalid_snapshot(self):
        with self.assertRaises(ValueError):
            self.tracker.observe(
                {self.path: None},
                now=0,
            )

    def test_duplicate_normalized_path(self):
        with self.assertRaises(ValueError):
            self.tracker.observe({
                self.path: self.snapshot,
                str(self.path): self.snapshot,
            }, now=0)


if __name__ == "__main__":
    unittest.main()