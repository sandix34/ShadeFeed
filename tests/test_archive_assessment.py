"""Tests for volume-bound archive operation assessment."""

import os
import tempfile
import unittest

from dataclasses import replace
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from wildlife_station.ingestion.file_snapshot import inspect_file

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
    plan_archive,
    record_staged,
    record_published,
    record_review,
)
from wildlife_station.storage.archive_assessment import (
    ArchiveAssessmentError,
    assess_archive_operation,
)
from wildlife_station.storage.archive_evidence import (
    inspect_archive_evidence,
)
from wildlife_station.storage.archive_reconciliation import (
    ReconciliationAction,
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


MODULE = "wildlife_station.storage.archive_assessment"
ACCESS = "wildlife_station.storage.volume_access"


class ArchiveAssessmentTests(unittest.TestCase):

    def setUp(self):

        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)

        self.root = Path(directory.name)

        self.destination = self.root / "archive"
        self.destination.mkdir()

        self.source = self.root / "original.mp4"
        self.source.write_bytes(
            b"ShadeFeed synthetic assessment data"
        )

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

    def assess(self):

        with open_verified_volume(self.spec) as handle:
            return assess_archive_operation(
                self.db,
                handle,
                self.operation_id,
            )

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

    def test_correct_volume_binding(self):

        result = self.assess()

        self.assertEqual(
            result.filesystem_uuid, "test-uuid"
        )
        self.assertEqual(
            result.mount_id,
            self.report.mount.mount_id,
        )
        self.assertEqual(
            result.device,
            self.report.mount.device,
        )

    def test_planned_operation_assessment(self):

        result = self.assess()

        self.assertEqual(
            result.decision.action,
            ReconciliationAction.START_STAGING,
        )

    def test_unrecorded_staging_assessment(self):

        self.stage()

        result = self.assess()

        self.assertEqual(
            result.decision.action,
            ReconciliationAction.VERIFY_STAGED,
        )

    def test_recorded_staging_assessment(self):

        staged = self.stage()
        record_staged(self.db, staged)

        result = self.assess()

        self.assertEqual(
            result.decision.action,
            ReconciliationAction.RESUME_PUBLICATION,
        )

    def test_unrecorded_publication_assessment(self):

        staged = self.stage()
        record_staged(self.db, staged)

        self.publish(staged)

        result = self.assess()

        self.assertEqual(
            result.decision.action,
            ReconciliationAction.VERIFY_PUBLISHED,
        )

    def test_recorded_publication_assessment(self):

        staged = self.stage()
        record_staged(self.db, staged)

        published = self.publish(staged)
        record_published(self.db, published)

        result = self.assess()

        self.assertEqual(
            result.decision.action,
            ReconciliationAction.CONFIRM_PUBLISHED,
        )

    def test_unknown_operation_rejected(self):

        with open_verified_volume(self.spec) as handle:

            with self.assertRaises(
                ArchiveAssessmentError
            ):
                assess_archive_operation(
                    self.db,
                    handle,
                    str(uuid4()),
                )

    def test_missing_destination_uuid_rejected(self):

        self.db.execute(
            """
            UPDATE storage_volumes
            SET filesystem_uuid = NULL
            WHERE volume_id = 'archive'
            """
        )
        self.db.commit()

        with self.assertRaises(ArchiveAssessmentError):
            self.assess()

    def test_wrong_volume_rejected_before_inspection(self):

        self.db.execute(
            """
            UPDATE storage_volumes
            SET filesystem_uuid = 'different-uuid'
            WHERE volume_id = 'archive'
            """
        )
        self.db.commit()

        with patch(
            MODULE + ".inspect_archive_evidence"
        ) as inspection:

            with self.assertRaises(
                ArchiveAssessmentError
            ):
                self.assess()

        inspection.assert_not_called()

    def test_unregistered_destination_rejected(self):

        invalid = replace(
            self.planned,
            plan=replace(
                self.planned.plan,
                destination_volume_id="unknown",
            ),
        )

        with patch(
            MODULE + ".read_archive_record",
            return_value=invalid,
        ):
            with self.assertRaises(
                ArchiveAssessmentError
            ):
                self.assess()

    def test_source_volume_as_destination_rejected(self):

        invalid = replace(
            self.planned,
            plan=replace(
                self.planned.plan,
                destination_volume_id="incoming",
            ),
        )

        with patch(
            MODULE + ".read_archive_record",
            return_value=invalid,
        ):
            with self.assertRaises(
                ArchiveAssessmentError
            ):
                self.assess()

    def test_journal_changes_during_assessment(self):

        def change_journal(handle, plan):

            evidence = inspect_archive_evidence(
                handle, plan
            )

            record_review(
                self.db,
                self.operation_id,
                "Simulated concurrent journal change",
            )

            return evidence

        with patch(
            MODULE + ".inspect_archive_evidence",
            side_effect=change_journal,
        ):
            with self.assertRaises(
                ArchiveAssessmentError
            ):
                self.assess()

    def test_catalog_uuid_changes_during_assessment(self):

        def change_uuid(handle, plan):

            evidence = inspect_archive_evidence(
                handle, plan
            )

            self.db.execute(
                """
                UPDATE storage_volumes
                SET filesystem_uuid = 'changed-uuid'
                WHERE volume_id = 'archive'
                """
            )
            self.db.commit()

            return evidence

        with patch(
            MODULE + ".inspect_archive_evidence",
            side_effect=change_uuid,
        ):
            with self.assertRaises(
                ArchiveAssessmentError
            ):
                self.assess()

    def test_source_snapshot_changes_during_assessment(self):

        def change_source(handle, plan):

            evidence = inspect_archive_evidence(
                handle, plan
            )

            self.db.execute(
                """
                UPDATE recording_locations
                SET inode = inode + 1
                WHERE location_id = ?
                """,
                (plan.source_location_id,),
            )
            self.db.commit()

            return evidence

        with patch(
            MODULE + ".inspect_archive_evidence",
            side_effect=change_source,
        ):
            with self.assertRaises(
                ArchiveAssessmentError
            ):
                self.assess()

    def test_volume_unavailable_before_assessment(self):

        with open_verified_volume(self.spec) as handle:

            self.inspector.return_value = VolumeReport(
                VolumeState.NOT_MOUNTED,
                "Removed volume",
            )

            with self.assertRaises(VolumeAccessError):

                assess_archive_operation(
                    self.db,
                    handle,
                    self.operation_id,
                )

    def test_volume_removed_during_assessment(self):

        def remove_volume(handle, plan):

            evidence = inspect_archive_evidence(
                handle, plan
            )

            self.inspector.return_value = VolumeReport(
                VolumeState.NOT_MOUNTED,
                "Removed volume",
            )

            return evidence

        with patch(
            MODULE + ".inspect_archive_evidence",
            side_effect=remove_volume,
        ):
            with self.assertRaises(VolumeAccessError):
                self.assess()

    def test_volume_identity_changes_during_assessment(self):

        def replace_volume(handle, plan):

            evidence = inspect_archive_evidence(
                handle, plan
            )

            self.inspector.return_value = replace(
                self.report,
                identity=replace(
                    self.report.identity,
                    filesystem_uuid="replacement-uuid",
                ),
            )

            return evidence

        with patch(
            MODULE + ".inspect_archive_evidence",
            side_effect=replace_volume,
        ):
            with self.assertRaises(VolumeAccessError):
                self.assess()

    def test_missing_physical_identity_rejected(self):

        with open_verified_volume(self.spec) as handle:

            with patch.object(
                handle,
                "revalidate",
                return_value=replace(
                    self.report,
                    identity=None,
                ),
            ):
                with self.assertRaises(
                    ArchiveAssessmentError
                ):
                    assess_archive_operation(
                        self.db,
                        handle,
                        self.operation_id,
                    )

    def test_inconsistent_physical_device_rejected(self):

        invalid = replace(
            self.report,
            identity=replace(
                self.report.identity,
                topology=replace(
                    self.report.identity.topology,
                    device=(99, 99),
                ),
            ),
        )

        with open_verified_volume(self.spec) as handle:

            with patch.object(
                handle,
                "revalidate",
                return_value=invalid,
            ):
                with self.assertRaises(
                    ArchiveAssessmentError
                ):
                    assess_archive_operation(
                        self.db,
                        handle,
                        self.operation_id,
                    )

    def test_protected_handle_required(self):

        with self.assertRaises(ValueError):

            assess_archive_operation(
                self.db,
                None,
                self.operation_id,
            )

    def test_closed_handle_rejected(self):

        with open_verified_volume(self.spec) as handle:
            pass

        with self.assertRaises(VolumeAccessError):

            assess_archive_operation(
                self.db,
                handle,
                self.operation_id,
            )

    def test_active_catalog_transaction_rejected(self):

        self.db.execute("BEGIN")

        try:
            with self.assertRaises(ValueError):
                self.assess()
        finally:
            self.db.rollback()

    def test_uninitialized_catalog_rejected(self):

        empty = connect_catalog(":memory:")
        self.addCleanup(empty.close)

        with open_verified_volume(self.spec) as handle:

            with self.assertRaises(ValueError):

                assess_archive_operation(
                    empty,
                    handle,
                    self.operation_id,
                )

    def test_assessment_is_read_only(self):

        staged = self.stage()
        record_staged(self.db, staged)

        tables = (
            "storage_volumes",
            "recordings",
            "recording_locations",
            "archive_operations",
            "archive_events",
        )

        before = {
            table: self.db.execute(
                f"SELECT * FROM {table}"
            ).fetchall()
            for table in tables
        }

        source_before = inspect_file(self.source)
        temporary_before = inspect_file(self.temporary)

        self.assess()

        after = {
            table: self.db.execute(
                f"SELECT * FROM {table}"
            ).fetchall()
            for table in tables
        }

        self.assertEqual(before, after)

        self.assertEqual(
            source_before,
            inspect_file(self.source),
        )
        self.assertEqual(
            temporary_before,
            inspect_file(self.temporary),
        )

        self.assertFalse(self.db.in_transaction)


if __name__ == "__main__":
    unittest.main()