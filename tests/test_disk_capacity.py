"""Tests for filesystem capacity monitoring."""

import os
import tempfile
import unittest

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from wildlife_station.storage.disk_capacity import (
    CapacityState,
    CapacityThresholds,
    DiskCapacity,
    classify_capacity,
    inspect_capacity,
)


MODULE = "wildlife_station.storage.disk_capacity"


class CapacityClassificationTests(unittest.TestCase):

    def setUp(self):
        self.thresholds = CapacityThresholds()

    def classify(self, available, read_only=False):
        capacity = DiskCapacity(
            device_id=1,
            total_bytes=1000,
            free_bytes=available,
            available_bytes=available,
            read_only=read_only,
        )

        return classify_capacity(
            capacity,
            self.thresholds,
        )

    def test_normal_capacity(self):
        self.assertEqual(
            self.classify(151),
            CapacityState.NORMAL,
        )

    def test_warning_boundary(self):
        self.assertEqual(
            self.classify(150),
            CapacityState.WARNING,
        )

    def test_warning_above_critical(self):
        self.assertEqual(
            self.classify(51),
            CapacityState.WARNING,
        )

    def test_critical_boundary(self):
        self.assertEqual(
            self.classify(50),
            CapacityState.CRITICAL,
        )

    def test_zero_available_capacity(self):
        self.assertEqual(
            self.classify(0),
            CapacityState.CRITICAL,
        )

    def test_custom_thresholds(self):
        self.thresholds = CapacityThresholds(
            warning_percent=30,
            critical_percent=10,
        )

        self.assertEqual(
            self.classify(200),
            CapacityState.WARNING,
        )

        self.assertEqual(
            self.classify(100),
            CapacityState.CRITICAL,
        )

    def test_read_only_takes_priority(self):
        self.assertEqual(
            self.classify(0, read_only=True),
            CapacityState.READ_ONLY,
        )

    def test_invalid_thresholds_rejected(self):
        for warning, critical in (
            (5, 15),
            (10, 10),
            (101, 5),
            (15, -1),
            (15.5, 5),
            (True, 0),
        ):
            with self.subTest(warning=warning, critical=critical):
                with self.assertRaises(ValueError):
                    CapacityThresholds(warning, critical)

    def test_invalid_capacity_rejected(self):
        for total, free, available in (
            (0, 0, 0),
            (100, 101, 50),
            (100, 50, 51),
            (100, 50, -1),
        ):
            with self.subTest(
                total=total,
                free=free,
                available=available,
            ):
                capacity = DiskCapacity(
                    1, total, free, available, False
                )

                with self.assertRaises(ValueError):
                    classify_capacity(
                        capacity,
                        self.thresholds,
                    )

    def test_invalid_threshold_type_rejected(self):
        capacity = DiskCapacity(1, 100, 50, 40, False)

        with self.assertRaises(ValueError):
            classify_capacity(capacity, None)

    def test_capacity_properties(self):
        capacity = DiskCapacity(
            device_id=1,
            total_bytes=1000,
            free_bytes=400,
            available_bytes=300,
            read_only=False,
        )

        self.assertEqual(capacity.used_bytes, 600)
        self.assertEqual(capacity.reserved_bytes, 100)
        self.assertEqual(capacity.available_percent, 30)


