"""Tests for durable archive operation preparation."""

import os
import sqlite3
import tempfile
import unittest

from contextlib import closing
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from wildlife_station.ingestion.file_snapshot import inspect_file

from wildlife_station.ingestion.qualification_policy import (
    TransferEvidence,
)

from wildlife_station.ingestion.qualification_store import (
    QUALIFICATION_VERSION,
)

from wildlife_station.ingestion.transfer_evidence import (
    FileTransferEvidence,
)

from wildlife_station.storage import archive_preparation as module

from wildlife_station.storage.archive_preparation import (
    ArchivePreparationState,
    prepare_archive_operation,
)

from wildlife_station.storage.archive_source_gate import (
    ArchiveSourceAssessment,
    ArchiveSourceState,
)

from wildlife_station.storage.archive_eligibility import (
    ArchiveEligibility,
    ArchiveEligibilityState,
)

from wildlife_station.storage.archive_journal import (
    ArchiveState,
    plan_archive,
    record_review,
)

from wildlife_station.storage.block_device import (
    BlockDeviceTopology,
    FilesystemIdentity,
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

from wildlife_station.storage.ingestion_readiness import (
    IngestionReadiness,
    ReadinessState,
)

from wildlife_station.storage.ingestion_source_identity import (
    IngestionSourceBinding,
)

from wildlife_station.storage.qualification_reader import (
    QualificationObservation,
)


class ArchivePreparationTests(unittest.TestCase):

    def setUp(self):

        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)

        self.root = Path(temporary.name)

        self.incoming = self.root / "incoming"
        self.incoming.mkdir()

        self.path = self.incoming / "video.mp4"
        self.data = b"ShadeFeed synthetic preparation"

        self.path.write_bytes(self.data)

        self.snapshot = inspect_file(self.path)

        self.identity = calculate_content_identity(
            self.path,
            self.snapshot,
        )

        self.database = self.root / "catalog.db"

        self.db = connect_catalog(self.database)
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
            "destination-uuid",
        )

        self.binding = IngestionSourceBinding(
            source_id=str(uuid4()),
            database_path=self.root / "ingestion.db",
            filesystem_uuid="source-uuid",
            inode=123,
            anchor_id=1,
            anchor_sha256="a" * 64,
        )

        observation = QualificationObservation(
            qualification_id=1,
            path=str(self.path),
            snapshot=self.snapshot,
            transfer_evidence="SUCCESS",
            received_bytes=self.snapshot.size,
            start_event_id=1,
            outcome_event_id=2,
            action="PROBE",
            status="METADATA_OK",
            qualification_version=QUALIFICATION_VERSION,
            created_at="2026-12-29T15:00:00Z",
            result_json="{}",
        )

        eligibility = ArchiveEligibility(
            path=self.path,
            state=ArchiveEligibilityState.CANDIDATE,
            reason="Verified candidate",
            snapshot=self.snapshot,
            observation=observation,
            transfer=FileTransferEvidence(
                evidence=TransferEvidence.SUCCESS,
                received_bytes=self.snapshot.size,
                start_event_id=1,
                outcome_event_id=2,
            ),
        )

        self.assessment = ArchiveSourceAssessment(
            path=self.path,
            source_id=self.binding.source_id,
            state=ArchiveSourceState.READY,
            reason="Verified source",
            readiness=IngestionReadiness(
                state=ReadinessState.READY,
                reason="Logs consumed",
            ),
            eligibility=eligibility,
            identity=self.identity,
        )

        patcher = patch.object(
            module,
            "assess_archive_source",
            return_value=self.assessment,
        )

        self.gate = patcher.start()
        self.addCleanup(patcher.stop)

        self.filesystem = FilesystemIdentity(
            filesystem_uuid="source-uuid",
            device_path=Path("/dev/test"),
            topology=BlockDeviceTopology(
                device=(
                    os.major(self.snapshot.device),
                    os.minor(self.snapshot.device),
                ),
                disk_device=(8, 0),
                kernel_name="test1",
                disk_name="test",
            ),
        )

        patcher = patch.object(
            module,
            "resolve_filesystem_uuid",
            return_value=self.filesystem,
        )

        self.resolver = patcher.start()
        self.addCleanup(patcher.stop)

    def prepare(self, db=None, **overrides):

        arguments = {
            "source_volume_id": "incoming",
            "destination_volume_id": "archive",
            "camera_id": "umbra",
            "incoming_root": self.incoming,
        }

        arguments.update(overrides)

        return prepare_archive_operation(
            self.db if db is None else db,
            self.binding,
            self.path,
            **arguments,
        )

    def counts(self):

        tables = (
            "contents",
            "recordings",
            "recording_locations",
            "recording_qualifications",
            "archive_operations",
            "archive_events",
        )

        return tuple(
            self.db.execute(
                f"SELECT COUNT(*) FROM {table}"
            ).fetchone()[0]
            for table in tables
        )

    def assert_empty(self):

        self.assertEqual(
            self.counts(),
            (0, 0, 0, 0, 0, 0),
        )

    def test_prepare_verified_recording(self):

        result = self.prepare()

        self.assertTrue(result.prepared)
        self.assertEqual(
            result.record.event.state,
            ArchiveState.PLANNED,
        )
        self.assertEqual(
            result.record.plan.expected_sha256,
            self.identity.sha256,
        )
        self.assertEqual(
            result.record.plan.source_snapshot,
            self.snapshot,
        )
        self.assertEqual(
            self.counts(),
            (1, 1, 1, 1, 1, 1),
        )

    def test_matching_discovered_snapshot(self):

        result = self.prepare(
            expected_snapshot=self.snapshot
        )

        self.assertTrue(result.prepared)

    def test_changed_discovered_snapshot_creates_no_records(self):

        previous = replace(
            self.snapshot,
            mtime_ns=self.snapshot.mtime_ns - 1,
        )

        result = self.prepare(
            expected_snapshot=previous
        )

        self.assertEqual(
            result.state,
            ArchivePreparationState.WAIT,
        )

        self.assert_empty()

    def test_invalid_discovered_snapshot_rejected(self):

        with self.assertRaises(ValueError):

            self.prepare(expected_snapshot="invalid")

        self.assert_empty()

    def test_existing_reservation_can_be_refreshed(self):

        first = self.prepare()

        second = self.prepare(
            allow_new_reservation=False
        )

        self.assertTrue(second.prepared)
        self.assertEqual(first.record, second.record)
        self.assertEqual(self.counts(), (1, 1, 1, 1, 1, 1))

    def test_refresh_only_does_not_create_reservation(self):

        result = self.prepare(
            allow_new_reservation=False
        )

        self.assertEqual(
            result.state,
            ArchivePreparationState.WAIT,
        )

        self.assertEqual(
            self.counts(),
            (1, 1, 1, 1, 0, 0),
        )

    def test_invalid_reservation_policy_rejected(self):

        with self.assertRaises(ValueError):

            self.prepare(allow_new_reservation=1)

        self.assert_empty()

    def test_original_recording_preserved(self):

        self.prepare()

        self.assertEqual(
            inspect_file(self.path),
            self.snapshot,
        )
        self.assertEqual(
            self.path.read_bytes(),
            self.data,
        )

        self.assertEqual(
            list(self.incoming.iterdir()),
            [self.path],
        )

    def test_archive_filename_is_recording_uuid(self):

        result = self.prepare()

        self.assertEqual(
            result.record.plan.destination_filename,
            f"{result.recording_id}.mp4",
        )

        original = self.db.execute(
            "SELECT original_filename FROM recordings"
        ).fetchone()[0]

        self.assertEqual(original, self.path.name)

    def test_repeated_preparation_is_idempotent(self):

        first = self.prepare()
        second = self.prepare()

        self.assertEqual(first, second)
        self.assertEqual(
            self.counts(),
            (1, 1, 1, 1, 1, 1),
        )

    def test_reopened_catalog_preserves_reservation(self):

        first = self.prepare()

        with closing(connect_catalog(self.database)) as db:

            second = self.prepare(db=db)

        self.assertEqual(first, second)

    def test_waiting_source_creates_no_records(self):

        self.gate.return_value = replace(
            self.assessment,
            state=ArchiveSourceState.WAIT,
            identity=None,
        )

        result = self.prepare()

        self.assertEqual(
            result.state,
            ArchivePreparationState.WAIT,
        )

        self.assert_empty()

    def test_uncertain_source_creates_no_records(self):

        self.gate.return_value = replace(
            self.assessment,
            state=ArchiveSourceState.REVIEW,
            identity=None,
        )

        result = self.prepare()

        self.assertEqual(
            result.state,
            ArchivePreparationState.REVIEW,
        )

        self.assert_empty()

    def test_missing_identity_requires_review(self):

        self.gate.return_value = replace(
            self.assessment,
            identity=None,
        )

        self.assertEqual(
            self.prepare().state,
            ArchivePreparationState.REVIEW,
        )

        self.assert_empty()

    def test_wrong_source_identifier_requires_review(self):

        self.gate.return_value = replace(
            self.assessment,
            source_id=str(uuid4()),
        )

        self.assertEqual(
            self.prepare().state,
            ArchivePreparationState.REVIEW,
        )

        self.assert_empty()

    def test_wrong_source_path_requires_review(self):

        self.gate.return_value = replace(
            self.assessment,
            path=self.incoming / "other.mp4",
        )

        self.assertEqual(
            self.prepare().state,
            ArchivePreparationState.REVIEW,
        )

        self.assert_empty()

    def test_missing_readiness_requires_review(self):

        self.gate.return_value = replace(
            self.assessment,
            readiness=None,
        )

        self.assertEqual(
            self.prepare().state,
            ArchivePreparationState.REVIEW,
        )

        self.assert_empty()

    def test_nonpositive_qualification_requires_review(self):

        eligibility = self.assessment.eligibility

        observation = replace(
            eligibility.observation,
            transfer_evidence="UNKNOWN",
        )

        self.gate.return_value = replace(
            self.assessment,
            eligibility=replace(
                eligibility,
                observation=observation,
            ),
        )

        self.assertEqual(
            self.prepare().state,
            ArchivePreparationState.REVIEW,
        )

        self.assert_empty()

    def test_same_logical_volume_rejected(self):

        result = self.prepare(
            destination_volume_id="incoming"
        )

        self.assertEqual(
            result.state,
            ArchivePreparationState.REVIEW,
        )

        self.gate.assert_not_called()
        self.assert_empty()

    def test_same_filesystem_uuid_rejected(self):

        with self.db:

            self.db.execute(
                """
                UPDATE storage_volumes
                SET filesystem_uuid = 'SOURCE-UUID'
                WHERE volume_id = 'archive'
                """
            )

        self.assertEqual(
            self.prepare().state,
            ArchivePreparationState.REVIEW,
        )

        self.gate.assert_not_called()
        self.assert_empty()

    def test_unknown_destination_rejected(self):

        result = self.prepare(
            destination_volume_id="unknown"
        )

        self.assertEqual(
            result.state,
            ArchivePreparationState.REVIEW,
        )

        self.assert_empty()

    def test_missing_destination_uuid_rejected(self):

        with self.db:

            self.db.execute(
                """
                UPDATE storage_volumes
                SET filesystem_uuid = NULL
                WHERE volume_id = 'archive'
                """
            )

        self.assertEqual(
            self.prepare().state,
            ArchivePreparationState.REVIEW,
        )

        self.assert_empty()

    def test_wrong_source_device_rejected(self):

        self.resolver.return_value = replace(
            self.filesystem,
            topology=replace(
                self.filesystem.topology,
                device=(999, 999),
            ),
        )

        self.assertEqual(
            self.prepare().state,
            ArchivePreparationState.REVIEW,
        )

        self.assert_empty()

    def test_unavailable_source_device_waits(self):

        self.resolver.side_effect = FileNotFoundError(
            "Missing filesystem"
        )

        self.assertEqual(
            self.prepare().state,
            ArchivePreparationState.WAIT,
        )

        self.assert_empty()

    def test_source_change_after_gate_waits(self):

        with self.path.open("ab") as stream:
            stream.write(b"changed")

        self.assertEqual(
            self.prepare().state,
            ArchivePreparationState.WAIT,
        )

        self.assert_empty()

    def test_missing_source_after_gate_waits(self):

        self.path.unlink()

        self.assertEqual(
            self.prepare().state,
            ArchivePreparationState.WAIT,
        )

        self.assert_empty()

    def test_readonly_catalog_rejected(self):

        self.db.execute("PRAGMA query_only = ON")

        with self.assertRaises(ValueError):
            self.prepare()

        self.assert_empty()

    def test_active_catalog_transaction_rejected(self):

        self.db.execute("BEGIN")

        try:

            with self.assertRaises(ValueError):
                self.prepare()

        finally:
            self.db.rollback()

        self.assert_empty()

    def test_camera_conflict_requires_review(self):

        register_recording(
            self.db,
            volume_id="incoming",
            camera_id="different-camera",
            relative_path=self.path.name,
            identity=self.identity,
        )

        result = self.prepare()

        self.assertEqual(
            result.state,
            ArchivePreparationState.REVIEW,
        )

        self.assertEqual(
            self.counts(),
            (1, 1, 1, 0, 0, 0),
        )

    def test_interrupted_linkage_can_resume(self):

        with patch.object(
            module,
            "link_qualification",
            side_effect=sqlite3.OperationalError(
                "Simulated interruption"
            ),
        ):

            first = self.prepare()

        self.assertEqual(
            first.state,
            ArchivePreparationState.WAIT,
        )

        self.assertEqual(
            self.counts(),
            (1, 1, 1, 0, 0, 0),
        )

        second = self.prepare()

        self.assertTrue(second.prepared)

        self.assertEqual(
            first.recording_id,
            second.recording_id,
        )

        self.assertEqual(
            self.counts(),
            (1, 1, 1, 1, 1, 1),
        )

    def test_interrupted_planning_can_resume(self):

        with patch.object(
            module,
            "plan_archive",
            side_effect=sqlite3.OperationalError(
                "Simulated interruption"
            ),
        ):

            first = self.prepare()

        self.assertEqual(
            first.state,
            ArchivePreparationState.WAIT,
        )

        self.assertEqual(
            self.counts(),
            (1, 1, 1, 1, 0, 0),
        )

        second = self.prepare()

        self.assertTrue(second.prepared)

        self.assertEqual(
            first.qualification_link_id,
            second.qualification_link_id,
        )

        self.assertEqual(
            self.counts(),
            (1, 1, 1, 1, 1, 1),
        )

    def test_existing_custom_reservation_is_reused(self):

        registration = register_recording(
            self.db,
            volume_id="incoming",
            camera_id="umbra",
            relative_path=self.path.name,
            identity=self.identity,
        )

        existing = plan_archive(
            self.db,
            operation_id=str(uuid4()),
            recording_id=registration.recording_id,
            destination_volume_id="archive",
            destination_filename="custom.mp4",
        )

        result = self.prepare()

        self.assertTrue(result.prepared)
        self.assertEqual(result.record, existing)

        self.assertEqual(
            self.counts(),
            (1, 1, 1, 1, 1, 1),
        )

    def test_existing_review_is_preserved(self):

        first = self.prepare()

        review = record_review(
            self.db,
            first.record.plan.operation_id,
            "Manual review required",
        )

        second = self.prepare()

        self.assertEqual(
            second.state,
            ArchivePreparationState.REVIEW,
        )

        self.assertEqual(second.record, review)

        self.assertEqual(
            self.counts(),
            (1, 1, 1, 1, 1, 2),
        )

    def test_distinct_destinations_have_distinct_operations(self):

        first = self.prepare()

        register_volume(
            self.db,
            "backup",
            "Backup",
            "backup-uuid",
        )

        second = self.prepare(
            destination_volume_id="backup"
        )

        self.assertTrue(second.prepared)

        self.assertEqual(
            first.recording_id,
            second.recording_id,
        )

        self.assertNotEqual(
            first.record.plan.operation_id,
            second.record.plan.operation_id,
        )

        self.assertEqual(
            self.counts(),
            (1, 1, 1, 1, 2, 2),
        )

    def test_catalog_integrity_after_preparation(self):

        self.prepare()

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

        self.assertFalse(self.db.in_transaction)


if __name__ == "__main__":
    unittest.main()
