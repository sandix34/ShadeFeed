"""Tests for conservative storage volume verification."""

import os
import unittest

from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from wildlife_station.storage.block_device import (
    BlockDeviceTopology,
    FilesystemIdentity,
)

from wildlife_station.storage.disk_capacity import (
    CapacityReport,
    CapacityState,
    DiskCapacity,
)

from wildlife_station.storage.mount_info import (
    parse_mount_line,
)

from wildlife_station.storage.volume_guard import (
    VolumeSpec,
    VolumeState,
    inspect_volume,
)


MODULE = "wildlife_station.storage.volume_guard"


class VolumeGuardTests(unittest.TestCase):

    def setUp(self):

        self.spec = VolumeSpec(
            mount_point=Path("/mnt/shadefeed"),
            filesystem_uuid="test-ssd-uuid",
        )

        self.mount = parse_mount_line(
            "40 25 8:1 / /mnt/shadefeed rw "
            "- ext4 /dev/sda1 rw"
        )

        self.identity = FilesystemIdentity(
            filesystem_uuid=self.spec.filesystem_uuid,
            device_path=Path("/dev/sda1"),
            topology=BlockDeviceTopology(
                device=(8, 1),
                disk_device=(8, 0),
                kernel_name="sda1",
                disk_name="sda",
            ),
        )

        self.system = BlockDeviceTopology(
            device=(179, 2),
            disk_device=(179, 0),
            kernel_name="mmcblk0p2",
            disk_name="mmcblk0",
        )

        self.device_id = os.makedev(8, 1)

        self.capacity = DiskCapacity(
            device_id=self.device_id,
            total_bytes=1000,
            free_bytes=800,
            available_bytes=700,
            read_only=False,
        )

        self.mount_reader = self.mock_function(
            "read_mount_info",
            (self.mount,),
        )

        self.uuid_reader = self.mock_function(
            "resolve_filesystem_uuid",
            self.identity,
        )

        self.directory_reader = self.mock_function(
            "_directory_snapshot",
            (self.device_id, 10),
        )

        self.system_reader = self.mock_function(
            "_system_topology",
            self.system,
        )

        self.capacity_reader = self.mock_function(
            "inspect_capacity",
            CapacityReport(
                path=self.spec.mount_point,
                state=CapacityState.NORMAL,
                capacity=self.capacity,
                reason="Test capacity",
            ),
        )

    def mock_function(self, name, return_value):
        patcher = patch(
            MODULE + "." + name,
            return_value=return_value,
        )

        mock = patcher.start()
        self.addCleanup(patcher.stop)

        return mock

    def inspect(self):
        return inspect_volume(self.spec)

    def test_valid_volume_is_ready(self):
        result = self.inspect()

        self.assertEqual(result.state, VolumeState.READY)
        self.assertEqual(result.identity, self.identity)
        self.assertEqual(result.capacity, self.capacity)
        self.assertEqual(self.mount_reader.call_count, 2)
        self.assertEqual(self.uuid_reader.call_count, 2)

    def test_missing_mount_rejected_before_capacity_check(self):
        self.mount_reader.return_value = ()

        self.assertEqual(
            self.inspect().state,
            VolumeState.NOT_MOUNTED,
        )

        self.uuid_reader.assert_not_called()
        self.capacity_reader.assert_not_called()

    def test_wrong_filesystem_rejected(self):
        self.mount_reader.return_value = (
            replace(self.mount, filesystem_type="vfat"),
        )

        self.assertEqual(
            self.inspect().state,
            VolumeState.WRONG_FILESYSTEM,
        )

    def test_unexpected_mount_root_rejected(self):
        self.mount_reader.return_value = (
            replace(self.mount, root="/subdirectory"),
        )

        self.assertEqual(
            self.inspect().state,
            VolumeState.WRONG_FILESYSTEM,
        )

    def test_missing_uuid_rejected(self):
        self.uuid_reader.side_effect = FileNotFoundError()

        self.assertEqual(
            self.inspect().state,
            VolumeState.UUID_UNAVAILABLE,
        )

    def test_invalid_uuid_resolution_rejected(self):
        self.uuid_reader.side_effect = ValueError(
            "Invalid UUID target"
        )

        self.assertEqual(
            self.inspect().state,
            VolumeState.UUID_UNAVAILABLE,
        )

    def test_uuid_device_mismatch(self):
        self.uuid_reader.return_value = replace(
            self.identity,
            topology=replace(
                self.identity.topology,
                device=(8, 2),
            ),
        )

        self.assertEqual(
            self.inspect().state,
            VolumeState.WRONG_DEVICE,
        )

    def test_directory_device_mismatch(self):
        self.directory_reader.return_value = (
            os.makedev(179, 2),
            10,
        )

        self.assertEqual(
            self.inspect().state,
            VolumeState.WRONG_DEVICE,
        )

    def test_other_partition_on_system_disk_rejected(self):

        self.mount_reader.return_value = (
            replace(
                self.mount,
                major=179,
                minor=1,
            ),
        )

        self.uuid_reader.return_value = replace(
            self.identity,
            topology=BlockDeviceTopology(
                device=(179, 1),
                disk_device=(179, 0),
                kernel_name="mmcblk0p1",
                disk_name="mmcblk0",
            ),
        )

        self.directory_reader.return_value = (
            os.makedev(179, 1), 10
        )

        self.assertEqual(
            self.inspect().state,
            VolumeState.SYSTEM_DISK,
        )

        self.capacity_reader.assert_not_called()

    def test_capacity_unavailable(self):
        self.capacity_reader.return_value = CapacityReport(
            path=self.spec.mount_point,
            state=CapacityState.UNAVAILABLE,
            capacity=None,
            reason="Simulated failure",
        )

        self.assertEqual(
            self.inspect().state,
            VolumeState.UNAVAILABLE,
        )

    def test_capacity_device_mismatch(self):
        self.capacity_reader.return_value = CapacityReport(
            path=self.spec.mount_point,
            state=CapacityState.NORMAL,
            capacity=replace(
                self.capacity,
                device_id=os.makedev(179, 2),
            ),
            reason="Wrong device",
        )

        self.assertEqual(
            self.inspect().state,
            VolumeState.CHANGED,
        )

    def test_mount_changed_during_inspection(self):
        self.mount_reader.side_effect = [
            (self.mount,),
            (replace(self.mount, mount_id=41),),
        ]

        self.assertEqual(
            self.inspect().state,
            VolumeState.CHANGED,
        )

    def test_mount_disappeared_during_inspection(self):
        self.mount_reader.side_effect = [
            (self.mount,),
            (),
        ]

        self.assertEqual(
            self.inspect().state,
            VolumeState.CHANGED,
        )

    def test_uuid_changed_during_inspection(self):
        self.uuid_reader.side_effect = [
            self.identity,
            replace(
                self.identity,
                device_path=Path("/dev/sdb1"),
            ),
        ]

        self.assertEqual(
            self.inspect().state,
            VolumeState.CHANGED,
        )

    def test_directory_changed_during_inspection(self):
        self.directory_reader.side_effect = [
            (self.device_id, 10),
            (self.device_id, 11),
        ]

        self.assertEqual(
            self.inspect().state,
            VolumeState.CHANGED,
        )

    def test_system_disk_changed_during_inspection(self):
        self.system_reader.side_effect = [
            self.system,
            replace(self.system, device=(179, 3)),
        ]

        self.assertEqual(
            self.inspect().state,
            VolumeState.CHANGED,
        )

    def test_read_only_mount_detected(self):
        self.mount_reader.return_value = (
            replace(
                self.mount,
                mount_options=frozenset({"ro"}),
            ),
        )

        self.assertEqual(
            self.inspect().state,
            VolumeState.READ_ONLY,
        )

    def test_read_only_capacity_detected(self):
        self.capacity_reader.return_value = CapacityReport(
            path=self.spec.mount_point,
            state=CapacityState.READ_ONLY,
            capacity=replace(self.capacity, read_only=True),
            reason="Read only",
        )

        self.assertEqual(
            self.inspect().state,
            VolumeState.READ_ONLY,
        )

    def test_warning_capacity_reported(self):
        self.capacity_reader.return_value = CapacityReport(
            path=self.spec.mount_point,
            state=CapacityState.WARNING,
            capacity=replace(
                self.capacity,
                available_bytes=100,
            ),
            reason="Warning",
        )

        self.assertEqual(
            self.inspect().state,
            VolumeState.WARNING,
        )

    def test_critical_capacity_reported(self):
        self.capacity_reader.return_value = CapacityReport(
            path=self.spec.mount_point,
            state=CapacityState.CRITICAL,
            capacity=replace(
                self.capacity,
                available_bytes=10,
            ),
            reason="Critical",
        )

        self.assertEqual(
            self.inspect().state,
            VolumeState.CRITICAL,
        )

    def test_ambiguous_mount_rejected(self):
        self.mount_reader.return_value = (
            self.mount,
            replace(self.mount, mount_id=41),
        )

        self.assertEqual(
            self.inspect().state,
            VolumeState.UNAVAILABLE,
        )

    def test_symbolic_link_path_rejected(self):
        self.directory_reader.side_effect = ValueError(
            "Volume path contains a symbolic link"
        )

        self.assertEqual(
            self.inspect().state,
            VolumeState.UNAVAILABLE,
        )

    def test_system_topology_unavailable(self):
        self.system_reader.side_effect = FileNotFoundError()

        self.assertEqual(
            self.inspect().state,
            VolumeState.UNAVAILABLE,
        )

    def test_invalid_mount_point_configuration(self):
        for path in ("/", "relative", "/mnt/../storage"):
            with self.subTest(path=path):
                with self.assertRaises(ValueError):
                    VolumeSpec(path, "test-uuid")

    def test_invalid_uuid_configuration(self):
        for uuid in ("", "../escape", "/absolute"):
            with self.subTest(uuid=uuid):
                with self.assertRaises(ValueError):
                    VolumeSpec("/mnt/shadefeed", uuid)

    def test_invalid_configuration_values(self):
        for changes in (
            {"filesystem_type": ""},
            {"thresholds": None},
        ):
            with self.subTest(changes=changes):
                with self.assertRaises(ValueError):
                    replace(self.spec, **changes)

    def test_missing_specification_rejected(self):
        with self.assertRaises(ValueError):
            inspect_volume(None)

    def test_unexpected_capacity_state_rejected(self):
        self.capacity_reader.return_value = CapacityReport(
            path=self.spec.mount_point,
            state="INVALID",
            capacity=self.capacity,
            reason="Unexpected state",
        )

        self.assertEqual(
            self.inspect().state,
            VolumeState.UNAVAILABLE,
        )


if __name__ == "__main__":
    unittest.main()
