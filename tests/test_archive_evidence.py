"""Tests for read-only physical archive evidence inspection."""

import hashlib
import os
import tempfile
import unittest

from dataclasses import replace
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from wildlife_station.ingestion.file_snapshot import inspect_file

from wildlife_station.storage.archive_journal import ArchivePlan
from wildlife_station.storage.archive_evidence import (
    EvidenceState,
    inspect_archive_evidence,
)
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
from wildlife_station.storage.verified_copy import _hash_descriptor


MODULE = "wildlife_station.storage.archive_evidence"
ACCESS = "wildlife_station.storage.volume_access"


class ArchiveEvidenceTests(unittest.TestCase):

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)

        self.root = Path(directory.name)

        self.destination = self.root / "archive"
        self.destination.mkdir()

        self.source = self.root / "original.mp4"
        self.data = b"ShadeFeed synthetic archive evidence"
        self.source.write_bytes(self.data)

        self.digest = hashlib.sha256(
            self.data
        ).hexdigest()

        self.plan = ArchivePlan(
            operation_id=str(uuid4()),
            source_location_id=1,
            recording_id="recording-1",
            source_volume_id="incoming",
            source_relative_path="original.mp4",
            source_snapshot=inspect_file(self.source),
            destination_volume_id="archive",
            destination_filename="video.mp4",
            expected_sha256=self.digest,
            expected_size_bytes=len(self.data),
        )

        self.temporary = (
            self.destination / self.plan.temporary_name
        )

        self.final = (
            self.destination / self.plan.destination_filename
        )

        info = self.destination.stat()

        device = (
            os.major(info.st_dev),
            os.minor(info.st_dev),
        )

        fd = os.open(
            self.destination,
            os.O_RDONLY | os.O_DIRECTORY,
        )

        try:
            mount_id = read_descriptor_mount_id(fd)
        finally:
            os.close(fd)

        self.spec = VolumeSpec(
            self.destination, "test-uuid"
        )

        mount = parse_mount_line(
            f"{mount_id} 1 {device[0]}:{device[1]} "
            f"/ {self.destination} rw "
            "- ext4 /dev/test rw"
        )

        identity = FilesystemIdentity(
            filesystem_uuid="test-uuid",
            device_path=Path("/dev/test"),
            topology=BlockDeviceTopology(
                device=device,
                disk_device=(8, 0),
                kernel_name="test1",
                disk_name="test",
            ),
        )

        capacity = DiskCapacity(
            device_id=info.st_dev,
            total_bytes=1000000,
            free_bytes=900000,
            available_bytes=800000,
            read_only=False,
        )

        self.report = VolumeReport(
            state=VolumeState.READY,
            reason="Synthetic verified volume",
            mount=mount,
            identity=identity,
            capacity=capacity,
        )

        patcher = patch(
            ACCESS + ".inspect_volume",
            return_value=self.report,
        )

        self.inspector = patcher.start()
        self.addCleanup(patcher.stop)

    def inspect(self):
        with open_verified_volume(self.spec) as handle:
            return inspect_archive_evidence(
                handle, self.plan
            )

    def test_both_files_missing(self):
        result = self.inspect()

        self.assertEqual(
            result.temporary.state, EvidenceState.MISSING
        )
        self.assertEqual(
            result.final.state, EvidenceState.MISSING
        )
        self.assertFalse(result.same_inode)

    def test_valid_temporary_file(self):
        self.temporary.write_bytes(self.data)

        result = self.inspect()

        self.assertEqual(
            result.temporary.state, EvidenceState.VERIFIED
        )
        self.assertEqual(
            result.temporary.sha256, self.digest
        )
        self.assertEqual(
            result.temporary.snapshot,
            inspect_file(self.temporary),
        )

    def test_valid_final_file(self):
        self.final.write_bytes(self.data)

        result = self.inspect()

        self.assertEqual(
            result.final.state, EvidenceState.VERIFIED
        )
        self.assertEqual(
            result.temporary.state, EvidenceState.MISSING
        )

    def test_verified_hard_link_pair(self):
        self.temporary.write_bytes(self.data)
        os.link(self.temporary, self.final)

        result = self.inspect()

        self.assertTrue(result.same_inode)
        self.assertEqual(
            result.temporary.link_count, 2
        )

    def test_independent_identical_files(self):
        self.temporary.write_bytes(self.data)
        self.final.write_bytes(self.data)

        result = self.inspect()

        self.assertEqual(
            result.temporary.state, EvidenceState.VERIFIED
        )
        self.assertEqual(
            result.final.state, EvidenceState.VERIFIED
        )
        self.assertFalse(result.same_inode)

    def test_unexpected_third_hard_link(self):
        self.temporary.write_bytes(self.data)
        os.link(self.temporary, self.final)
        os.link(
            self.temporary,
            self.destination / "extra.mp4",
        )

        result = self.inspect()

        self.assertEqual(result.temporary.link_count, 3)
        self.assertFalse(result.same_inode)

    def test_truncated_file(self):
        self.temporary.write_bytes(self.data[:-1])

        result = self.inspect()

        self.assertEqual(
            result.temporary.state,
            EvidenceState.SIZE_MISMATCH,
        )

    def test_oversized_file(self):
        self.temporary.write_bytes(self.data + b"x")

        result = self.inspect()

        self.assertEqual(
            result.temporary.state,
            EvidenceState.SIZE_MISMATCH,
        )

    def test_empty_file(self):
        self.temporary.touch()

        result = self.inspect()

        self.assertEqual(
            result.temporary.state,
            EvidenceState.SIZE_MISMATCH,
        )

    def test_size_mismatch_skips_hashing(self):
        self.temporary.write_bytes(b"x")

        with patch(MODULE + "._hash_descriptor") as hashing:
            self.inspect()

        hashing.assert_not_called()

    def test_same_size_corrupted_content(self):
        self.temporary.write_bytes(
            b"x" * len(self.data)
        )

        result = self.inspect()

        self.assertEqual(
            result.temporary.state,
            EvidenceState.HASH_MISMATCH,
        )
        self.assertNotEqual(
            result.temporary.sha256, self.digest
        )

    def test_symbolic_link_rejected(self):
        self.temporary.symlink_to(self.source)

        result = self.inspect()

        self.assertEqual(
            result.temporary.state, EvidenceState.UNSAFE
        )
        self.assertTrue(self.temporary.is_symlink())

    def test_dangling_symbolic_link_rejected(self):
        self.temporary.symlink_to(
            self.root / "nonexistent"
        )

        result = self.inspect()

        self.assertEqual(
            result.temporary.state, EvidenceState.UNSAFE
        )

    def test_directory_rejected(self):
        self.temporary.mkdir()

        result = self.inspect()

        self.assertEqual(
            result.temporary.state, EvidenceState.UNSAFE
        )

    def test_fifo_rejected(self):
        os.mkfifo(self.temporary)

        result = self.inspect()

        self.assertEqual(
            result.temporary.state, EvidenceState.UNSAFE
        )

    def test_unexpected_mount_rejected(self):
        self.temporary.write_bytes(self.data)

        with patch(
            MODULE + ".read_descriptor_mount_id",
            return_value=self.report.mount.mount_id + 1,
        ):
            result = self.inspect()

        self.assertEqual(
            result.temporary.state, EvidenceState.UNSAFE
        )

    def test_file_disappears_during_hashing(self):
        self.temporary.write_bytes(self.data)

        def remove_file(fd, size):
            digest = _hash_descriptor(fd, size)
            self.temporary.unlink()
            return digest

        with patch(
            MODULE + "._hash_descriptor",
            side_effect=remove_file,
        ):
            result = self.inspect()

        self.assertEqual(
            result.temporary.state, EvidenceState.CHANGED
        )

    def test_file_changes_during_hashing(self):
        self.temporary.write_bytes(self.data)

        def change_file(fd, size):
            digest = _hash_descriptor(fd, size)

            with self.temporary.open("ab") as file:
                file.write(b"x")

            return digest

        with patch(
            MODULE + "._hash_descriptor",
            side_effect=change_file,
        ):
            result = self.inspect()

        self.assertEqual(
            result.temporary.state, EvidenceState.CHANGED
        )

    def test_missing_file_appears_during_inspection(self):
        self.final.write_bytes(self.data)

        def create_temporary(fd, size):
            digest = _hash_descriptor(fd, size)
            self.temporary.write_bytes(self.data)
            return digest

        with patch(
            MODULE + "._hash_descriptor",
            side_effect=create_temporary,
        ):
            result = self.inspect()

        self.assertEqual(
            result.temporary.state, EvidenceState.CHANGED
        )

    def test_temporary_replaced_after_inspection(self):
        self.temporary.write_bytes(self.data)
        self.final.write_bytes(self.data)

        calls = 0

        def replace_temporary(fd, size):
            nonlocal calls
            calls += 1

            digest = _hash_descriptor(fd, size)

            if calls == 2:
                self.temporary.rename(
                    self.destination / "previous.part"
                )
                self.temporary.write_bytes(self.data)

            return digest

        with patch(
            MODULE + "._hash_descriptor",
            side_effect=replace_temporary,
        ):
            result = self.inspect()

        self.assertEqual(
            result.temporary.state, EvidenceState.CHANGED
        )

    def test_hash_read_failure(self):
        self.temporary.write_bytes(self.data)

        with patch(
            MODULE + "._hash_descriptor",
            side_effect=OSError("Simulated read failure"),
        ):
            result = self.inspect()

        self.assertEqual(
            result.temporary.state,
            EvidenceState.UNAVAILABLE,
        )

    def test_file_open_failure(self):
        self.temporary.write_bytes(self.data)

        original_open = os.open

        def failing_open(path, flags, *args, **kwargs):

            if path == self.plan.temporary_name:
                raise PermissionError("Simulated denial")

            return original_open(
                path, flags, *args, **kwargs
            )

        with open_verified_volume(self.spec) as handle:

            with patch(
                MODULE + ".os.open",
                side_effect=failing_open,
            ):
                result = inspect_archive_evidence(
                    handle, self.plan
                )

        self.assertEqual(
            result.temporary.state,
            EvidenceState.UNAVAILABLE,
        )

    def test_volume_unavailable_before_inspection(self):
        with open_verified_volume(self.spec) as handle:

            self.inspector.return_value = VolumeReport(
                VolumeState.NOT_MOUNTED,
                "Removed volume",
            )

            with self.assertRaises(VolumeAccessError):
                inspect_archive_evidence(
                    handle, self.plan
                )

    def test_volume_removed_during_inspection(self):
        self.temporary.write_bytes(self.data)

        def remove_volume(fd, size):
            digest = _hash_descriptor(fd, size)

            self.inspector.return_value = VolumeReport(
                VolumeState.NOT_MOUNTED,
                "Removed volume",
            )

            return digest

        with patch(
            MODULE + "._hash_descriptor",
            side_effect=remove_volume,
        ):
            with self.assertRaises(VolumeAccessError):
                self.inspect()

    def test_protected_handle_required(self):
        with self.assertRaises(ValueError):
            inspect_archive_evidence(None, self.plan)

    def test_archive_plan_required(self):
        with open_verified_volume(self.spec) as handle:

            with self.assertRaises(ValueError):
                inspect_archive_evidence(handle, None)

    def test_invalid_operation_identifier(self):
        invalid = replace(
            self.plan, operation_id="invalid"
        )

        with open_verified_volume(self.spec) as handle:

            with self.assertRaises(ValueError):
                inspect_archive_evidence(handle, invalid)

    def test_unsafe_destination_names(self):
        with open_verified_volume(self.spec) as handle:

            for name in (
                "../outside.mp4",
                "/outside.mp4",
                ".hidden.mp4",
                "video.txt",
            ):
                with self.subTest(name=name):

                    invalid = replace(
                        self.plan,
                        destination_filename=name,
                    )

                    with self.assertRaises(ValueError):
                        inspect_archive_evidence(
                            handle, invalid
                        )

    def test_invalid_expected_content_identity(self):
        with open_verified_volume(self.spec) as handle:

            for invalid in (
                replace(
                    self.plan, expected_sha256="wrong"
                ),
                replace(
                    self.plan, expected_size_bytes=0
                ),
            ):
                with self.subTest(plan=invalid):

                    with self.assertRaises(ValueError):
                        inspect_archive_evidence(
                            handle, invalid
                        )

    def test_read_only_file_preservation(self):
        self.temporary.write_bytes(self.data)
        os.link(self.temporary, self.final)

        paths = (
            self.source,
            self.temporary,
            self.final,
        )

        before = {
            path: inspect_file(path)
            for path in paths
        }

        result = self.inspect()

        self.assertTrue(result.same_inode)

        after = {
            path: inspect_file(path)
            for path in paths
        }

        self.assertEqual(before, after)

        for path in paths:
            self.assertEqual(path.read_bytes(), self.data)

    def test_no_descriptor_leak(self):
        self.temporary.write_bytes(self.data)
        os.link(self.temporary, self.final)

        descriptor_path = Path("/proc/self/fd")

        before = len(list(descriptor_path.iterdir()))

        for _ in range(10):
            self.inspect()

        after = len(list(descriptor_path.iterdir()))

        self.assertEqual(before, after)

    def test_closed_handle_rejected(self):
        with open_verified_volume(self.spec) as handle:
            pass

        with self.assertRaises(VolumeAccessError):
            inspect_archive_evidence(
                handle, self.plan
            )


if __name__ == "__main__":
    unittest.main()