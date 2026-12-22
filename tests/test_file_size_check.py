"""Unit tests for transfer byte count comparison."""

import unittest

from src.wildlife_station.ingestion.file_snapshot import (
    FileSnapshot,
)

from src.wildlife_station.ingestion.file_size_check import (
    SizeStatus,
    compare_received_size,
)


class TestFileSizeCheck(unittest.TestCase):

    def make_snapshot(self, size):
        return FileSnapshot(
            device=1,
            inode=100,
            size=size,
            mtime_ns=1000,
            ctime_ns=1000,
        )

    def test_exact_match(self):
        result = compare_received_size(
            self.make_snapshot(1000), 1000
        )

        self.assertEqual(result.status, SizeStatus.MATCH)
        self.assertEqual(result.received_bytes, 1000)
        self.assertEqual(result.actual_bytes, 1000)
        self.assertEqual(result.difference, 0)

    def test_smaller_file(self):
        result = compare_received_size(
            self.make_snapshot(800), 1000
        )

        self.assertEqual(result.status, SizeStatus.MISMATCH)
        self.assertEqual(result.difference, -200)

    def test_larger_file(self):
        result = compare_received_size(
            self.make_snapshot(1200), 1000
        )

        self.assertEqual(result.status, SizeStatus.MISMATCH)
        self.assertEqual(result.difference, 200)

    def test_unknown_received_size(self):
        result = compare_received_size(
            self.make_snapshot(1000), None
        )

        self.assertEqual(result.status, SizeStatus.UNKNOWN)
        self.assertIsNone(result.received_bytes)
        self.assertIsNone(result.difference)

    def test_empty_file_match(self):
        snapshot = self.make_snapshot(0)
        result = compare_received_size(snapshot, 0)

        self.assertEqual(result.status, SizeStatus.MATCH)
        self.assertTrue(snapshot.is_empty)

    def test_empty_file_mismatch(self):
        result = compare_received_size(
            self.make_snapshot(0), 1000
        )

        self.assertEqual(result.status, SizeStatus.MISMATCH)
        self.assertEqual(result.difference, -1000)

    def test_large_file(self):
        size = 10 * 1024**3

        result = compare_received_size(
            self.make_snapshot(size), size
        )

        self.assertEqual(result.status, SizeStatus.MATCH)

    def test_invalid_received_sizes(self):
        for value in (-1, 1.5, "1000", True, False):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    compare_received_size(
                        self.make_snapshot(1000), value
                    )


if __name__ == "__main__":
    unittest.main()