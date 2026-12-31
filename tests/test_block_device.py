"""Tests for filesystem UUID and block device identification."""

import os
import stat
import tempfile
import unittest

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from wildlife_station.storage.block_device import (
    _block_node_device,
    read_block_topology,
    resolve_filesystem_uuid,
)


MODULE = "wildlife_station.storage.block_device"


class BlockDeviceTests(unittest.TestCase):

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)

        self.root = Path(directory.name)

        self.sysfs = self.root / "sysfs"
        self.sysfs.mkdir()

        self.devices = self.root / "devices"
        self.devices.mkdir()

        self.uuid_directory = self.root / "by-uuid"
        self.uuid_directory.mkdir()

        self.create_disk("mmcblk0", (179, 0))

        self.partition = self.create_partition(
            "mmcblk0", "mmcblk0p2", (179, 2), 2
        )

        self.create_partition(
            "mmcblk0", "mmcblk0p1", (179, 1), 1
        )

        self.create_disk("sda", (8, 0))

        self.create_partition(
            "sda", "sda1", (8, 1), 1
        )

        self.device_path = self.root / "mmcblk0p2"
        self.device_path.touch()

        self.uuid = "12345678-abcd-1234-abcd-123456789abc"
        self.uuid_entry = self.uuid_directory / self.uuid

        self.uuid_entry.symlink_to(self.device_path)

    def expose_device(self, path, device):
        major, minor = device

        (path / "dev").write_text(f"{major}:{minor}\n")

        (self.sysfs / f"{major}:{minor}").symlink_to(
            path,
            target_is_directory=True,
        )

    def create_disk(self, name, device):
        path = self.devices / name
        path.mkdir()
        self.expose_device(path, device)
        return path

    def create_partition(self, disk, name, device, number):
        path = self.devices / disk / name
        path.mkdir()

        self.expose_device(path, device)

        (path / "partition").write_text(str(number))
        return path

    def topology(self, device):
        return read_block_topology(
            device,
            sysfs_root=self.sysfs,
        )

    def resolve(self, filesystem_uuid=None):
        return resolve_filesystem_uuid(
            self.uuid if filesystem_uuid is None
            else filesystem_uuid,
            uuid_directory=self.uuid_directory,
            sysfs_root=self.sysfs,
        )

    def test_partition_topology(self):
        result = self.topology((179, 2))

        self.assertEqual(result.device, (179, 2))
        self.assertEqual(result.disk_device, (179, 0))
        self.assertEqual(result.kernel_name, "mmcblk0p2")
        self.assertEqual(result.disk_name, "mmcblk0")

    def test_whole_disk_topology(self):
        result = self.topology((179, 0))

        self.assertEqual(result.device, result.disk_device)

    def test_partitions_share_parent_disk(self):
        first = self.topology((179, 1))
        second = self.topology((179, 2))

        self.assertEqual(
            first.disk_device,
            second.disk_device,
        )

    def test_separate_disk_detected(self):
        first = self.topology((179, 2))
        second = self.topology((8, 1))

        self.assertNotEqual(
            first.disk_device,
            second.disk_device,
        )

    def test_missing_device_rejected(self):
        with self.assertRaises(FileNotFoundError):
            self.topology((99, 99))

    def test_invalid_device_identity_rejected(self):
        for device in (
            None, (1,), (-1, 0), ("1", 0), (True, 1)
        ):
            with self.subTest(device=device):
                with self.assertRaises(ValueError):
                    self.topology(device)

    def test_invalid_sysfs_device_number(self):
        (self.partition / "dev").write_text("invalid")

        with self.assertRaises(ValueError):
            self.topology((179, 2))

    def test_sysfs_identity_mismatch(self):
        (self.partition / "dev").write_text("8:1")

        with self.assertRaises(ValueError):
            self.topology((179, 2))

    def test_invalid_partition_number(self):
        (self.partition / "partition").write_text("0")

        with self.assertRaises(ValueError):
            self.topology((179, 2))

    def test_missing_parent_device_number(self):
        (self.partition.parent / "dev").unlink()

        with self.assertRaises(FileNotFoundError):
            self.topology((179, 2))

    def test_invalid_parent_device_identity(self):
        (self.partition.parent / "dev").write_text("179:2")

        with self.assertRaises(ValueError):
            self.topology((179, 2))

    def test_valid_uuid_resolution(self):
        with patch(
            MODULE + "._block_node_device",
            return_value=(179, 2),
        ):
            result = self.resolve()

        self.assertEqual(result.filesystem_uuid, self.uuid)
        self.assertEqual(result.device_path, self.device_path)
        self.assertEqual(result.topology.device, (179, 2))
        self.assertEqual(
            result.topology.disk_device, (179, 0)
        )

    def test_invalid_uuid_rejected(self):
        for value in ("", "../escape", "/absolute", "a\x00b"):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    self.resolve(value)

    def test_missing_uuid_rejected(self):
        with self.assertRaises(FileNotFoundError):
            self.resolve("missing-uuid")

    def test_regular_uuid_entry_rejected(self):
        self.uuid_entry.unlink()
        self.uuid_entry.touch()

        with self.assertRaises(ValueError):
            self.resolve()

    def test_broken_uuid_symlink_rejected(self):
        self.device_path.unlink()

        with self.assertRaises(FileNotFoundError):
            self.resolve()

    def test_uuid_target_must_be_block_device(self):
        with self.assertRaises(ValueError):
            self.resolve()

    def test_uuid_device_change_rejected(self):
        with patch(
            MODULE + "._block_node_device",
            side_effect=[(179, 2), (8, 1)],
        ):
            with self.assertRaises(ValueError):
                self.resolve()

    def test_uuid_symlink_change_rejected(self):

        old_topology = self.topology((179, 2))

        another = self.root / "another-device"
        another.touch()

        def change_link(*args, **kwargs):
            self.uuid_entry.unlink()
            self.uuid_entry.symlink_to(another)
            return old_topology

        with patch(
            MODULE + "._block_node_device",
            return_value=(179, 2),
        ), patch(
            MODULE + ".read_block_topology",
            side_effect=change_link,
        ):
            with self.assertRaises(ValueError):
                self.resolve()

    def test_block_node_device_number(self):
        info = SimpleNamespace(
            st_mode=stat.S_IFBLK,
            st_rdev=os.makedev(8, 1),
        )

        with patch(
            MODULE + ".Path.stat",
            return_value=info,
        ):
            device = _block_node_device(self.device_path)

        self.assertEqual(device, (8, 1))

    def test_sysfs_target_must_be_directory(self):
        link = self.sysfs / "179:2"

        link.unlink()
        link.symlink_to(self.device_path)

        with self.assertRaises(ValueError):
            self.topology((179, 2))


if __name__ == "__main__":
    unittest.main()
