"""Tests for archive recovery durability verification."""

import os
import stat
import tempfile
import unittest

from dataclasses import replace
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from wildlife_station.ingestion.file_snapshot import inspect_file

from wildlife_station.storage.content_identity import (
    calculate_content_identity,
)
from wildlife_station.storage.archive_journal import (
    ArchivePlan,
    ArchiveEvent,
    ArchiveJournalRecord,
    ArchiveState,
)
from wildlife_station.storage.archive_assessment import (
    ArchiveAssessment,
)
from wildlife_station.storage.archive_evidence import (
    inspect_archive_evidence,
)
from wildlife_station.storage.archive_reconciliation import (
    ReconciliationAction,
    assess_archive_reconciliation,
)
from wildlife_station.storage.archive_durability import (
    ArchiveDurabilityError,
    synchronize_recovered_archive,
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
from wildlife_station.storage.verified_copy import (
    stage_recording_copy,
    _hash_descriptor,
)
from wildlife_station.storage.archive_publication import (
    publish_staged_copy,
)


MODULE = "wildlife_station.storage.archive_durability"
ACCESS = "wildlife_station.storage.volume_access"


class ArchiveDurabilityTests(unittest.TestCase):

    def setUp(self):

        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)

        self.root = Path(directory.name)

        self.destination = self.root / "archive"
        self.destination.mkdir()

        self.source = self.root / "original.mp4"
        self.data = b"ShadeFeed synthetic durability data"
        self.source.write_bytes(self.data)

        self.identity = calculate_content_identity(
            self.source,
            inspect_file(self.source),
        )

        self.plan = ArchivePlan(
            operation_id=str(uuid4()),
            source_location_id=1,
            recording_id="recording-1",
            source_volume_id="incoming",
            source_relative_path="original.mp4",
            source_snapshot=self.identity.snapshot,
            destination_volume_id="archive",
            destination_filename="video.mp4",
            expected_sha256=self.identity.sha256,
            expected_size_bytes=len(self.data),
        )

        self.planned = ArchiveJournalRecord(
            plan=self.plan,
            event=ArchiveEvent(
                event_id=1,
                state=ArchiveState.PLANNED,
                reason="Test archive plan",
                verified_sha256=None,
                snapshot=None,
            ),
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

    def stage(self):

        with open_verified_volume(self.spec) as handle:

            return stage_recording_copy(
                handle,
                self.source,
                self.identity,
                self.plan.operation_id,
            )

    def publish(self, staged):

        with open_verified_volume(self.spec) as handle:

            return publish_staged_copy(
                handle,
                staged,
                self.plan.destination_filename,
            )

    def make_assessment(self, record=None):

        record = record or self.planned

        with open_verified_volume(self.spec) as handle:

            evidence = inspect_archive_evidence(
                handle, self.plan
            )

        decision = assess_archive_reconciliation(
            record, evidence
        )

        return ArchiveAssessment(
            record=record,
            evidence=evidence,
            decision=decision,
            filesystem_uuid="test-uuid",
            mount_id=self.report.mount.mount_id,
            device=self.report.mount.device,
        )

    def synchronize(self, assessment):

        with open_verified_volume(self.spec) as handle:

            return synchronize_recovered_archive(
                handle, assessment
            )

    def staged_assessment(self):
        self.stage()
        return self.make_assessment()

    def published_assessment(self):

        staged = self.stage()

        record = ArchiveJournalRecord(
            plan=self.plan,
            event=ArchiveEvent(
                event_id=2,
                state=ArchiveState.STAGED,
                reason="Verified staging",
                verified_sha256=self.identity.sha256,
                snapshot=staged.staged_snapshot,
            ),
        )

        self.publish(staged)

        return self.make_assessment(record)

    def test_synchronize_recovered_staging(self):

        assessment = self.staged_assessment()
        proof = self.synchronize(assessment)

        self.assertEqual(
            proof.assessment.decision.action,
            ReconciliationAction.VERIFY_STAGED,
        )
        self.assertEqual(
            proof.evidence, assessment.evidence
        )

    def test_synchronize_recovered_publication(self):

        assessment = self.published_assessment()
        proof = self.synchronize(assessment)

        self.assertEqual(
            proof.assessment.decision.action,
            ReconciliationAction.VERIFY_PUBLISHED,
        )
        self.assertTrue(proof.evidence.same_inode)

    def test_file_and_directory_synchronized(self):

        assessment = self.staged_assessment()

        actual_fsync = os.fsync
        synchronized_types = []

        def observe_sync(fd):

            synchronized_types.append(
                stat.S_IFMT(os.fstat(fd).st_mode)
            )

            actual_fsync(fd)

        with patch(
            MODULE + ".os.fsync",
            side_effect=observe_sync,
        ):
            self.synchronize(assessment)

        self.assertEqual(
            synchronized_types,
            [stat.S_IFREG, stat.S_IFDIR],
        )

    def test_file_sync_failure(self):

        assessment = self.staged_assessment()

        with patch(
            MODULE + ".os.fsync",
            side_effect=OSError("Simulated file sync failure"),
        ):
            with self.assertRaises(
                ArchiveDurabilityError
            ):
                self.synchronize(assessment)

        self.assertEqual(
            self.temporary.read_bytes(), self.data
        )

    def test_directory_sync_failure(self):

        assessment = self.staged_assessment()

        with patch(
            MODULE + ".os.fsync",
            side_effect=[
                None,
                OSError("Simulated directory sync failure"),
            ],
        ):
            with self.assertRaises(
                ArchiveDurabilityError
            ):
                self.synchronize(assessment)

        self.assertEqual(
            self.source.read_bytes(), self.data
        )
        self.assertTrue(self.temporary.exists())

    def test_disappeared_file_rejected(self):

        assessment = self.staged_assessment()

        self.temporary.rename(
            self.destination / "held.part"
        )

        with self.assertRaises(ArchiveDurabilityError):
            self.synchronize(assessment)

    def test_modified_file_rejected(self):

        assessment = self.staged_assessment()

        self.temporary.write_bytes(
            b"x" * len(self.data)
        )

        with self.assertRaises(ArchiveDurabilityError):
            self.synchronize(assessment)

    def test_replaced_file_rejected(self):

        assessment = self.staged_assessment()

        self.temporary.rename(
            self.destination / "previous.part"
        )
        self.temporary.write_bytes(self.data)

        with self.assertRaises(ArchiveDurabilityError):
            self.synchronize(assessment)

    def test_wrong_volume_uuid_rejected(self):

        assessment = replace(
            self.staged_assessment(),
            filesystem_uuid="wrong-uuid",
        )

        with self.assertRaises(ArchiveDurabilityError):
            self.synchronize(assessment)

    def test_wrong_mount_identity_rejected(self):

        assessment = self.staged_assessment()

        invalid = replace(
            assessment,
            mount_id=assessment.mount_id + 1,
        )

        with self.assertRaises(ArchiveDurabilityError):
            self.synchronize(invalid)

    def test_wrong_device_rejected(self):

        assessment = replace(
            self.staged_assessment(),
            device=(99, 99),
        )

        with self.assertRaises(ArchiveDurabilityError):
            self.synchronize(assessment)

    def test_inconsistent_recovery_decision(self):

        assessment = self.staged_assessment()

        invalid = replace(
            assessment,
            decision=replace(
                assessment.decision,
                event_id=999,
            ),
        )

        with self.assertRaises(ArchiveDurabilityError):
            self.synchronize(invalid)

    def test_initial_staging_not_recovery(self):

        assessment = self.make_assessment()

        with self.assertRaises(ArchiveDurabilityError):
            self.synchronize(assessment)

    def test_other_actions_rejected(self):

        assessment = self.staged_assessment()

        for action in (
            ReconciliationAction.RESUME_PUBLICATION,
            ReconciliationAction.CONFIRM_PUBLISHED,
            ReconciliationAction.WAIT,
            ReconciliationAction.REVIEW,
            ReconciliationAction.HOLD_REVIEW,
        ):
            with self.subTest(action=action):

                invalid = replace(
                    assessment,
                    decision=replace(
                        assessment.decision,
                        action=action,
                    ),
                )

                with self.assertRaises(
                    ArchiveDurabilityError
                ):
                    self.synchronize(invalid)

    def test_volume_removed_before_synchronization(self):

        assessment = self.staged_assessment()

        with open_verified_volume(self.spec) as handle:

            self.inspector.return_value = VolumeReport(
                VolumeState.NOT_MOUNTED,
                "Removed volume",
            )

            with self.assertRaises(VolumeAccessError):

                synchronize_recovered_archive(
                    handle, assessment
                )

    def test_volume_removed_during_synchronization(self):

        assessment = self.staged_assessment()

        actual_fsync = os.fsync

        def remove_volume(fd):

            actual_fsync(fd)

            self.inspector.return_value = VolumeReport(
                VolumeState.NOT_MOUNTED,
                "Removed volume",
            )

        with patch(
            MODULE + ".os.fsync",
            side_effect=remove_volume,
        ):
            with self.assertRaises(VolumeAccessError):
                self.synchronize(assessment)

    def test_replaced_name_after_synchronization(self):

        assessment = self.staged_assessment()

        actual_fsync = os.fsync
        replaced = False

        def replace_file(fd):

            nonlocal replaced

            actual_fsync(fd)

            if not replaced:

                replaced = True

                self.temporary.rename(
                    self.destination / "previous.part"
                )

                self.temporary.write_bytes(self.data)

        with patch(
            MODULE + ".os.fsync",
            side_effect=replace_file,
        ):
            with self.assertRaises(
                ArchiveDurabilityError
            ):
                self.synchronize(assessment)

    def test_recovery_hash_mismatch(self):

        assessment = self.staged_assessment()

        with patch(
            MODULE + "._hash_descriptor",
            return_value="b" * 64,
        ):
            with self.assertRaises(
                ArchiveDurabilityError
            ):
                self.synchronize(assessment)

    def test_recovery_read_failure(self):

        assessment = self.staged_assessment()

        with patch(
            MODULE + "._hash_descriptor",
            side_effect=OSError("Simulated read failure"),
        ):
            with self.assertRaises(
                ArchiveDurabilityError
            ):
                self.synchronize(assessment)

    def test_recovery_open_failure(self):

        assessment = self.staged_assessment()

        with open_verified_volume(self.spec) as handle:

            with patch(
                MODULE + ".inspect_archive_evidence",
                return_value=assessment.evidence,
            ):
                with patch(
                    MODULE + ".os.open",
                    side_effect=PermissionError(
                        "Simulated open failure"
                    ),
                ):
                    with self.assertRaises(
                        ArchiveDurabilityError
                    ):
                        synchronize_recovered_archive(
                            handle, assessment
                        )

    def test_wrong_file_mount_rejected(self):

        assessment = self.staged_assessment()

        with patch(
            MODULE + ".read_descriptor_mount_id",
            return_value=self.report.mount.mount_id + 1,
        ):
            with self.assertRaises(
                ArchiveDurabilityError
            ):
                self.synchronize(assessment)

    def test_file_changes_during_recovery_hash(self):

        assessment = self.staged_assessment()

        def modify_file(fd, size):

            digest = _hash_descriptor(fd, size)

            with self.temporary.open("ab") as file:
                file.write(b"x")

            return digest

        with patch(
            MODULE + "._hash_descriptor",
            side_effect=modify_file,
        ):
            with self.assertRaises(
                ArchiveDurabilityError
            ):
                self.synchronize(assessment)

    def test_original_and_archive_preserved(self):

        assessment = self.published_assessment()

        paths = (
            self.source,
            self.temporary,
            self.final,
        )

        before = {
            path: inspect_file(path)
            for path in paths
        }

        self.synchronize(assessment)

        after = {
            path: inspect_file(path)
            for path in paths
        }

        self.assertEqual(before, after)

        for path in paths:
            self.assertEqual(
                path.read_bytes(), self.data
            )

    def test_no_descriptor_leak(self):

        assessment = self.staged_assessment()

        descriptor_path = Path("/proc/self/fd")

        before = len(list(descriptor_path.iterdir()))

        for _ in range(3):
            self.synchronize(assessment)

        with patch(
            MODULE + ".os.fsync",
            side_effect=OSError("Simulated failure"),
        ):
            with self.assertRaises(
                ArchiveDurabilityError
            ):
                self.synchronize(assessment)

        after = len(list(descriptor_path.iterdir()))

        self.assertEqual(before, after)

    def test_invalid_input_types(self):

        assessment = self.staged_assessment()

        with self.assertRaises(ValueError):

            synchronize_recovered_archive(
                None, assessment
            )

        with open_verified_volume(self.spec) as handle:

            with self.assertRaises(ValueError):

                synchronize_recovered_archive(
                    handle, None
                )


if __name__ == "__main__":
    unittest.main()