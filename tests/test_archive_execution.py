"""Integration tests for recoverable archive execution."""

import fcntl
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

from wildlife_station.storage import archive_execution as module
from wildlife_station.storage import archive_preparation as preparation

from wildlife_station.storage.archive_execution import (
    ArchiveExecutionState,
    execute_archive_step,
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
    read_archive_record,
    record_review,
)

from wildlife_station.storage.archive_reconciliation import (
    ReconciliationAction,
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
)

from wildlife_station.storage.content_identity import (
    calculate_content_identity,
)

from wildlife_station.storage.disk_capacity import DiskCapacity

from wildlife_station.storage.ingestion_readiness import (
    IngestionReadiness,
    ReadinessState,
)

from wildlife_station.storage.ingestion_source_identity import (
    IngestionSourceBinding,
)

from wildlife_station.storage.mount_info import parse_mount_line

from wildlife_station.storage.qualification_reader import (
    QualificationObservation,
)

from wildlife_station.storage.volume_guard import (
    VolumeReport,
    VolumeSpec,
    VolumeState,
)

from wildlife_station.storage.volume_access import (
    open_verified_volume,
    read_descriptor_mount_id,
)

from wildlife_station.storage.verified_copy import (
    stage_recording_copy,
)

from wildlife_station.storage.archive_publication import (
    publish_staged_copy,
)


ACCESS = "wildlife_station.storage.volume_access"


