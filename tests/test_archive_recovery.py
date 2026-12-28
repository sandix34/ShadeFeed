"""Tests for transactional recovery of missing archive events."""

import os
import sqlite3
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

from wildlife_station.storage.catalog_store import (
    connect_catalog,
    initialize_catalog,
)
from wildlife_station.storage.catalog_registration import (
    register_volume,
    register_recording,
)
from wildlife_station.storage.content_identity import (
    calculate_content_identity,
)
from wildlife_station.storage.archive_journal import (
    ArchiveState,
    plan_archive,
    read_archive_record,
    read_archive_history,
    record_staged,
    record_published,
    record_review,
)
from wildlife_station.storage.archive_assessment import (
    ArchiveAssessmentError,
)
from wildlife_station.storage.archive_reconciliation import (
    ReconciliationAction,
)
from wildlife_station.storage.archive_durability import (
    ArchiveDurabilityError,
    synchronize_recovered_archive,
)
from wildlife_station.storage.archive_recovery import (
    ArchiveRecoveryError,
    recover_archive_event,
    _verify_original_source,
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
)
from wildlife_station.storage.archive_publication import (
    publish_staged_copy,
)


MODULE = "wildlife_station.storage.archive_recovery"
DURABILITY = "wildlife_station.storage.archive_durability"
ACCESS = "wildlife_station.storage.volume_access"


