"""Tests for authorized archive temporary-link removal."""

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
from wildlife_station.storage.catalog_store import (
    connect_catalog, initialize_catalog,
)
from wildlife_station.storage.catalog_registration import (
    register_volume, register_recording,
)
from wildlife_station.storage.content_identity import ContentIdentity
from wildlife_station.storage.archive_journal import plan_archive
from wildlife_station.storage.archive_cleanup_store import (
    authorize_archive_cleanup,
    complete_archive_cleanup,
    ArchiveCleanupStoreError,
)
from wildlife_station.storage.archive_cleanup_policy import (
    ArchiveCleanupAction,
)
from wildlife_station.storage import archive_cleanup_removal as module
from wildlife_station.storage.archive_cleanup_removal import (
    ArchiveCleanupRemovalError,
    remove_archive_temporary_link,
)
from wildlife_station.storage.block_device import (
    BlockDeviceTopology, FilesystemIdentity,
)
from wildlife_station.storage.mount_info import read_mount_info
from wildlife_station.storage.volume_guard import (
    VolumeSpec, VolumeReport, VolumeState,
)
from wildlife_station.storage.volume_access import (
    VerifiedVolumeHandle, read_descriptor_mount_id,
)


class ArchiveCleanupRemovalTests(unittest.TestCase):

    def setUp(self):

        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        base = Path(temporary.name)

        self.root = base / "archive"
        self.root.mkdir(mode=0o700)

        self.source = base / "source.mp4"
        data = b"shadefeed-cleanup-test" * 100
        self.source.write_bytes(data)

        self.original = inspect_file(self.source)
        self.digest = hashlib.sha256(data).hexdigest()

        self.db = connect_catalog(base / "catalog.db")
        self.addCleanup(self.db.close)
        initialize_catalog(self.db)

        register_volume(
            self.db, "incoming", "incoming", "source-uuid"
        )
        register_volume(
            self.db, "archive", "archive", "archive-uuid"
        )

        registration = register_recording(
            self.db,
            volume_id="incoming",
            camera_id="umbra",
            relative_path="source.mp4",
            identity=ContentIdentity(
                sha256=self.digest,
                snapshot=self.original,
            ),
        )

        self.operation_id = str(uuid4())

        record = plan_archive(
            self.db,
            operation_id=self.operation_id,
            recording_id=registration.recording_id,
            destination_volume_id="archive",
            destination_filename="recording.mp4",
        )

        self.staged = self.root / record.plan.temporary_name
        self.final = self.root / record.plan.destination_filename

        shutil.copyfile(self.source, self.staged)
        os.link(self.staged, self.final)
        self.published = inspect_file(self.final)

        snapshot = self.published

        values = (
            snapshot.device, snapshot.inode, snapshot.size,
            snapshot.mtime_ns, snapshot.ctime_ns,
        )

        with self.db:

            self.db.execute(
                """
                INSERT INTO archive_events (
                    operation_id, state, reason,
                    verified_sha256, device, inode,
                    size_bytes, mtime_ns, ctime_ns
                )
                VALUES (?, 'PUBLISHED', 'Test publication',
                        ?, ?, ?, ?, ?, ?)
                """,
                (self.operation_id, self.digest, *values),
            )

            self.db.execute(
                """
                INSERT INTO recording_locations (
                    recording_id, volume_id, relative_path,
                    device, inode, size_bytes, mtime_ns, ctime_ns
                )
                VALUES (?, 'archive', 'recording.mp4',
                        ?, ?, ?, ?, ?)
                """,
                (registration.recording_id, *values),
            )

        spec = VolumeSpec(self.root, "archive-uuid")

        fd = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY)
        info = os.fstat(fd)
        device = (os.major(info.st_dev), os.minor(info.st_dev))

        mount = next(
            item for item in read_mount_info()
            if item.mount_id == read_descriptor_mount_id(fd)
        )

        self.report = VolumeReport(
            state=VolumeState.READY,
            reason="Synthetic unit test volume",
            mount=replace(mount, mount_point=str(self.root)),
            identity=FilesystemIdentity(
                filesystem_uuid="archive-uuid",
                device_path=Path("/dev/test"),
                topology=BlockDeviceTopology(
                    device=device,
                    disk_device=device,
                    kernel_name="test",
                    disk_name="test",
                ),
            ),
        )

        self.handle = VerifiedVolumeHandle(fd, spec, self.report)
        self.addCleanup(self.handle.close)

        patcher = patch.object(
            self.handle, "revalidate", return_value=self.report
        )
        self.revalidate = patcher.start()
        self.addCleanup(patcher.stop)

    def authorize(self):
        return authorize_archive_cleanup(
            self.db, self.handle, self.operation_id
        )

    def remove(self):
        return remove_archive_temporary_link(
            self.db, self.handle, self.operation_id
        )

    def test_authorized_removal(self):

        self.authorize()
        result = self.remove()

        self.assertEqual(
            result.decision.action,
            ArchiveCleanupAction.VERIFY_REMOVED,
        )
        self.assertFalse(self.staged.exists())
        self.assertTrue(self.final.exists())
        self.assertEqual(self.final.stat().st_nlink, 1)
        self.assertEqual(
            self.final.stat().st_ino, self.published.inode
        )
        self.assertEqual(
            hashlib.sha256(self.final.read_bytes()).hexdigest(),
            self.digest,
        )
        self.assertEqual(inspect_file(self.source), self.original)

    def test_removal_without_authorization_rejected(self):

        with self.assertRaises(ArchiveCleanupRemovalError):
            self.remove()

        self.assertTrue(self.staged.exists())
        self.assertTrue(self.final.exists())

    def test_removal_does_not_write_catalog(self):

        self.authorize()
        changes = self.db.total_changes

        self.remove()

        self.assertEqual(self.db.total_changes, changes)
        self.assertFalse(self.db.in_transaction)

    def test_removal_retry_is_idempotent(self):

        self.authorize()
        first = self.remove()
        second = self.remove()
        self.assertEqual(first, second)

    def test_completed_cleanup_retry_is_idempotent(self):

        self.authorize()
        self.remove()

        complete_archive_cleanup(
            self.db, self.handle, self.operation_id
        )

        result = self.remove()

        self.assertEqual(
            result.decision.action,
            ArchiveCleanupAction.CONFIRM_COMPLETE,
        )

    def test_unapproved_previous_removal_rejected(self):

        self.staged.unlink()

        with self.assertRaises(ArchiveCleanupRemovalError):
            self.remove()

        self.assertTrue(self.final.exists())

    def test_extra_hard_link_rejected(self):

        self.authorize()
        os.link(self.final, self.root / "extra.mp4")

        with self.assertRaises(ArchiveCleanupRemovalError):
            self.remove()

        self.assertTrue(self.staged.exists())

    def test_independent_final_file_rejected(self):

        self.authorize()
        self.final.unlink()
        shutil.copyfile(self.source, self.final)

        with self.assertRaises(ArchiveCleanupRemovalError):
            self.remove()

        self.assertTrue(self.staged.exists())

    def test_symbolic_link_rejected(self):

        self.authorize()
        self.staged.unlink()
        self.staged.symlink_to(self.final)

        with self.assertRaises(ArchiveCleanupRemovalError):
            self.remove()

        self.assertTrue(self.staged.is_symlink())

    def test_missing_final_rejected(self):

        self.authorize()
        self.final.unlink()

        with self.assertRaises(ArchiveCleanupRemovalError):
            self.remove()

        self.assertTrue(self.staged.exists())

    def test_shared_writable_directory_rejected(self):

        self.authorize()
        self.root.chmod(0o777)

        with self.assertRaises(ArchiveCleanupRemovalError):
            self.remove()

        self.assertTrue(self.staged.exists())

    def test_wrong_volume_rejected(self):

        self.authorize()

        self.revalidate.return_value = replace(
            self.report,
            identity=replace(
                self.report.identity,
                filesystem_uuid="wrong-uuid",
            ),
        )

        with self.assertRaises(ArchiveCleanupStoreError):
            self.remove()

        self.assertTrue(self.staged.exists())

    def test_unlink_failure_preserves_evidence(self):

        self.authorize()
        descriptors = len(os.listdir("/proc/self/fd"))

        with patch.object(
            module.os, "unlink",
            side_effect=OSError("Simulated unlink failure"),
        ):
            with self.assertRaises(OSError):
                self.remove()

        self.assertTrue(self.staged.exists())
        self.assertTrue(self.final.exists())
        self.assertFalse(self.db.in_transaction)
        self.assertEqual(
            len(os.listdir("/proc/self/fd")), descriptors
        )

    def test_interruption_after_removal_is_recoverable(self):

        self.authorize()

        before = module._inspect_cleanup(
            self.db, self.handle, self.operation_id
        )

        with patch.object(
            module, "_inspect_cleanup",
            side_effect=[
                before,
                OSError("Simulated interruption"),
            ],
        ):
            with self.assertRaises(OSError):
                self.remove()

        self.assertFalse(self.staged.exists())
        self.assertTrue(self.final.exists())
        self.assertFalse(self.db.in_transaction)

        recovered = self.remove()

        self.assertEqual(
            recovered.decision.action,
            ArchiveCleanupAction.VERIFY_REMOVED,
        )

        self.assertEqual(inspect_file(self.source), self.original)


if __name__ == "__main__":
    unittest.main()