class ArchiveExecutionTests(unittest.TestCase):

    def setUp(self):

        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)

        self.root = Path(temporary.name)

        self.incoming = self.root / "incoming"
        self.incoming.mkdir()

        self.destination = self.root / "archive"
        self.destination.mkdir(mode=0o700)

        self.path = self.incoming / "video.mp4"

        self.data = b"ShadeFeed synthetic archive data"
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

        self.source = ArchiveSourceAssessment(
            path=self.path,
            source_id=self.binding.source_id,
            state=ArchiveSourceState.READY,
            reason="Verified source",
            readiness=IngestionReadiness(
                state=ReadinessState.READY,
                reason="Logs consumed",
            ),
            eligibility=ArchiveEligibility(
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
            ),
            identity=self.identity,
        )

        info = self.destination.stat()

        device = (
            os.major(info.st_dev),
            os.minor(info.st_dev),
        )

        topology = BlockDeviceTopology(
            device=device,
            disk_device=(8, 0),
            kernel_name="test1",
            disk_name="test",
        )

        self.source_filesystem = FilesystemIdentity(
            filesystem_uuid="source-uuid",
            device_path=Path("/dev/test-source"),
            topology=topology,
        )

        patcher = patch.object(
            preparation,
            "resolve_filesystem_uuid",
            return_value=self.source_filesystem,
        )

        self.resolver = patcher.start()
        self.addCleanup(patcher.stop)

        with patch.object(
            preparation,
            "assess_archive_source",
            return_value=self.source,
        ):

            prepared = preparation.prepare_archive_operation(
                self.db,
                self.binding,
                self.path,
                source_volume_id="incoming",
                destination_volume_id="archive",
                camera_id="umbra",
                incoming_root=self.incoming,
            )

        self.assertTrue(prepared.prepared)

        self.record = prepared.record
        self.operation_id = self.record.plan.operation_id

        self.temporary_file = (
            self.destination
            / self.record.plan.temporary_name
        )

        self.final_file = (
            self.destination
            / self.record.plan.destination_filename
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

        physical = FilesystemIdentity(
            filesystem_uuid="destination-uuid",
            device_path=Path("/dev/test-destination"),
            topology=topology,
        )

        self.spec = VolumeSpec(
            self.destination,
            "destination-uuid",
        )

        self.report = VolumeReport(
            state=VolumeState.READY,
            reason="Simulated protected destination",
            mount=mount,
            identity=physical,
            capacity=DiskCapacity(
                device_id=info.st_dev,
                total_bytes=1000000,
                free_bytes=900000,
                available_bytes=800000,
                read_only=False,
            ),
        )

        patcher = patch(
            ACCESS + ".inspect_volume",
            return_value=self.report,
        )

        self.inspector = patcher.start()
        self.addCleanup(patcher.stop)

        patcher = patch.object(
            module,
            "assess_archive_source",
            return_value=self.source,
        )

        self.gate = patcher.start()
        self.addCleanup(patcher.stop)

    def execute(self, db=None):

        with open_verified_volume(self.spec) as handle:

            return execute_archive_step(
                self.db if db is None else db,
                handle,
                self.binding,
                self.operation_id,
                incoming_root=self.incoming,
            )

    def current(self):

        return read_archive_record(
            self.db,
            self.operation_id,
        )

    def event_count(self):

        return self.db.execute(
            "SELECT COUNT(*) FROM archive_events"
        ).fetchone()[0]

    def location_count(self):

        return self.db.execute(
            "SELECT COUNT(*) FROM recording_locations"
        ).fetchone()[0]

    def assert_original(self):

        self.assertEqual(
            inspect_file(self.path),
            self.snapshot,
        )

        self.assertEqual(
            self.path.read_bytes(),
            self.data,
        )

    def assert_planned(self):

        self.assertEqual(
            self.current().event.state,
            ArchiveState.PLANNED,
        )

        self.assertEqual(self.event_count(), 1)

        self.assertEqual(self.location_count(), 1)

        self.assert_original()

    def physical_stage(self):

        with open_verified_volume(self.spec) as handle:

            return stage_recording_copy(
                handle,
                self.path,
                self.identity,
                self.operation_id,
            )

    def test_complete_execution(self):

        first = self.execute()

        self.assertEqual(
            first.state,
            ArchiveExecutionState.ADVANCED,
        )

        self.assertEqual(
            first.record.event.state,
            ArchiveState.STAGED,
        )

        self.assertTrue(self.temporary_file.exists())
        self.assertFalse(self.final_file.exists())

        second = self.execute()

        self.assertEqual(
            second.record.event.state,
            ArchiveState.PUBLISHED,
        )

        self.assertTrue(self.final_file.exists())
        self.assertEqual(self.location_count(), 1)

        third = self.execute()

        self.assertTrue(third.complete)
        self.assertEqual(third.location.status, "CREATED")
        self.assertEqual(self.location_count(), 2)
        self.assertEqual(self.event_count(), 3)

        self.assertEqual(
            self.final_file.read_bytes(),
            self.data,
        )

        self.assertEqual(
            self.final_file.stat().st_ino,
            self.temporary_file.stat().st_ino,
        )

        self.assert_original()

    def test_complete_execution_is_idempotent(self):

        self.execute()
        self.execute()
        first = self.execute()
        second = self.execute()

        self.assertTrue(first.complete)
        self.assertTrue(second.complete)

        self.assertEqual(
            first.location.location_id,
            second.location.location_id,
        )

        self.assertEqual(second.location.status, "UNCHANGED")
        self.assertEqual(self.event_count(), 3)
        self.assertEqual(self.location_count(), 2)

    def test_complete_execution_after_durable_cleanup(self):

        from wildlife_station.storage.archive_cleanup_execution import (
            execute_archive_cleanup_step,
        )
        from wildlife_station.storage.archive_reconciliation import (
            ReconciliationAction,
        )

        self.execute()
        self.execute()
        first = self.execute()

        self.assertTrue(first.complete)

        events = self.event_count()
        locations = self.location_count()

        for _ in range(4):
            with open_verified_volume(self.spec) as handle:
                cleanup = execute_archive_cleanup_step(
                    self.db,
                    handle,
                    self.operation_id,
                )

            if cleanup.complete:
                break

        self.assertTrue(cleanup.complete, cleanup.reason)

        for _ in range(2):
            retry = self.execute()

            self.assertTrue(retry.complete, retry.reason)
            self.assertEqual(
                retry.action,
                ReconciliationAction.CONFIRM_CLEANED,
            )
            self.assertEqual(retry.location.status, "UNCHANGED")
            self.assertEqual(
                retry.location.location_id,
                first.location.location_id,
            )

        self.assertEqual(self.event_count(), events)
        self.assertEqual(self.location_count(), locations)
        self.assert_original()

    def test_storage_cycle_archive_and_cleanup(self):

        from wildlife_station.storage import storage_orchestrator as orchestrator
        from wildlife_station.storage.archive_batch_preparation import (
            ArchiveBatchReport,
            ArchiveBatchState,
        )
        from wildlife_station.storage.archive_discovery import (
            ArchiveDiscoveryReport,
            DiscoveryState,
        )

        batch = ArchiveBatchReport(
            state=ArchiveBatchState.IDLE,
            reason="No additional recordings",
            discovery=ArchiveDiscoveryReport(
                state=DiscoveryState.READY,
                reason="Synthetic discovery",
            ),
            attempts=(),
            duration_seconds=0.1,
        )

        policy = orchestrator.StorageCyclePolicy(
            max_execution_operations=1,
            max_cleanup_operations=1,
            max_preparation_operations=1,
        )

        reports = []

        with patch.object(
            orchestrator, "inspect_volume",
            return_value=self.report,
        ), patch.object(
            orchestrator, "prepare_archive_batch",
            return_value=batch,
        ):

            for _ in range(8):

                with closing(connect_catalog(self.database)) as db:

                    result = orchestrator.run_storage_cycle(
                        db,
                        self.binding,
                        self.spec,
                        source_volume_id="incoming",
                        destination_volume_id="archive",
                        camera_id="umbra",
                        incoming_root=self.incoming,
                        policy=policy,
                        persist_cursor=False,
                        clock=lambda: 1000,
                    )

                reports.append(result)

                self.assertIn(
                    result.state,
                    (
                        orchestrator.StorageCycleState.FINISHED,
                        orchestrator.StorageCycleState.IDLE,
                    ),
                    result.reason,
                )

                if result.state == orchestrator.StorageCycleState.IDLE:
                    break

        self.assertEqual(
            result.state,
            orchestrator.StorageCycleState.IDLE,
        )

        self.assertTrue(any(r.executed_count for r in reports))
        self.assertTrue(any(r.cleanup_attempted_count for r in reports))

        self.assertTrue(any(
            r.cleanup is not None
            and r.cleanup.restored_cursor is not None
            for r in reports
        ))

        self.assertEqual(result.queue_after.complete_count, 1)
        self.assertEqual(result.queue_after.cleanup_pending_count, 0)
        self.assertFalse(self.temporary_file.exists())
        self.assertEqual(self.final_file.read_bytes(), self.data)
        self.assertEqual(self.event_count(), 3)
        self.assertEqual(self.location_count(), 2)
        self.assert_original()

        self.assertEqual(
            self.db.execute("PRAGMA integrity_check").fetchone()[0],
            "ok",
        )

        self.assertEqual(
            self.db.execute("PRAGMA foreign_key_check").fetchall(),
            [],
        )

    def test_restart_between_steps(self):

        self.execute()

        with closing(connect_catalog(self.database)) as db:

            published = self.execute(db=db)

        self.assertEqual(
            published.record.event.state,
            ArchiveState.PUBLISHED,
        )

        with closing(connect_catalog(self.database)) as db:

            completed = self.execute(db=db)

        self.assertTrue(completed.complete)
        self.assertEqual(self.event_count(), 3)
        self.assert_original()

    def test_recover_unrecorded_staging(self):

        self.physical_stage()
        self.assert_planned()

        result = self.execute()

        self.assertEqual(
            result.action,
            ReconciliationAction.VERIFY_STAGED,
        )

        self.assertEqual(
            result.record.event.state,
            ArchiveState.STAGED,
        )

        self.assertEqual(self.event_count(), 2)
        self.assertFalse(self.final_file.exists())
        self.assert_original()

    def test_recover_unrecorded_publication(self):

        self.execute()

        current = self.current()

        staged = module.StagedCopy(
            operation_id=self.operation_id,
            temporary_name=current.plan.temporary_name,
            sha256=self.identity.sha256,
            source_path=self.path,
            source_snapshot=self.snapshot,
            staged_snapshot=current.event.snapshot,
        )

        with open_verified_volume(self.spec) as handle:

            publish_staged_copy(
                handle,
                staged,
                current.plan.destination_filename,
            )

        result = self.execute()

        self.assertEqual(
            result.action,
            ReconciliationAction.VERIFY_PUBLISHED,
        )

        self.assertEqual(
            result.record.event.state,
            ArchiveState.PUBLISHED,
        )

        self.assertEqual(self.event_count(), 3)
        self.assertEqual(self.location_count(), 1)

    def test_valid_partial_copy_resumes(self):

        self.temporary_file.write_bytes(self.data[:10])
        self.temporary_file.chmod(0o600)
        inode = self.temporary_file.stat().st_ino

        result = self.execute()

        self.assertEqual(
            result.action, ReconciliationAction.VERIFY_PARTIAL_STAGING
        )
        self.assertEqual(result.record.event.state, ArchiveState.STAGED)
        self.assertEqual(self.temporary_file.stat().st_ino, inode)
        self.assertEqual(self.temporary_file.read_bytes(), self.data)

        self.execute()
        self.assertTrue(self.execute().complete)
        self.assertEqual(self.event_count(), 3)
        self.assertEqual(self.location_count(), 2)
        self.assert_original()

    def test_empty_partial_copy_resumes(self):

        self.temporary_file.write_bytes(b"")
        self.temporary_file.chmod(0o600)

        result = self.execute()

        self.assertEqual(
            result.action, ReconciliationAction.VERIFY_PARTIAL_STAGING
        )
        self.assertEqual(result.record.event.state, ArchiveState.STAGED)
        self.assertEqual(self.temporary_file.read_bytes(), self.data)

    def test_waiting_source_blocks_partial_resume(self):

        partial = self.data[:10]
        self.temporary_file.write_bytes(partial)
        self.temporary_file.chmod(0o600)

        self.gate.return_value = replace(
            self.source,
            state=ArchiveSourceState.WAIT,
            reason="Source temporarily unavailable",
        )

        result = self.execute()

        self.assertEqual(result.state, ArchiveExecutionState.WAIT)
        self.assertEqual(self.temporary_file.read_bytes(), partial)
        self.assert_planned()

    def test_partial_copy_requires_review(self):

        self.temporary_file.write_bytes(b"partial")

        result = self.execute()

        self.assertEqual(
            result.state,
            ArchiveExecutionState.REVIEW,
        )

        self.assertEqual(
            self.temporary_file.read_bytes(),
            b"partial",
        )

        self.assert_planned()

    def test_unexpected_final_name_requires_review(self):

        self.final_file.write_bytes(b"existing file")

        result = self.execute()

        self.assertEqual(
            result.state,
            ArchiveExecutionState.REVIEW,
        )

        self.assertEqual(
            self.final_file.read_bytes(),
            b"existing file",
        )

        self.assert_planned()

    def test_wrong_volume_rejected(self):

        with self.db:

            self.db.execute(
                """
                UPDATE storage_volumes
                SET filesystem_uuid = 'wrong-uuid'
                WHERE volume_id = 'archive'
                """
            )

        result = self.execute()

        self.assertEqual(
            result.state,
            ArchiveExecutionState.REVIEW,
        )

        self.gate.assert_not_called()
        self.assert_planned()

    def test_waiting_source_blocks_copy(self):

        self.gate.return_value = replace(
            self.source,
            state=ArchiveSourceState.WAIT,
            identity=None,
        )

        self.assertEqual(
            self.execute().state,
            ArchiveExecutionState.WAIT,
        )

        self.assertFalse(self.temporary_file.exists())
        self.assert_planned()

    def test_uncertain_source_blocks_copy(self):

        self.gate.return_value = replace(
            self.source,
            state=ArchiveSourceState.REVIEW,
            identity=None,
        )

        self.assertEqual(
            self.execute().state,
            ArchiveExecutionState.REVIEW,
        )

        self.assertFalse(self.temporary_file.exists())
        self.assert_planned()

    def test_wrong_source_hash_blocks_execution(self):

        self.gate.return_value = replace(
            self.source,
            identity=replace(
                self.identity,
                sha256="f" * 64,
            ),
        )

        self.assertEqual(
            self.execute().state,
            ArchiveExecutionState.REVIEW,
        )

        self.assertFalse(self.temporary_file.exists())
        self.assert_planned()

    def test_new_unlinked_qualification_waits(self):

        eligibility = self.source.eligibility

        self.gate.return_value = replace(
            self.source,
            eligibility=replace(
                eligibility,
                observation=replace(
                    eligibility.observation,
                    qualification_id=2,
                ),
            ),
        )

        self.assertEqual(
            self.execute().state,
            ArchiveExecutionState.WAIT,
        )

        self.assertFalse(self.temporary_file.exists())
        self.assert_planned()

    def test_conflicting_qualification_link_rejected(self):

        with self.db:

            self.db.execute(
                """
                UPDATE recording_qualifications
                SET result_json = '{"changed": true}'
                """
            )

        self.assertEqual(
            self.execute().state,
            ArchiveExecutionState.REVIEW,
        )

        self.assert_planned()

    def test_wrong_ingestion_binding_rejected(self):

        self.gate.return_value = replace(
            self.source,
            source_id=str(uuid4()),
        )

        self.assertEqual(
            self.execute().state,
            ArchiveExecutionState.REVIEW,
        )

        self.assert_planned()

    def test_wrong_source_filesystem_rejected(self):

        self.resolver.return_value = replace(
            self.source_filesystem,
            topology=replace(
                self.source_filesystem.topology,
                device=(999, 999),
            ),
        )

        self.assertEqual(
            self.execute().state,
            ArchiveExecutionState.REVIEW,
        )

        self.assert_planned()

    def test_source_change_after_gate_waits(self):

        with self.path.open("ab") as stream:
            stream.write(b"changed")

        self.assertEqual(
            self.execute().state,
            ArchiveExecutionState.WAIT,
        )

        self.assertFalse(self.temporary_file.exists())
        self.assertEqual(self.event_count(), 1)

    def test_copy_io_failure_waits(self):

        with patch.object(
            module,
            "stage_recording_copy",
            side_effect=OSError("Simulated copy failure"),
        ):

            result = self.execute()

        self.assertEqual(
            result.state,
            ArchiveExecutionState.WAIT,
        )

        self.assert_planned()

    def test_staging_journal_failure_is_recoverable(self):

        with patch.object(
            module,
            "record_staged",
            side_effect=sqlite3.OperationalError(
                "Simulated journal failure"
            ),
        ):

            result = self.execute()

        self.assertEqual(
            result.state,
            ArchiveExecutionState.WAIT,
        )

        self.assertTrue(self.temporary_file.exists())
        self.assert_planned()

        recovered = self.execute()

        self.assertEqual(
            recovered.action,
            ReconciliationAction.VERIFY_STAGED,
        )

        self.assertEqual(
            recovered.record.event.state,
            ArchiveState.STAGED,
        )

    def test_publication_journal_failure_is_recoverable(self):

        self.execute()

        with patch.object(
            module,
            "record_published",
            side_effect=sqlite3.OperationalError(
                "Simulated journal failure"
            ),
        ):

            result = self.execute()

        self.assertEqual(
            result.state,
            ArchiveExecutionState.WAIT,
        )

        self.assertTrue(self.final_file.exists())

        self.assertEqual(
            self.current().event.state,
            ArchiveState.STAGED,
        )

        recovered = self.execute()

        self.assertEqual(
            recovered.record.event.state,
            ArchiveState.PUBLISHED,
        )

        self.assertEqual(self.event_count(), 3)

    def test_registration_failure_can_resume(self):

        self.execute()
        self.execute()

        with patch.object(
            module,
            "register_archive_location",
            side_effect=sqlite3.OperationalError(
                "Simulated registration failure"
            ),
        ):

            result = self.execute()

        self.assertEqual(
            result.state,
            ArchiveExecutionState.WAIT,
        )

        self.assertEqual(self.location_count(), 1)

        self.assertTrue(self.execute().complete)

        self.assertEqual(self.location_count(), 2)
        self.assertEqual(self.event_count(), 3)

    def test_existing_review_blocks_execution(self):

        record_review(
            self.db,
            self.operation_id,
            "Manual review required",
        )

        result = self.execute()

        self.assertEqual(
            result.state,
            ArchiveExecutionState.REVIEW,
        )

        self.assertEqual(
            result.action,
            ReconciliationAction.HOLD_REVIEW,
        )

        self.gate.assert_not_called()
        self.assertFalse(self.temporary_file.exists())

    def test_concurrent_volume_lock_blocks_execution(self):

        fd = os.open(
            self.destination,
            os.O_RDONLY | os.O_DIRECTORY,
        )

        try:

            fcntl.flock(
                fd,
                fcntl.LOCK_EX | fcntl.LOCK_NB,
            )

            result = self.execute()

        finally:
            os.close(fd)

        self.assertEqual(
            result.state,
            ArchiveExecutionState.WAIT,
        )

        self.gate.assert_not_called()
        self.assert_planned()

    def test_lock_released_after_wait(self):

        self.gate.return_value = replace(
            self.source,
            state=ArchiveSourceState.WAIT,
            identity=None,
        )

        self.execute()

        self.gate.return_value = self.source

        result = self.execute()

        self.assertEqual(
            result.record.event.state,
            ArchiveState.STAGED,
        )

    def test_capacity_reserve_blocks_staging(self):

        self.inspector.return_value = replace(
            self.report,
            capacity=replace(
                self.report.capacity,
                available_bytes=50001,
            ),
        )

        result = self.execute()

        self.assertEqual(
            result.state,
            ArchiveExecutionState.WAIT,
        )

        self.assertFalse(self.temporary_file.exists())
        self.assert_planned()

    def test_catalog_integrity_after_execution(self):

        self.execute()
        self.execute()
        self.execute()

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
        self.assert_original()


if __name__ == "__main__":
    unittest.main()
