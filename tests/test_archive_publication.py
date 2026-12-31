"""Tests for safe publication of verified staged recordings."""

import os
import tempfile
import unittest

from dataclasses import replace
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from wildlife_station.ingestion.file_snapshot import inspect_file

from wildlife_station.storage.block_device import (
    BlockDeviceTopology,
    FilesystemIdentity,
)

from wildlife_station.storage.content_identity import (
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

from wildlife_station.storage.archive_publication import (
    publish_staged_copy,
)


MODULE = "wildlife_station.storage.archive_publication"
ACCESS = "wildlife_station.storage.volume_access"


class ArchivePublicationTests(unittest.TestCase):

    def setUp(self):

        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)

        self.root = Path(directory.name)

        self.destination = self.root / "archive"
        self.destination.mkdir()

        self.source = self.root / "original.mp4"
        self.data = b"ShadeFeed synthetic publication data"
        self.source.write_bytes(self.data)

        self.identity = calculate_content_identity(
            self.source,
            inspect_file(self.source),
        )

        self.final = self.destination / "video.mp4"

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
            self.destination,
            "test-uuid",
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

        with open_verified_volume(self.spec) as handle:

            self.staged = stage_recording_copy(
                handle,
                self.source,
                self.identity,
                str(uuid4()),
            )

        self.temporary = (
            self.destination / self.staged.temporary_name
        )

    def publish(self, **overrides):

        values = {
            "staged": self.staged,
            "final_name": "video.mp4",
        }

        values.update(overrides)

        with open_verified_volume(self.spec) as handle:
            return publish_staged_copy(
                handle,
                **values,
            )

    def test_successful_publication(self):
        result = self.publish()

        self.assertEqual(self.final.read_bytes(), self.data)
        self.assertEqual(self.temporary.read_bytes(), self.data)
        self.assertEqual(self.source.read_bytes(), self.data)

        self.assertEqual(
            self.final.stat().st_ino,
            self.temporary.stat().st_ino,
        )

        self.assertEqual(self.final.stat().st_nlink, 2)
        self.assertEqual(result.sha256, self.identity.sha256)

        self.assertEqual(
            result.published_snapshot,
            inspect_file(self.final),
        )

        self.assertEqual(
            inspect_file(self.source),
            self.identity.snapshot,
        )

    def test_existing_final_file_not_overwritten(self):
        self.final.write_bytes(b"existing")

        with self.assertRaises(FileExistsError):
            self.publish()

        self.assertEqual(self.final.read_bytes(), b"existing")
        self.assertEqual(self.temporary.read_bytes(), self.data)

    def test_existing_final_symlink_not_overwritten(self):
        target = self.root / "protected"
        target.write_bytes(b"protected data")

        self.final.symlink_to(target)

        with self.assertRaises(FileExistsError):
            self.publish()

        self.assertTrue(self.final.is_symlink())
        self.assertEqual(target.read_bytes(), b"protected data")

    def test_repeat_publication_requires_reconciliation(self):
        first = self.publish()

        with self.assertRaises(CopyVerificationError):
            self.publish()

        self.assertEqual(
            inspect_file(self.final),
            first.published_snapshot,
        )

    def test_invalid_archive_names(self):
        for name in (
            "",
            None,
            "../video.mp4",
            "/video.mp4",
            ".hidden.mp4",
            "directory/video.mp4",
            "directory\\video.mp4",
            "video\x00.mp4",
            "video.txt",
        ):
            with self.subTest(name=name):
                with self.assertRaises(ValueError):
                    self.publish(final_name=name)

    def test_invalid_operation_identifier(self):
        staged = replace(
            self.staged,
            operation_id="invalid",
        )

        with self.assertRaises(ValueError):
            self.publish(staged=staged)

    def test_invalid_temporary_name(self):
        staged = replace(
            self.staged,
            temporary_name="../outside.part",
        )

        with self.assertRaises(ValueError):
            self.publish(staged=staged)

    def test_invalid_content_hash(self):
        staged = replace(
            self.staged,
            sha256="invalid",
        )

        with self.assertRaises(ValueError):
            self.publish(staged=staged)

    def test_missing_staged_file(self):
        self.temporary.unlink()

        with self.assertRaises(FileNotFoundError):
            self.publish()

        self.assertTrue(self.source.exists())

    def test_replaced_staged_file_rejected(self):
        self.temporary.rename(
            self.destination / "previous.part"
        )

        self.temporary.write_bytes(self.data)

        with self.assertRaises(CopyVerificationError):
            self.publish()

        self.assertFalse(self.final.exists())

    def test_modified_staged_content_rejected(self):
        self.temporary.write_bytes(b"x" * len(self.data))

        with self.assertRaises(CopyVerificationError):
            self.publish()

        self.assertFalse(self.final.exists())

    def test_hash_mismatch_before_publication(self):
        staged = replace(self.staged, sha256="b" * 64)

        with self.assertRaises(CopyVerificationError):
            self.publish(staged=staged)

        self.assertFalse(self.final.exists())

    def test_unexpected_existing_hard_link(self):
        os.link(
            self.temporary,
            self.destination / "another.part",
        )

        with self.assertRaises(CopyVerificationError):
            self.publish()

    def test_wrong_staged_mount_rejected(self):
        with patch(
            MODULE + ".read_descriptor_mount_id",
            return_value=self.report.mount.mount_id + 1,
        ):
            with self.assertRaises(CopyVerificationError):
                self.publish()

        self.assertFalse(self.final.exists())

    def test_staged_path_changes_during_verification(self):

        def change_path(fd, size):
            digest = _hash_descriptor(fd, size)

            self.temporary.rename(
                self.destination / "previous.part"
            )

            self.temporary.write_bytes(b"replacement")
            return digest

        with patch(
            MODULE + "._hash_descriptor",
            side_effect=change_path,
        ):
            with self.assertRaises(CopyVerificationError):
                self.publish()

        self.assertFalse(self.final.exists())

    def test_publication_link_failure(self):
        with patch(
            MODULE + ".os.link",
            side_effect=OSError("Simulated link failure"),
        ):
            with self.assertRaises(OSError):
                self.publish()

        self.assertFalse(self.final.exists())
        self.assertEqual(self.source.read_bytes(), self.data)

    def test_post_publication_hash_failure_preserves_files(self):
        with patch(
            MODULE + "._hash_descriptor",
            side_effect=[self.staged.sha256, "b" * 64],
        ):
            with self.assertRaises(CopyVerificationError):
                self.publish()

        self.assertTrue(self.final.exists())
        self.assertTrue(self.temporary.exists())
        self.assertEqual(self.source.read_bytes(), self.data)

    def test_sync_failure_preserves_original_and_links(self):
        with patch(
            MODULE + ".os.fsync",
            side_effect=OSError("Simulated sync failure"),
        ):
            with self.assertRaises(OSError):
                self.publish()

        self.assertTrue(self.final.exists())
        self.assertTrue(self.temporary.exists())
        self.assertEqual(self.source.read_bytes(), self.data)

    def test_final_path_replacement_detected(self):
        calls = 0

        def change_final(fd, size):
            nonlocal calls
            calls += 1

            digest = _hash_descriptor(fd, size)

            if calls == 2:
                self.final.rename(
                    self.destination / "previous.mp4"
                )
                self.final.write_bytes(b"replacement")

            return digest

        with patch(
            MODULE + "._hash_descriptor",
            side_effect=change_final,
        ):
            with self.assertRaises(CopyVerificationError):
                self.publish()

        self.assertEqual(self.source.read_bytes(), self.data)

    def test_unavailable_volume_before_publication(self):

        with open_verified_volume(self.spec) as handle:

            self.inspector.return_value = VolumeReport(
                VolumeState.NOT_MOUNTED,
                "Removed volume",
            )

            with self.assertRaises(VolumeAccessError):
                publish_staged_copy(
                    handle,
                    self.staged,
                    "video.mp4",
                )

        self.assertFalse(self.final.exists())

    def test_volume_removed_after_publication(self):

        self.inspector.side_effect = [
            self.report,
            self.report,
            self.report,
            self.report,
            VolumeReport(
                VolumeState.NOT_MOUNTED,
                "Removed volume",
            ),
        ]

        with self.assertRaises(VolumeAccessError):
            self.publish()

        self.assertTrue(self.final.exists())
        self.assertTrue(self.temporary.exists())
        self.assertEqual(self.source.read_bytes(), self.data)

    def test_protected_handle_required(self):
        with self.assertRaises(ValueError):
            publish_staged_copy(
                None,
                self.staged,
                "video.mp4",
            )

    def test_staged_copy_required(self):
        with self.assertRaises(ValueError):
            self.publish(staged=None)

    def test_uppercase_mp4_extension_accepted(self):
        result = self.publish(final_name="video.MP4")

        self.assertEqual(result.final_name, "video.MP4")
        self.assertTrue(
            (self.destination / "video.MP4").exists()
        )

    def test_failure_does_not_leak_descriptors(self):

        before = len(list(Path("/proc/self/fd").iterdir()))

        with patch(
            MODULE + ".os.link",
            side_effect=OSError("Simulated failure"),
        ):
            with self.assertRaises(OSError):
                self.publish()

        after = len(list(Path("/proc/self/fd").iterdir()))

        self.assertEqual(before, after)

    def test_source_size_mismatch_rejected(self):
        staged = replace(
            self.staged,
            source_snapshot=replace(
                self.staged.source_snapshot,
                size=self.staged.source_snapshot.size + 1,
            ),
        )

        with self.assertRaises(ValueError):
            self.publish(staged=staged)

    def test_staged_symlink_not_followed(self):
        self.temporary.unlink()
        self.temporary.symlink_to(self.source)

        with self.assertRaises(OSError):
            self.publish()

        self.assertEqual(self.source.read_bytes(), self.data)


if __name__ == "__main__":
    unittest.main()
