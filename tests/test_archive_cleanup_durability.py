"""Tests for physical cleanup durability verification."""

import hashlib
import os
import shutil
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

from wildlife_station.storage.mount_info import read_mount_info

from wildlife_station.storage.volume_guard import (
    VolumeSpec, VolumeReport, VolumeState,
)

from wildlife_station.storage.volume_access import (
    VerifiedVolumeHandle,
    read_descriptor_mount_id,
)

from wildlife_station.storage.archive_journal import (
    ArchivePlan,
    ArchiveEvent,
    ArchiveJournalRecord,
    ArchiveState,
)

from wildlife_station.storage.archive_evidence import (
    inspect_archive_evidence,
)

from wildlife_station.storage.archive_cleanup_policy import (
    ArchiveCleanupAuthorization,
    ArchiveCleanupLocation,
    ArchiveCleanupState,
)

from wildlife_station.storage import (
    archive_cleanup_durability as module,
)

from wildlife_station.storage.archive_cleanup_durability import (
    ArchiveCleanupDurabilityError,
    synchronize_removed_archive,
)


class ArchiveCleanupDurabilityTests(unittest.TestCase):

    def setUp(self):

        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)

        base = Path(temporary.name)

        self.root = base / "archive"
        self.root.mkdir()

        self.source = base / "source.mp4"

        content = b"archive-cleanup-test" * 100

        self.source.write_bytes(content)

        self.original = inspect_file(self.source)

        self.digest = hashlib.sha256(content).hexdigest()

        self.plan = ArchivePlan(
            operation_id=str(uuid4()),
            source_location_id=1,
            recording_id=str(uuid4()),
            source_volume_id="incoming",
            source_relative_path="source.mp4",
            source_snapshot=self.original,
            destination_volume_id="archive",
            destination_filename="recording.mp4",
            expected_sha256=self.digest,
            expected_size_bytes=len(content),
        )

        self.staged = self.root / self.plan.temporary_name
        self.final = self.root / self.plan.destination_filename

        shutil.copyfile(self.source, self.staged)
        os.link(self.staged, self.final)

        published = inspect_file(self.final)

        self.record = ArchiveJournalRecord(
            plan=self.plan,
            event=ArchiveEvent(
                event_id=3,
                state=ArchiveState.PUBLISHED,
                reason="Test publication",
                verified_sha256=self.digest,
                snapshot=published,
            ),
        )

        self.location = ArchiveCleanupLocation(
            location_id=2,
            recording_id=self.plan.recording_id,
            volume_id="archive",
            relative_path=self.plan.destination_filename,
            snapshot=published,
            active=True,
        )

        self.authorization = ArchiveCleanupAuthorization(
            operation_id=self.plan.operation_id,
            publication_event_id=3,
            location_id=2,
            state=ArchiveCleanupState.AUTHORIZED,
        )

        self.staged.unlink()

        self.spec = VolumeSpec(
            self.root, "test-archive-uuid"
        )

        fd = os.open(
            self.root, os.O_RDONLY | os.O_DIRECTORY
        )

        info = os.fstat(fd)

        device = (
            os.major(info.st_dev),
            os.minor(info.st_dev),
        )

        mount_id = read_descriptor_mount_id(fd)

        mount = next(
            item for item in read_mount_info()
            if item.mount_id == mount_id
        )

        mount = replace(
            mount, mount_point=str(self.root)
        )

        self.report = VolumeReport(
            state=VolumeState.READY,
            reason="Synthetic unit test volume",
            mount=mount,
            identity=FilesystemIdentity(
                filesystem_uuid=self.spec.filesystem_uuid,
                device_path=Path("/dev/test"),
                topology=BlockDeviceTopology(
                    device=device,
                    disk_device=device,
                    kernel_name="test",
                    disk_name="test",
                ),
            ),
        )

        self.handle = VerifiedVolumeHandle(
            fd, self.spec, self.report
        )

        self.addCleanup(self.handle.close)

        patcher = patch.object(
            self.handle,
            "revalidate",
            return_value=self.report,
        )

        self.revalidate = patcher.start()
        self.addCleanup(patcher.stop)

        self.evidence = inspect_archive_evidence(
            self.handle, self.plan
        )

    def synchronize(self, **overrides):

        options = {
            "handle": self.handle,
            "record": self.record,
            "location": self.location,
            "authorization": self.authorization,
            "filesystem_uuid": self.spec.filesystem_uuid,
            "expected_evidence": self.evidence,
        }

        options.update(overrides)

        return synchronize_removed_archive(**options)

    def test_removed_archive_synchronized(self):

        self.assertEqual(
            self.synchronize(), self.evidence
        )

    def test_file_and_directory_synchronized(self):

        with patch.object(
            module.os, "fsync", wraps=os.fsync
        ) as sync:

            self.synchronize()

        self.assertEqual(sync.call_count, 2)

        self.assertEqual(
            sync.call_args_list[1].args[0],
            self.handle.fileno(),
        )

    def test_original_and_final_unchanged(self):

        before = inspect_file(self.final)

        self.synchronize()

        self.assertEqual(inspect_file(self.final), before)
        self.assertEqual(inspect_file(self.source), self.original)

        self.assertFalse(self.staged.exists())

    def test_missing_authorization_rejected(self):

        with self.assertRaises(
            ArchiveCleanupDurabilityError
        ):
            self.synchronize(authorization=None)

    def test_wrong_volume_rejected(self):

        with self.assertRaises(
            ArchiveCleanupDurabilityError
        ):
            self.synchronize(
                filesystem_uuid="wrong-uuid"
            )

    def test_wrong_location_rejected(self):

        location = replace(
            self.location, active=False
        )

        with self.assertRaises(
            ArchiveCleanupDurabilityError
        ):
            self.synchronize(location=location)

    def test_corrupted_final_rejected(self):

        self.final.write_bytes(
            b"x" * self.original.size
        )

        with self.assertRaises(
            ArchiveCleanupDurabilityError
        ):
            self.synchronize()

    def test_missing_final_rejected(self):

        self.final.unlink()

        with self.assertRaises(
            ArchiveCleanupDurabilityError
        ):
            self.synchronize()

    def test_symlink_final_rejected(self):

        self.final.unlink()
        self.final.symlink_to(self.source)

        with self.assertRaises(
            ArchiveCleanupDurabilityError
        ):
            self.synchronize()

    def test_reappearing_temporary_link_rejected(self):

        os.link(self.final, self.staged)

        with self.assertRaises(
            ArchiveCleanupDurabilityError
        ):
            self.synchronize()

    def test_content_verification_failure_rejected(self):

        with patch.object(
            module,
            "_hash_descriptor",
            return_value="b" * 64,
        ):

            with self.assertRaises(
                ArchiveCleanupDurabilityError
            ):
                self.synchronize()

    def test_file_sync_failure_rejected(self):

        with patch.object(
            module.os,
            "fsync",
            side_effect=OSError("Simulated file sync failure"),
        ):

            with self.assertRaises(
                ArchiveCleanupDurabilityError
            ):
                self.synchronize()

        self.assertTrue(self.final.exists())
        self.assertFalse(self.staged.exists())

    def test_directory_sync_failure_rejected(self):

        with patch.object(
            module.os,
            "fsync",
            side_effect=(
                None,
                OSError("Simulated directory sync failure"),
            ),
        ):

            with self.assertRaises(
                ArchiveCleanupDurabilityError
            ):
                self.synchronize()

        self.assertTrue(self.final.exists())

    def test_volume_change_during_sync_rejected(self):

        changed = replace(
            self.report,
            mount=replace(
                self.report.mount,
                mount_id=self.report.mount.mount_id + 1,
            ),
        )

        with patch.object(
            module,
            "_verify_volume_binding",
            side_effect=(self.report, changed),
        ):

            with self.assertRaises(
                ArchiveCleanupDurabilityError
            ):
                self.synchronize()

    def test_failed_sync_does_not_leak_descriptors(self):

        before = len(os.listdir("/proc/self/fd"))

        with patch.object(
            module.os,
            "fsync",
            side_effect=OSError("Simulated failure"),
        ):

            with self.assertRaises(
                ArchiveCleanupDurabilityError
            ):
                self.synchronize()

        after = len(os.listdir("/proc/self/fd"))

        self.assertEqual(before, after)


if __name__ == "__main__":
    unittest.main()