class CapacityInspectionTests(unittest.TestCase):

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)

    def filesystem_info(self, **overrides):
        values = {
            "f_frsize": 4096,
            "f_blocks": 1000,
            "f_bfree": 400,
            "f_bavail": 300,
            "f_flag": 0,
        }

        values.update(overrides)
        return SimpleNamespace(**values)

    def test_real_directory_inspection(self):

        before = list(self.root.iterdir())

        result = inspect_capacity(self.root)

        self.assertNotEqual(
            result.state,
            CapacityState.UNAVAILABLE,
        )

        self.assertIsNotNone(result.capacity)

        self.assertEqual(
            result.capacity.device_id,
            self.root.stat().st_dev,
        )

        self.assertEqual(
            before,
            list(self.root.iterdir()),
        )

    def test_missing_directory_unavailable(self):
        result = inspect_capacity(self.root / "missing")

        self.assertEqual(
            result.state,
            CapacityState.UNAVAILABLE,
        )

        self.assertIsNone(result.capacity)

    def test_regular_file_rejected(self):
        path = self.root / "file.txt"
        path.write_text("test")

        result = inspect_capacity(path)

        self.assertEqual(
            result.state,
            CapacityState.UNAVAILABLE,
        )

    def test_directory_symlink_rejected(self):
        directory = self.root / "directory"
        directory.mkdir()

        link = self.root / "link"
        link.symlink_to(directory, target_is_directory=True)

        result = inspect_capacity(link)

        self.assertEqual(
            result.state,
            CapacityState.UNAVAILABLE,
        )

    def test_invalid_paths_rejected(self):
        for path in ("relative", "/storage/../other"):
            with self.subTest(path=path):
                with self.assertRaises(ValueError):
                    inspect_capacity(path)

    def test_filesystem_capacity_calculation(self):
        with patch(
            MODULE + ".os.fstatvfs",
            return_value=self.filesystem_info(),
        ):
            result = inspect_capacity(self.root)

        self.assertEqual(result.state, CapacityState.NORMAL)
        self.assertEqual(
            result.capacity.total_bytes,
            1000 * 4096,
        )
        self.assertEqual(
            result.capacity.available_bytes,
            300 * 4096,
        )
        self.assertEqual(
            result.capacity.reserved_bytes,
            100 * 4096,
        )

    def test_read_only_filesystem_detected(self):
        with patch(
            MODULE + ".os.fstatvfs",
            return_value=self.filesystem_info(
                f_flag=os.ST_RDONLY
            ),
        ):
            result = inspect_capacity(self.root)

        self.assertEqual(
            result.state,
            CapacityState.READ_ONLY,
        )
        self.assertTrue(result.capacity.read_only)

    def test_invalid_block_size_rejected(self):
        with patch(
            MODULE + ".os.fstatvfs",
            return_value=self.filesystem_info(f_frsize=0),
        ):
            result = inspect_capacity(self.root)

        self.assertEqual(
            result.state,
            CapacityState.UNAVAILABLE,
        )

    def test_inconsistent_filesystem_values_rejected(self):
        with patch(
            MODULE + ".os.fstatvfs",
            return_value=self.filesystem_info(f_bavail=500),
        ):
            result = inspect_capacity(self.root)

        self.assertEqual(
            result.state,
            CapacityState.UNAVAILABLE,
        )

    def test_inspection_failure_closes_descriptor(self):
        descriptors = []

        def fail(fd):
            descriptors.append(fd)
            raise OSError("Simulated filesystem error")

        with patch(
            MODULE + ".os.fstatvfs",
            side_effect=fail,
        ):
            result = inspect_capacity(self.root)

        self.assertEqual(
            result.state,
            CapacityState.UNAVAILABLE,
        )

        self.assertEqual(len(descriptors), 1)

        with self.assertRaises(OSError):
            os.fstat(descriptors[0])

    def test_directory_change_before_inspection(self):
        with patch(
            MODULE + "._directory_identity",
            side_effect=[(1, 10), (1, 11)],
        ):
            result = inspect_capacity(self.root)

        self.assertEqual(
            result.state,
            CapacityState.UNAVAILABLE,
        )

    def test_directory_change_during_inspection(self):
        with patch(
            MODULE + "._directory_identity",
            side_effect=[(1, 10), (1, 10), (1, 11)],
        ):
            result = inspect_capacity(self.root)

        self.assertEqual(
            result.state,
            CapacityState.UNAVAILABLE,
        )

    def test_invalid_inspection_thresholds_rejected(self):
        with self.assertRaises(ValueError):
            inspect_capacity(self.root, thresholds="invalid")

    def test_permission_denied(self):
        with patch(
            MODULE + ".os.open",
            side_effect=PermissionError("Access denied"),
        ):
            result = inspect_capacity(self.root)

        self.assertEqual(
            result.state,
            CapacityState.UNAVAILABLE,
        )


if __name__ == "__main__":
    unittest.main()
