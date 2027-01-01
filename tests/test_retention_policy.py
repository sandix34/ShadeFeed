import unittest

from dataclasses import replace

from wildlife_station.storage.disk_capacity import DiskCapacity
from wildlife_station.storage.retention_policy import (
    RetentionPolicy,
    RetentionRecording,
    preview_retention,
)


NOW = 2_000_000_000
AGE = 7 * 86400


def capacity(available=190, read_only=False):
    return DiskCapacity(
        device_id=1,
        total_bytes=1000,
        free_bytes=available,
        available_bytes=available,
        read_only=read_only,
    )


def recording(name="video", size=50, **changes):
    base = RetentionRecording(
        recording_id=name,
        size_bytes=size,
        catalogued=True,
        protected=False,
        qualified=True,
        archive_confirmed=True,
        independent_remote_copy_verified=True,
        archived_at=NOW - AGE,
    )
    return replace(base, **changes)


class RetentionPolicyTests(unittest.TestCase):

    def preview(self, records, available=190, **kwargs):
        return preview_retention(
            records, capacity(available),
            now=NOW, **kwargs
        )

    def test_normal_capacity(self):
        p = self.preview([recording()], available=500)
        self.assertFalse(p.pressure)
        self.assertFalse(p.decisions[0].selected)
        self.assertEqual(p.estimated_release_bytes, 0)
        self.assertIn("NO_CAPACITY_PRESSURE", p.decisions[0].reasons)

    def test_exact_trigger_is_not_pressure(self):
        self.assertFalse(self.preview([], available=200).pressure)

    def test_pressure_target(self):
        p = self.preview([recording()])
        self.assertTrue(p.pressure)
        self.assertEqual(p.target_release_bytes, 110)
        self.assertEqual(p.estimated_release_bytes, 50)
        self.assertTrue(p.decisions[0].selected)

    def test_protection_gates(self):
        cases = [
            ({"catalogued": False}, "NOT_CATALOGUED"),
            ({"protected": True}, "PROTECTED"),
            ({"qualified": False}, "NOT_QUALIFIED"),
            ({"archive_confirmed": False}, "NO_CONFIRMED_ARCHIVE"),
            ({"independent_remote_copy_verified": False},
             "NO_VERIFIED_INDEPENDENT_REMOTE_COPY"),
            ({"archived_at": None}, "UNKNOWN_ARCHIVE_AGE"),
            ({"archived_at": NOW + 1}, "CLOCK_UNCERTAIN"),
            ({"archived_at": NOW - AGE + 1}, "MINIMUM_AGE_NOT_REACHED"),
        ]

        for changes, reason in cases:
            with self.subTest(reason=reason):
                p = self.preview([recording(**changes)])
                self.assertFalse(p.decisions[0].selected)
                self.assertIn(reason, p.decisions[0].reasons)
                self.assertEqual(p.estimated_release_bytes, 0)

    def test_multiple_missing_proofs(self):
        r = RetentionRecording("unknown", 50)
        p = self.preview([r])
        self.assertFalse(p.decisions[0].selected)
        self.assertGreaterEqual(len(p.decisions[0].reasons), 5)

    def test_exact_minimum_age(self):
        self.assertTrue(self.preview([recording()]).decisions[0].selected)

    def test_oldest_first_until_target(self):
        records = [
            recording("c", 30, archived_at=NOW - AGE),
            recording("b", 50, archived_at=NOW - AGE - 10),
            recording("a", 60, archived_at=NOW - AGE - 20),
        ]

        p = self.preview(records)
        self.assertEqual(
            [x.recording_id for x in p.decisions],
            ["a", "b", "c"],
        )
        self.assertEqual(p.estimated_release_bytes, 110)
        self.assertFalse(p.decisions[2].selected)
        self.assertIn("TARGET_ALREADY_REACHED", p.decisions[2].reasons)

    def test_equal_age_is_deterministic(self):
        p = self.preview([recording("b"), recording("a")])
        self.assertEqual(
            [d.recording_id for d in p.decisions],
            ["a", "b"],
        )

    def test_read_only_volume(self):
        p = preview_retention(
            [recording()], capacity(read_only=True), now=NOW
        )
        self.assertFalse(p.decisions[0].selected)
        self.assertIn("READ_ONLY_VOLUME", p.decisions[0].reasons)

    def test_empty_backlog(self):
        p = self.preview([])
        self.assertTrue(p.pressure)
        self.assertEqual(p.estimated_release_bytes, 0)

    def test_duplicate_recording_rejected(self):
        with self.assertRaises(ValueError):
            self.preview([recording(), recording()])

    def test_invalid_policy(self):
        for values in (
            {"trigger_percent": 30, "target_percent": 20},
            {"trigger_percent": 0},
            {"target_percent": 101},
            {"minimum_age_seconds": -1},
        ):
            with self.subTest(values=values):
                with self.assertRaises(ValueError):
                    RetentionPolicy(**values)

    def test_invalid_recording_evidence(self):
        for values in (
            {"protected": 1},
            {"size_bytes": 0},
            {"archived_at": -1},
            {"qualified": None},
        ):
            with self.subTest(values=values):
                with self.assertRaises(ValueError):
                    replace(recording(), **values)

    def test_invalid_capacity(self):
        with self.assertRaises(ValueError):
            preview_retention(
                [], capacity(available=1001), now=NOW
            )

    def test_invalid_clock(self):
        with self.assertRaises(ValueError):
            preview_retention([], capacity(), now=-1)


if __name__ == "__main__":
    unittest.main()