class ArchiveRecoveryTests(unittest.TestCase):

    def setUp(self):

        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)

        self.root = Path(directory.name)

        self.destination = self.root / "archive"
        self.destination.mkdir()

        self.source = self.root / "original.mp4"
        self.data = b"ShadeFeed synthetic recovery data"
        self.source.write_bytes(self.data)

        self.identity = calculate_content_identity(
            self.source,
            inspect_file(self.source),
        )

        self.db = connect_catalog(":memory:")
        self.addCleanup(self.db.close)

        initialize_catalog(self.db)

        register_volume(
            self.db,
            "incoming",
            "Incoming",
            "source-uuid",
        )

        register_volume(
            self.db,
            "archive",
            "Archive",
            "test-uuid",
        )

        registration = register_recording(
            self.db,
            volume_id="incoming",
            camera_id="umbra",
            relative_path=self.source.name,
            identity=self.identity,
        )

        self.operation_id = str(uuid4())

        self.planned = plan_archive(
            self.db,
            operation_id=self.operation_id,
            recording_id=registration.recording_id,
            destination_volume_id="archive",
            destination_filename="video.mp4",
        )

        self.temporary = (
            self.destination
            / self.planned.plan.temporary_name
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
            self.destination, "test-uuid"
        )

        mount = parse_mount_line(
            f"{mount_id} 1 {device[0]}:{device[1]} "
            f"/ {self.destination} rw "
            "- ext4 /dev/test rw"
        )

        physical_identity = FilesystemIdentity(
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
            identity=physical_identity,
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
                self.operation_id,
            )

    def publish(self, staged):

        with open_verified_volume(self.spec) as handle:

            return publish_staged_copy(
                handle,
                staged,
                "video.mp4",
            )

    def recover(self, source_root=None):

        with open_verified_volume(self.spec) as handle:

            return recover_archive_event(
                self.db,
                handle,
                self.operation_id,
                source_root=(
                    self.root
                    if source_root is None
                    else source_root
                ),
            )

    def history_states(self):

        return [
            event.state
            for event in read_archive_history(
                self.db,
                self.operation_id,
            )
        ]

    def assert_planned(self):

        record = read_archive_record(
            self.db,
            self.operation_id,
        )

        self.assertEqual(
            record.event.state,
            ArchiveState.PLANNED,
        )
        self.assertFalse(self.db.in_transaction)

    def test_recover_missing_staging_event(self):

        staged = self.stage()

        result = self.recover()

        self.assertTrue(result.recovered)

        self.assertEqual(
            result.record.event.state,
            ArchiveState.STAGED,
        )
        self.assertEqual(
            result.record.event.snapshot,
            staged.staged_snapshot,
        )
        self.assertEqual(
            result.record.event.verified_sha256,
            self.identity.sha256,
        )

    def test_recover_missing_publication_event(self):

        staged = self.stage()
        record_staged(self.db, staged)

        published = self.publish(staged)

        result = self.recover()

        self.assertTrue(result.recovered)

        self.assertEqual(
            result.record.event.state,
            ArchiveState.PUBLISHED,
        )
        self.assertEqual(
            result.record.event.snapshot,
            published.published_snapshot,
        )

    def test_staging_recovery_retry_is_idempotent(self):

        self.stage()

        first = self.recover()
        second = self.recover()

        self.assertTrue(first.recovered)
        self.assertFalse(second.recovered)

        self.assertEqual(
            first.record.event.event_id,
            second.record.event.event_id,
        )

        self.assertEqual(len(self.history_states()), 2)

    def test_publication_recovery_retry_is_idempotent(self):

        staged = self.stage()
        record_staged(self.db, staged)
        self.publish(staged)

        first = self.recover()
        second = self.recover()

        self.assertTrue(first.recovered)
        self.assertFalse(second.recovered)

        self.assertEqual(
            first.record.event.event_id,
            second.record.event.event_id,
        )

        self.assertEqual(len(self.history_states()), 3)

    def test_no_recovery_before_staging(self):

        result = self.recover()

        self.assertFalse(result.recovered)
        self.assertEqual(
            result.decision.action,
            ReconciliationAction.START_STAGING,
        )

        self.assert_planned()

    def test_recorded_staging_not_recovered_again(self):

        staged = self.stage()
        record_staged(self.db, staged)

        result = self.recover()

        self.assertFalse(result.recovered)
        self.assertEqual(
            result.decision.action,
            ReconciliationAction.RESUME_PUBLICATION,
        )

    def test_recorded_publication_not_recovered_again(self):

        staged = self.stage()
        record_staged(self.db, staged)

        published = self.publish(staged)
        record_published(self.db, published)

        result = self.recover()

        self.assertFalse(result.recovered)
        self.assertEqual(
            result.decision.action,
            ReconciliationAction.CONFIRM_PUBLISHED,
        )

    def test_corrupted_content_not_recovered(self):

        self.temporary.write_bytes(
            b"x" * len(self.data)
        )

        result = self.recover()

        self.assertFalse(result.recovered)
        self.assertEqual(
            result.decision.action,
            ReconciliationAction.REVIEW,
        )

        self.assert_planned()

    def test_existing_review_hold_preserved(self):

        record_review(
            self.db,
            self.operation_id,
            "Operator review required",
        )

        result = self.recover()

        self.assertFalse(result.recovered)
        self.assertEqual(
            result.decision.action,
            ReconciliationAction.HOLD_REVIEW,
        )

    def test_wrong_volume_rejected(self):

        self.stage()

        self.db.execute(
            """
            UPDATE storage_volumes
            SET filesystem_uuid = 'wrong-uuid'
            WHERE volume_id = 'archive'
            """
        )
        self.db.commit()

        with self.assertRaises(ArchiveAssessmentError):
            self.recover()

        self.assert_planned()

    def test_relative_source_root_rejected(self):

        self.stage()

        with self.assertRaises(ValueError):
            self.recover(Path("relative"))

        self.assert_planned()

    def test_missing_original_source_rejected(self):

        self.stage()

        self.source.rename(
            self.root / "held-original.mp4"
        )

        with self.assertRaises(FileNotFoundError):
            self.recover()

        self.assert_planned()

    def test_changed_original_source_rejected(self):

        self.stage()

        self.source.write_bytes(
            b"x" * len(self.data)
        )

        with self.assertRaises(FileChangedError):
            self.recover()

        self.assert_planned()

    def test_redirected_original_source_rejected(self):

        self.stage()

        held = self.root / "held-original.mp4"
        self.source.rename(held)
        self.source.symlink_to(held)

        with self.assertRaises(ArchiveRecoveryError):
            self.recover()

        self.assert_planned()

    def test_journal_changes_before_transaction(self):

        self.stage()

        def change_journal(plan, root):

            source = _verify_original_source(plan, root)

            record_review(
                self.db,
                self.operation_id,
                "Simulated concurrent journal change",
            )

            return source

        with patch(
            MODULE + "._verify_original_source",
            side_effect=change_journal,
        ):
            with self.assertRaises(ArchiveRecoveryError):
                self.recover()

        self.assertEqual(
            self.history_states(),
            [
                ArchiveState.PLANNED,
                ArchiveState.REVIEW,
            ],
        )

    def test_destination_changes_before_transaction(self):

        self.stage()

        def change_destination(plan, root):

            source = _verify_original_source(plan, root)

            self.db.execute(
                """
                UPDATE storage_volumes
                SET filesystem_uuid = 'changed-uuid'
                WHERE volume_id = 'archive'
                """
            )
            self.db.commit()

            return source

        with patch(
            MODULE + "._verify_original_source",
            side_effect=change_destination,
        ):
            with self.assertRaises(ArchiveRecoveryError):
                self.recover()

        self.assert_planned()

    def test_sync_failure_rolls_back_recovery(self):

        self.stage()

        with patch(
            DURABILITY + ".os.fsync",
            side_effect=OSError("Simulated sync failure"),
        ):
            with self.assertRaises(ArchiveDurabilityError):
                self.recover()

        self.assert_planned()
        self.assertEqual(len(self.history_states()), 1)
        self.assertTrue(self.temporary.exists())

    def test_changed_proof_rejected(self):

        self.stage()

        def change_proof(handle, assessment):

            proof = synchronize_recovered_archive(
                handle, assessment
            )

            return replace(
                proof,
                assessment=replace(
                    assessment,
                    filesystem_uuid="wrong-uuid",
                ),
            )

        with patch(
            MODULE + ".synchronize_recovered_archive",
            side_effect=change_proof,
        ):
            with self.assertRaises(ArchiveRecoveryError):
                self.recover()

        self.assert_planned()

    def test_original_changes_during_recovery(self):

        self.stage()

        def change_source(handle, assessment):

            proof = synchronize_recovered_archive(
                handle, assessment
            )

            with self.source.open("ab") as file:
                file.write(b"x")

            return proof

        with patch(
            MODULE + ".synchronize_recovered_archive",
            side_effect=change_source,
        ):
            with self.assertRaises(ArchiveRecoveryError):
                self.recover()

        self.assert_planned()

    def test_archive_changes_after_synchronization(self):

        self.stage()

        def change_archive(handle, assessment):

            proof = synchronize_recovered_archive(
                handle, assessment
            )

            self.temporary.rename(
                self.destination / "previous.part"
            )

            self.temporary.write_bytes(self.data)

            return proof

        with patch(
            MODULE + ".synchronize_recovered_archive",
            side_effect=change_archive,
        ):
            with self.assertRaises(ArchiveRecoveryError):
                self.recover()

        self.assert_planned()

    def test_journal_changes_during_recovery(self):

        self.stage()

        def change_journal(handle, assessment):

            proof = synchronize_recovered_archive(
                handle, assessment
            )

            self.db.execute(
                """
                INSERT INTO archive_events (
                    operation_id, state, reason
                ) VALUES (?, 'REVIEW', 'Simulated change')
                """,
                (self.operation_id,),
            )

            return proof

        with patch(
            MODULE + ".synchronize_recovered_archive",
            side_effect=change_journal,
        ):
            with self.assertRaises(ArchiveRecoveryError):
                self.recover()

        self.assert_planned()
        self.assertEqual(len(self.history_states()), 1)

    def test_destination_changes_during_recovery(self):

        self.stage()

        def change_destination(handle, assessment):

            proof = synchronize_recovered_archive(
                handle, assessment
            )

            self.db.execute(
                """
                UPDATE storage_volumes
                SET filesystem_uuid = 'changed-uuid'
                WHERE volume_id = 'archive'
                """
            )

            return proof

        with patch(
            MODULE + ".synchronize_recovered_archive",
            side_effect=change_destination,
        ):
            with self.assertRaises(ArchiveRecoveryError):
                self.recover()

        self.assert_planned()

        uuid = self.db.execute(
            """
            SELECT filesystem_uuid
            FROM storage_volumes
            WHERE volume_id = 'archive'
            """
        ).fetchone()[0]

        self.assertEqual(uuid, "test-uuid")

    def test_volume_removed_during_recovery(self):

        self.stage()

        def remove_volume(handle, assessment):

            proof = synchronize_recovered_archive(
                handle, assessment
            )

            self.inspector.return_value = VolumeReport(
                VolumeState.NOT_MOUNTED,
                "Removed volume",
            )

            return proof

        with patch(
            MODULE + ".synchronize_recovered_archive",
            side_effect=remove_volume,
        ):
            with self.assertRaises(VolumeAccessError):
                self.recover()

        self.assert_planned()

    def test_event_insertion_failure_rolls_back(self):

        self.stage()

        self.db.execute(
            """
            CREATE TRIGGER reject_recovery
            BEFORE INSERT ON archive_events
            WHEN NEW.state = 'STAGED'
            BEGIN
                SELECT RAISE(ABORT, 'Simulated failure');
            END
            """
        )
        self.db.commit()

        with self.assertRaises(sqlite3.IntegrityError):
            self.recover()

        self.assert_planned()
        self.assertEqual(len(self.history_states()), 1)

        self.db.execute("DROP TRIGGER reject_recovery")
        self.db.commit()

        result = self.recover()
        self.assertTrue(result.recovered)

    def test_recovered_history_preserves_prior_events(self):

        self.stage()

        staged_result = self.recover()

        # Use the actual verified staging evidence for publication.

        from wildlife_station.storage.verified_copy import StagedCopy

        staged = StagedCopy(
            operation_id=self.operation_id,
            temporary_name=self.planned.plan.temporary_name,
            sha256=self.identity.sha256,
            source_path=self.source,
            source_snapshot=self.identity.snapshot,
            staged_snapshot=staged_result.record.event.snapshot,
        )

        self.publish(staged)
        result = self.recover()

        self.assertTrue(result.recovered)

        self.assertEqual(
            self.history_states(),
            [
                ArchiveState.PLANNED,
                ArchiveState.STAGED,
                ArchiveState.PUBLISHED,
            ],
        )

    def test_original_and_locations_preserved(self):

        staged = self.stage()
        record_staged(self.db, staged)
        self.publish(staged)

        paths = (
            self.source,
            self.temporary,
            self.final,
        )

        before_files = {
            path: inspect_file(path)
            for path in paths
        }

        before_locations = self.db.execute(
            "SELECT * FROM recording_locations"
        ).fetchall()

        self.recover()

        after_files = {
            path: inspect_file(path)
            for path in paths
        }

        after_locations = self.db.execute(
            "SELECT * FROM recording_locations"
        ).fetchall()

        self.assertEqual(before_files, after_files)
        self.assertEqual(before_locations, after_locations)

    def test_active_transaction_rejected(self):

        self.stage()
        self.db.execute("BEGIN")

        try:
            with self.assertRaises(ValueError):
                self.recover()
        finally:
            self.db.rollback()

    def test_catalog_integrity_after_recovery(self):

        self.stage()
        self.recover()

        self.assertEqual(
            self.db.execute(
                "PRAGMA integrity_check"
            ).fetchone()[0],
            "ok",
        )

        self.assertEqual(
            self.db.execute(
                "PRAGMA foreign_key_check"
            ).fetchall(),
            [],
        )


if __name__ == "__main__":
    unittest.main()