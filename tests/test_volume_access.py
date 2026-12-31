"""Tests for descriptor-based verified volume access."""

import os
import tempfile
import unittest

from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from wildlife_station.storage.block_device import (
    BlockDeviceTopology,
    FilesystemIdentity,
)

from wildlife_station.storage.disk_capacity import DiskCapacity

from wildlife_station.storage.mount_info import parse_mount_line

from wildlife_station.storage.volume_guard import (
    VolumeReport,
    VolumeSpec,
    VolumeState,
)

from wildlife_station.storage.volume_access import (
    VolumeAccessError,
    open_verified_volume,
    read_descriptor_mount_id,
)


MODULE = "wildlife_station.storage.volume_access"


class DescriptorMountIdTests(unittest.TestCase):

    def test_extract_mount_id(self):
        with patch(
            MODULE + ".Path.read_text",
            return_value="pos:\t0\nmnt_id:\t25\nino:\t10\n",
        ):
            self.assertEqual(read_descriptor_mount_id(3), 25)

    def test_invalid_descriptor_information(self):
        for text in (
            "",
            "mnt_id: 0",
            "mnt_id: invalid",
            "mnt_id: 1\nmnt_id: 2",
            "mnt_id: -1",
        ):
            with self.subTest(text=text):
                with patch(
                    MODULE + ".Path.read_text",
                    return_value=text,
                ):
                    with self.assertRaises(ValueError):
                        read_descriptor_mount_id(3)

    def test_invalid_descriptor_number(self):
        for fd in (-1, None, "3", True):
            with self.subTest(fd=fd):
                with self.assertRaises(ValueError):
                    read_descriptor_mount_id(fd)

    def test_real_descriptor_mount_id(self):
        with tempfile.TemporaryDirectory() as directory:
            fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)

            try:
                self.assertGreater(
                    read_descriptor_mount_id(fd), 0
                )
            finally:
                os.close(fd)


