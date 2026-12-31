"""Tests for verified temporary recording copies."""

import hashlib
import os
import tempfile
import unittest

from dataclasses import replace
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from wildlife_station.ingestion.file_snapshot import (
    FileChangedError,
    inspect_file,
)

from wildlife_station.storage.block_device import (
    BlockDeviceTopology,
    FilesystemIdentity,
)

from wildlife_station.storage.content_identity import (
    ContentIdentity,
    CHUNK_SIZE,
    calculate_content_identity,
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

from wildlife_station.storage.verified_copy import (
    CopyVerificationError,
    stage_recording_copy,
    _hash_descriptor,
)


MODULE = "wildlife_station.storage.verified_copy"
ACCESS = "wildlife_station.storage.volume_access"


class VerifiedCopyTests(unittest.TestCase):

    def setUp(self):

        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)

        self.root = Path(directory.name)

        self.destination = self.root / "archive"
        self.destination.mkdir()

        self.source = self.root / "video.mp4"
        self.data = b"ShadeFeed synthetic test content" * 16
        self.source.write_bytes(self.data)

        self.identity = calculate_content_identity(
            self.source,
            inspect_file(self.source),
        )

        self.operation_id = str(uuid4())

        self.staged = self.destination / (
            f".shadefeed-{self.operation_id}.part"
        )

        self.spec = VolumeSpec(
            self.destination,
            "test-uuid",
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

        mount = parse_mount_line(
            f"{mount_id} 1 {device[0]}:{device[1]} "
            f"/ {self.destination} rw "
            "- ext4 /dev/test rw"
        )

        volume_identity = FilesystemIdentity(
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
            total_bytes=100 * 2**20,
            free_bytes=90 * 2**20,
            available_bytes=80 * 2**20,
            read_only=False,
        )

        self.report = VolumeReport(
            state=VolumeState.READY,
            reason="Synthetic verified volume",
            mount=mount,
            identity=volume_identity,
            capacity=capacity,
        )

        patcher = patch(
            ACCESS + ".inspect_volume",
            return_value=self.report,
        )

        self.inspector = patcher.start()
        self.addCleanup(patcher.stop)

    def stage(self, **overrides):

        values = {
            "source_path": self.source,
            "identity": self.identity,
            "operation_id": self.operation_id,
        }

        values.update(overrides)

        with open_verified_volume(self.spec) as handle:
            return stage_recording_copy(
                handle,
                **values,
            )

    def test_verified_copy_preserves_source(self):
        result = self.stage()

        self.assertEqual(self.staged.read_bytes(), self.data)
        self.assertEqual(self.source.read_bytes(), self.data)
        self.assertEqual(
            result.sha256,
            hashlib.sha256(self.data).hexdigest(),
        )
        self.assertEqual(
            inspect_file(self.source),
            self.identity.snapshot,
        )
        self.assertEqual(
            result.staged_snapshot,
            inspect_file(self.staged),
        )
        self.assertEqual(
            self.staged.stat().st_mode & 0o077,
            0,
        )

    def test_copy_larger_than_one_chunk(self):
        data = b"x" * (2 * CHUNK_SIZE + 17)
        self.source.write_bytes(data)

        identity = calculate_content_identity(
            self.source,
            inspect_file(self.source),
        )

        result = self.stage(identity=identity)

        self.assertEqual(self.staged.read_bytes(), data)
        self.assertEqual(result.staged_snapshot.size, len(data))

    def test_existing_temporary_file_not_overwritten(self):
        self.staged.write_bytes(b"existing")

        with self.assertRaises(FileExistsError):
            self.stage()

        self.assertEqual(self.staged.read_bytes(), b"existing")
        self.assertEqual(self.source.read_bytes(), self.data)

    def test_existing_symbolic_link_not_followed(self):
        target = self.root / "target"
        target.write_bytes(b"protected")

        self.staged.symlink_to(target)

        with self.assertRaises(FileExistsError):
            self.stage()

        self.assertTrue(self.staged.is_symlink())
        self.assertEqual(target.read_bytes(), b"protected")

    def test_invalid_operation_identifier(self):
        for value in ("invalid", None, "../escape"):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    self.stage(operation_id=value)

    def test_invalid_source_path(self):
        for path in ("relative.mp4", "/data/../video.mp4"):
            with self.subTest(path=path):
                with self.assertRaises(ValueError):
                    self.stage(source_path=path)

    def test_missing_content_identity(self):
        with self.assertRaises(ValueError):
            self.stage(identity=None)

    def test_empty_source_rejected(self):
        self.source.write_bytes(b"")

        identity = ContentIdentity(
            sha256=hashlib.sha256(b"").hexdigest(),
            snapshot=inspect_file(self.source),
        )

        with self.assertRaises(ValueError):
            self.stage(identity=identity)

    def test_invalid_content_hash(self):
        identity = replace(self.identity, sha256="invalid")

        with self.assertRaises(ValueError):
            self.stage(identity=identity)

    def test_source_modified_before_copy(self):
        self.source.write_bytes(b"changed content")

        with self.assertRaises(FileChangedError):
            self.stage()

        self.assertFalse(self.staged.exists())

    def test_source_replaced_before_copy(self):
        self.source.rename(self.root / "original-copy")
        self.source.write_bytes(self.data)

        with self.assertRaises(FileChangedError):
            self.stage()

        self.assertFalse(self.staged.exists())

    def test_source_hash_mismatch(self):
        identity = replace(
            self.identity,
            sha256="b" * 64,
        )

        with self.assertRaises(CopyVerificationError):
            self.stage(identity=identity)

        self.assertTrue(self.staged.exists())
        self.assertEqual(self.source.read_bytes(), self.data)

    def test_destination_hash_mismatch(self):
        with patch(
            MODULE + "._hash_descriptor",
            return_value="b" * 64,
        ):
            with self.assertRaises(CopyVerificationError):
                self.stage()

        self.assertTrue(self.staged.exists())
        self.assertEqual(self.source.read_bytes(), self.data)

    def test_short_writes_are_completed(self):
        real_write = os.write

        def short_write(fd, data):
            return real_write(fd, data[:7])

        with patch(
            MODULE + ".os.write",
            side_effect=short_write,
        ):
            self.stage()

        self.assertEqual(self.staged.read_bytes(), self.data)

    def test_failed_write_preserves_source(self):
        before = len(list(Path("/proc/self/fd").iterdir()))

        with patch(
            MODULE + ".os.write",
            side_effect=OSError("Simulated write failure"),
        ):
            with self.assertRaises(OSError):
                self.stage()

        after = len(list(Path("/proc/self/fd").iterdir()))

        self.assertEqual(before, after)
        self.assertEqual(self.source.read_bytes(), self.data)
        self.assertTrue(self.staged.exists())

    def test_fsync_failure_preserves_source(self):
        with patch(
            MODULE + ".os.fsync",
            side_effect=OSError("Simulated sync failure"),
        ):
            with self.assertRaises(OSError):
                self.stage()

        self.assertEqual(self.source.read_bytes(), self.data)
        self.assertTrue(self.staged.exists())

    def test_truncated_source_read_detected(self):
        with patch(
            MODULE + ".os.read",
            return_value=b"",
        ):
            with self.assertRaises(FileChangedError):
                self.stage()

        self.assertEqual(self.source.read_bytes(), self.data)

    def test_source_growth_detected(self):
        with patch(
            MODULE + ".os.read",
            side_effect=[self.data, b"x"],
        ):
            with self.assertRaises(FileChangedError):
                self.stage()

        self.assertTrue(self.source.exists())

    def test_removed_volume_before_completion(self):

        self.inspector.side_effect = [
            self.report,
            self.report,
            self.report,
            VolumeReport(
                VolumeState.NOT_MOUNTED,
                "Simulated SSD removal",
            ),
        ]

        with self.assertRaises(VolumeAccessError):
            self.stage()

        self.assertEqual(self.source.read_bytes(), self.data)
        self.assertTrue(self.staged.exists())

    def test_closed_volume_handle_rejected(self):

        with open_verified_volume(self.spec) as handle:
            pass

        with self.assertRaises(VolumeAccessError):
            stage_recording_copy(
                handle,
                self.source,
                self.identity,
                self.operation_id,
            )

        self.assertFalse(self.staged.exists())

    def test_unprotected_destination_rejected(self):
        with self.assertRaises(ValueError):
            stage_recording_copy(
                None,
                self.source,
                self.identity,
                self.operation_id,
            )

    def test_staged_path_replacement_detected(self):

        def replace_path(fd, size):
            digest = _hash_descriptor(fd, size)

            self.staged.rename(
                self.destination / "previous.part"
            )

            self.staged.write_bytes(b"replacement")

            return digest

        with patch(
            MODULE + "._hash_descriptor",
            side_effect=replace_path,
        ):
            with self.assertRaises(CopyVerificationError):
                self.stage()

        self.assertEqual(self.source.read_bytes(), self.data)

    def test_source_changed_during_verification(self):

        def change_source(fd, size):
            digest = _hash_descriptor(fd, size)
            self.source.write_bytes(b"changed during verification")
            return digest

        with patch(
            MODULE + "._hash_descriptor",
            side_effect=change_source,
        ):
            with self.assertRaises(FileChangedError):
                self.stage()

        self.assertTrue(self.staged.exists())

    def test_incomplete_destination_size_detected(self):

        def incomplete_write(fd, data):
            os.write(fd, data[:-1])

        with patch(
            MODULE + "._write_all",
            side_effect=incomplete_write,
        ):
            with self.assertRaises(CopyVerificationError):
                self.stage()

        self.assertEqual(self.source.read_bytes(), self.data)


if __name__ == "__main__":
    unittest.main()