class VolumeAccessTests(unittest.TestCase):

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)

        self.root = Path(directory.name)

        self.spec = VolumeSpec(
            self.root,
            "test-uuid",
        )

        info = self.root.stat()

        self.device = (
            os.major(info.st_dev),
            os.minor(info.st_dev),
        )

        fd = os.open(
            self.root,
            os.O_RDONLY | os.O_DIRECTORY,
        )

        try:
            mount_id = read_descriptor_mount_id(fd)
        finally:
            os.close(fd)

        self.mount = parse_mount_line(
            f"{mount_id} 1 "
            f"{self.device[0]}:{self.device[1]} "
            f"/ {self.root} rw - ext4 /dev/test rw"
        )

        self.identity = FilesystemIdentity(
            filesystem_uuid="test-uuid",
            device_path=Path("/dev/test"),
            topology=BlockDeviceTopology(
                device=self.device,
                disk_device=(8, 0),
                kernel_name="test1",
                disk_name="test",
            ),
        )

        self.capacity = DiskCapacity(
            device_id=info.st_dev,
            total_bytes=1000,
            free_bytes=800,
            available_bytes=700,
            read_only=False,
        )

        self.report = VolumeReport(
            state=VolumeState.READY,
            reason="Verified test volume",
            mount=self.mount,
            identity=self.identity,
            capacity=self.capacity,
        )

        patcher = patch(
            MODULE + ".inspect_volume",
            return_value=self.report,
        )

        self.inspector = patcher.start()
        self.addCleanup(patcher.stop)

    def test_verified_volume_handle(self):

        with open_verified_volume(self.spec) as handle:
            fd = handle.fileno()

            self.assertEqual(
                read_descriptor_mount_id(fd),
                self.mount.mount_id,
            )

            self.assertEqual(
                self.inspector.call_count,
                2,
            )

        with self.assertRaises(VolumeAccessError):
            handle.fileno()

        with self.assertRaises(OSError):
            os.fstat(fd)

    def test_missing_mount_rejected_before_opening(self):
        self.inspector.return_value = VolumeReport(
            VolumeState.NOT_MOUNTED,
            "Missing SSD",
        )

        with patch(MODULE + ".os.open") as opener:

            with self.assertRaises(VolumeAccessError):
                with open_verified_volume(self.spec):
                    self.fail("Unexpected volume access")

            opener.assert_not_called()

    def test_critical_volume_rejected(self):
        self.inspector.return_value = replace(
            self.report,
            state=VolumeState.CRITICAL,
        )

        with self.assertRaises(VolumeAccessError):
            with open_verified_volume(self.spec):
                self.fail("Unexpected volume access")

    def test_warning_volume_with_sufficient_reserve(self):
        self.inspector.return_value = replace(
            self.report,
            state=VolumeState.WARNING,
            capacity=replace(
                self.capacity,
                available_bytes=100,
            ),
        )

        with open_verified_volume(
            self.spec, required_bytes=40
        ) as handle:

            self.assertEqual(
                handle.report.state,
                VolumeState.WARNING,
            )

    def test_operation_reaching_critical_threshold_rejected(self):
        with self.assertRaises(VolumeAccessError):
            with open_verified_volume(
                self.spec,
                required_bytes=650,
            ):
                self.fail("Critical reserve would be reached")

    def test_incomplete_report_rejected(self):
        self.inspector.return_value = replace(
            self.report,
            capacity=None,
        )

        with self.assertRaises(VolumeAccessError):
            with open_verified_volume(self.spec):
                self.fail("Incomplete report accepted")

    def test_read_only_capacity_rejected(self):
        self.inspector.return_value = replace(
            self.report,
            capacity=replace(
                self.capacity,
                read_only=True,
            ),
        )

        with self.assertRaises(VolumeAccessError):
            with open_verified_volume(self.spec):
                self.fail("Read-only volume accepted")

    def test_invalid_required_capacity(self):
        for required in (-1, 1.5, True):
            with self.subTest(required=required):
                with self.assertRaises(ValueError):
                    with open_verified_volume(
                        self.spec,
                        required_bytes=required,
                    ):
                        self.fail("Invalid capacity accepted")

    def test_directory_open_failure(self):
        with patch(
            MODULE + ".os.open",
            side_effect=PermissionError("Access denied"),
        ):
            with self.assertRaises(VolumeAccessError):
                with open_verified_volume(self.spec):
                    self.fail("Unavailable directory accepted")

    def test_wrong_descriptor_device_rejected(self):
        self.inspector.return_value = replace(
            self.report,
            mount=replace(
                self.mount,
                major=self.mount.major + 1,
            ),
        )

        with self.assertRaises(VolumeAccessError):
            with open_verified_volume(self.spec):
                self.fail("Wrong device accepted")

    def test_wrong_descriptor_mount_rejected(self):
        self.inspector.return_value = replace(
            self.report,
            mount=replace(
                self.mount,
                mount_id=self.mount.mount_id + 1,
            ),
        )

        with self.assertRaises(VolumeAccessError):
            with open_verified_volume(self.spec):
                self.fail("Wrong mount accepted")

    def test_directory_identity_mismatch_rejected(self):
        from types import SimpleNamespace

        info = self.root.stat()

        changed = SimpleNamespace(
            st_mode=info.st_mode,
            st_dev=info.st_dev,
            st_ino=info.st_ino + 1,
        )

        with patch(
            MODULE + ".Path.lstat",
            return_value=changed,
        ):
            with self.assertRaises(VolumeAccessError):
                with open_verified_volume(self.spec):
                    self.fail("Changed directory accepted")

    def test_mount_change_after_opening(self):
        self.inspector.side_effect = [
            self.report,
            replace(
                self.report,
                mount=replace(
                    self.mount,
                    mount_id=self.mount.mount_id + 1,
                ),
            ),
        ]

        with self.assertRaises(VolumeAccessError):
            with open_verified_volume(self.spec):
                self.fail("Changed mount accepted")

    def test_uuid_change_after_opening(self):
        self.inspector.side_effect = [
            self.report,
            replace(
                self.report,
                identity=replace(
                    self.identity,
                    device_path=Path("/dev/other"),
                ),
            ),
        ]

        with self.assertRaises(VolumeAccessError):
            with open_verified_volume(self.spec):
                self.fail("Changed identity accepted")

    def test_mount_disappears_after_opening(self):
        self.inspector.side_effect = [
            self.report,
            VolumeReport(
                VolumeState.NOT_MOUNTED,
                "Removed volume",
            ),
        ]

        with self.assertRaises(VolumeAccessError):
            with open_verified_volume(self.spec):
                self.fail("Removed volume accepted")

    def test_later_revalidation_rejects_missing_volume(self):

        with open_verified_volume(self.spec) as handle:

            self.inspector.return_value = VolumeReport(
                VolumeState.NOT_MOUNTED,
                "Removed volume",
            )

            with self.assertRaises(VolumeAccessError):
                handle.revalidate()

    def test_exception_inside_context_closes_descriptor(self):

        with self.assertRaises(RuntimeError):

            with open_verified_volume(self.spec) as handle:
                fd = handle.fileno()
                raise RuntimeError("Simulated operation failure")

        with self.assertRaises(OSError):
            os.fstat(fd)

    def test_close_is_idempotent(self):

        with open_verified_volume(self.spec) as handle:
            handle.close()
            handle.close()

            with self.assertRaises(VolumeAccessError):
                handle.fileno()

    def test_descriptor_information_failure_closes_handle(self):

        with patch(
            MODULE + ".read_descriptor_mount_id",
            side_effect=ValueError("Invalid descriptor information"),
        ):

            with self.assertRaises(VolumeAccessError):
                with open_verified_volume(self.spec):
                    self.fail("Unverified descriptor accepted")

    def test_capacity_change_after_opening(self):
        self.inspector.side_effect = [
            self.report,
            replace(
                self.report,
                capacity=replace(
                    self.capacity,
                    available_bytes=100,
                ),
            ),
        ]

        with self.assertRaises(VolumeAccessError):
            with open_verified_volume(
                self.spec,
                required_bytes=100,
            ):
                self.fail("Insufficient capacity accepted")

    def test_invalid_volume_specification(self):
        with self.assertRaises(ValueError):
            with open_verified_volume(None):
                self.fail("Invalid specification accepted")

    def test_sufficient_planned_capacity_accepted(self):
        with open_verified_volume(
            self.spec,
            required_bytes=600,
        ) as handle:

            self.assertGreaterEqual(
                handle.fileno(),
                0,
            )


if __name__ == "__main__":
    unittest.main()
