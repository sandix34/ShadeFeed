"""Tests for bounded and recoverable archive scheduling."""

import fcntl
import os
import sqlite3
import tempfile
import unittest

from contextlib import closing, contextmanager
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock, patch
from uuid import uuid4

from wildlife_station.ingestion.file_snapshot import FileSnapshot

from wildlife_station.storage import archive_scheduler as module

from wildlife_station.storage.archive_scheduler import (
    ArchiveCycleState,
    run_archive_cycle,
)

from wildlife_station.storage.archive_execution import (
    ArchiveExecutionResult,
    ArchiveExecutionState,
)

from wildlife_station.storage.archive_retry_policy import (
    RetryDecision,
    ArchiveRetryStatus,
)

from wildlife_station.storage.archive_retry_store import (
    ArchiveRetryStoreError,
    inspect_archive_retry,
)

from wildlife_station.storage.archive_journal import (
    read_archive_record,
    plan_archive,
    record_staged,
    record_published,
    ArchiveState,
)

from wildlife_station.storage.archive_publication import (
    PublishedCopy,
)

from wildlife_station.storage.archive_location_store import (
    ArchiveLocationResult,
)

from wildlife_station.storage.verified_copy import StagedCopy

from wildlife_station.storage.catalog_store import (
    connect_catalog,
    initialize_catalog,
)

from wildlife_station.storage.catalog_registration import (
    register_volume,
    register_recording,
)

from wildlife_station.storage.content_identity import (
    ContentIdentity,
)

from wildlife_station.storage.volume_guard import VolumeSpec

from wildlife_station.storage.volume_access import VolumeAccessError


class ArchiveSchedulerTests(unittest.TestCase):

    def setUp(self):

        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)

        self.root = Path(temporary.name)

        self.database = self.root / "catalog.db"

        self.destination = self.root / "archive"
        self.destination.mkdir()

        self.spec = VolumeSpec(
            self.destination,
            "archive-uuid",
        )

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
            "archive-uuid",
        )

        self.counter = 0
        self.now = 1000

        self.binding = object()

        self.handle = Mock()

        @contextmanager
        def volume(spec):

            self.assertEqual(spec, self.spec)

            yield self.handle

        patcher = patch.object(
            module,
            "open_verified_volume",
            side_effect=volume,
        )

        self.opener = patcher.start()
        self.addCleanup(patcher.stop)

        patcher = patch.object(
            module,
            "execute_archive_step",
            side_effect=self.waiting_execution,
        )

        self.executor = patcher.start()
        self.addCleanup(patcher.stop)

    def plan(self):

        self.counter += 1

        name = f"video-{self.counter}.mp4"

        registration = register_recording(
            self.db,
            volume_id="incoming",
            camera_id="umbra",
            relative_path=name,
            identity=ContentIdentity(
                f"{self.counter:064x}",
                FileSnapshot(
                    1,
                    self.counter,
                    100,
                    1000,
                    1000,
                ),
            ),
        )

        return plan_archive(
            self.db,
            operation_id=str(uuid4()),
            recording_id=registration.recording_id,
            destination_volume_id="archive",
            destination_filename=name,
        )

    def waiting_execution(
        self,
        connection,
        handle,
        binding,
        operation_id,
        **kwargs,
    ):

        return ArchiveExecutionResult(
            operation_id=operation_id,
            state=ArchiveExecutionState.WAIT,
            reason="Synthetic temporary failure",
            record=read_archive_record(
                connection,
                operation_id,
            ),
        )

    def advancing_execution(
        self,
        connection,
        handle,
        binding,
        operation_id,
        **kwargs,
    ):

        record = read_archive_record(
            connection,
            operation_id,
        )

        plan = record.plan

        if record.event.state == ArchiveState.PLANNED:

            record = record_staged(
                connection,
                StagedCopy(
                    operation_id=operation_id,
                    temporary_name=plan.temporary_name,
                    sha256=plan.expected_sha256,
                    source_path=(
                        Path("/incoming")
                        / plan.source_relative_path
                    ),
                    source_snapshot=plan.source_snapshot,
                    staged_snapshot=FileSnapshot(
                        2,
                        plan.source_location_id + 100,
                        plan.expected_size_bytes,
                        2000,
                        2000,
                    ),
                ),
            )

        elif record.event.state == ArchiveState.STAGED:

            record = record_published(
                connection,
                PublishedCopy(
                    operation_id=operation_id,
                    temporary_name=plan.temporary_name,
                    final_name=plan.destination_filename,
                    sha256=plan.expected_sha256,
                    published_snapshot=replace(
                        record.event.snapshot,
                        ctime_ns=3000,
                    ),
                ),
            )

        else:

            snapshot = record.event.snapshot

            with connection:

                cursor = connection.execute(
                    """
                    INSERT INTO recording_locations (
                        recording_id,
                        volume_id,
                        relative_path,
                        device,
                        inode,
                        size_bytes,
                        mtime_ns,
                        ctime_ns
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        plan.recording_id,
                        plan.destination_volume_id,
                        plan.destination_filename,
                        snapshot.device,
                        snapshot.inode,
                        snapshot.size,
                        snapshot.mtime_ns,
                        snapshot.ctime_ns,
                    ),
                )

            return ArchiveExecutionResult(
                operation_id=operation_id,
                state=ArchiveExecutionState.COMPLETE,
                reason="Synthetic completion",
                record=record,
                location=ArchiveLocationResult(
                    operation_id=operation_id,
                    recording_id=plan.recording_id,
                    location_id=cursor.lastrowid,
                    volume_id=plan.destination_volume_id,
                    relative_path=plan.destination_filename,
                    sha256=plan.expected_sha256,
                    status="CREATED",
                ),
            )

        return ArchiveExecutionResult(
            operation_id=operation_id,
            state=ArchiveExecutionState.ADVANCED,
            reason="Synthetic journal progress",
            record=record,
        )

    def cycle(self, db=None, **overrides):

        arguments = {
            "destination_volume_id": "archive",
            "clock": lambda: self.now,
        }

        arguments.update(overrides)

        return run_archive_cycle(
            self.db if db is None else db,
            self.binding,
            self.spec,
            **arguments,
        )

    def retry_count(self):

        return self.db.execute(
            "SELECT COUNT(*) FROM archive_retry_state"
        ).fetchone()[0]

    def test_idle_without_operations(self):

        report = self.cycle()

        self.assertEqual(
            report.state,
            ArchiveCycleState.IDLE,
        )

        self.opener.assert_not_called()
        self.executor.assert_not_called()

    def test_waiting_outcome_is_persisted(self):

        self.plan()

        report = self.cycle()

        self.assertEqual(report.attempted_count, 1)
        self.assertEqual(report.persisted_count, 1)
        self.assertEqual(self.retry_count(), 1)

        self.assertEqual(
            report.attempts[0].retry.state.next_attempt_at,
            1030,
        )

    def test_deferred_cycle_does_not_open_volume(self):

        self.plan()
        self.cycle()

        self.opener.reset_mock()
        self.executor.reset_mock()

        self.now = 1029

        report = self.cycle()

        self.assertEqual(
            report.state,
            ArchiveCycleState.IDLE,
        )

        self.opener.assert_not_called()
        self.executor.assert_not_called()

    def test_retry_resumes_at_deadline(self):

        self.plan()
        self.cycle()

        self.now = 1030

        report = self.cycle()

        retry = report.attempts[0].retry.state

        self.assertEqual(retry.attempt_count, 2)
        self.assertEqual(retry.next_attempt_at, 1090)

    def test_maximum_operations_per_cycle(self):

        for _ in range(5):
            self.plan()

        report = self.cycle(max_operations=2)

        self.assertEqual(report.attempted_count, 2)
        self.assertEqual(report.persisted_count, 2)
        self.assertEqual(self.retry_count(), 2)

    def test_deferred_operations_do_not_starve_new_work(self):

        self.plan()
        self.plan()

        self.cycle()

        new = self.plan()

        report = self.cycle(max_operations=1)

        self.assertEqual(report.attempted_count, 1)

        self.assertEqual(
            report.attempts[0].operation_id,
            new.plan.operation_id,
        )

    def test_one_transition_per_operation_per_cycle(self):

        record = self.plan()

        self.executor.side_effect = (
            self.advancing_execution
        )

        report = self.cycle(max_operations=5)

        self.assertEqual(report.attempted_count, 1)

        self.assertEqual(
            read_archive_record(
                self.db,
                record.plan.operation_id,
            ).event.state,
            ArchiveState.STAGED,
        )

    def test_successive_cycles_complete_archive(self):

        self.plan()

        self.executor.side_effect = (
            self.advancing_execution
        )

        first = self.cycle()
        second = self.cycle()
        third = self.cycle()
        fourth = self.cycle()

        self.assertEqual(
            first.attempts[0].retry.state.status,
            ArchiveRetryStatus.READY,
        )

        self.assertEqual(
            second.attempts[0].retry.state.status,
            ArchiveRetryStatus.READY,
        )

        self.assertEqual(
            third.attempts[0].retry.state.status,
            ArchiveRetryStatus.COMPLETE,
        )

        self.assertEqual(
            fourth.state,
            ArchiveCycleState.IDLE,
        )

    def test_review_outcome_is_excluded_from_next_cycle(self):

        record = self.plan()

        self.executor.side_effect = None

        self.executor.return_value = ArchiveExecutionResult(
            operation_id=record.plan.operation_id,
            state=ArchiveExecutionState.REVIEW,
            reason="Synthetic review",
            record=record,
        )

        first = self.cycle()
        second = self.cycle()

        self.assertEqual(
            first.attempts[0].retry.state.status,
            ArchiveRetryStatus.REVIEW,
        )

        self.assertEqual(
            second.state,
            ArchiveCycleState.IDLE,
        )

    def test_concurrent_scheduler_lock_rejected(self):

        self.plan()

        fd = os.open(
            self.root,
            os.O_RDONLY | os.O_DIRECTORY,
        )

        try:

            fcntl.flock(
                fd,
                fcntl.LOCK_EX | fcntl.LOCK_NB,
            )

            report = self.cycle()

        finally:
            os.close(fd)

        self.assertEqual(
            report.state,
            ArchiveCycleState.BUSY,
        )

        self.executor.assert_not_called()

    def test_lock_released_after_cycle(self):

        self.plan()

        self.cycle()

        self.now = 1030

        report = self.cycle()

        self.assertEqual(report.attempted_count, 1)

        self.assertEqual(
            report.attempts[0].retry.state.attempt_count,
            2,
        )

    def test_unavailable_volume_prevents_execution(self):

        self.plan()

        self.opener.side_effect = VolumeAccessError(
            "SSD not mounted"
        )

        report = self.cycle()

        self.assertEqual(
            report.state,
            ArchiveCycleState.UNAVAILABLE,
        )

        self.executor.assert_not_called()

        self.assertEqual(self.retry_count(), 0)

    def test_volume_disconnection_stops_cycle(self):

        self.plan()
        self.plan()

        self.handle.revalidate.side_effect = [
            None,
            VolumeAccessError("Volume disappeared"),
        ]

        report = self.cycle()

        self.assertEqual(
            report.state,
            ArchiveCycleState.UNAVAILABLE,
        )

        self.assertEqual(report.attempted_count, 1)
        self.assertEqual(report.persisted_count, 1)

    def test_configured_volume_mismatch_rejected(self):

        with self.db:

            self.db.execute(
                """
                UPDATE storage_volumes
                SET filesystem_uuid = 'wrong-uuid'
                WHERE volume_id = 'archive'
                """
            )

        report = self.cycle()

        self.assertEqual(
            report.state,
            ArchiveCycleState.STOPPED,
        )

        self.opener.assert_not_called()

    def test_stale_queue_event_is_skipped(self):

        record = self.plan()

        real_inspector = inspect_archive_retry

        def changed(connection, operation_id, **kwargs):

            self.advancing_execution(
                connection,
                self.handle,
                self.binding,
                operation_id,
            )

            return real_inspector(
                connection,
                operation_id,
                **kwargs,
            )

        with patch.object(
            module,
            "inspect_archive_retry",
            side_effect=changed,
        ):

            report = self.cycle()

        self.assertEqual(report.skipped_count, 1)
        self.assertEqual(report.attempted_count, 0)
        self.executor.assert_not_called()

    def test_new_wait_decision_is_skipped(self):

        record = self.plan()

        observation = inspect_archive_retry(
            self.db,
            record.plan.operation_id,
            now=1000,
        )

        with patch.object(
            module,
            "inspect_archive_retry",
            return_value=replace(
                observation,
                decision=RetryDecision.WAIT,
            ),
        ):

            report = self.cycle()

        self.assertEqual(report.skipped_count, 1)
        self.executor.assert_not_called()

    def test_retry_persistence_failure_stops_cycle(self):

        self.plan()
        self.plan()

        with patch.object(
            module,
            "record_archive_retry_outcome",
            side_effect=ArchiveRetryStoreError(
                "Simulated persistence failure"
            ),
        ):

            report = self.cycle()

        self.assertEqual(
            report.state,
            ArchiveCycleState.STOPPED,
        )

        self.assertEqual(report.attempted_count, 1)
        self.assertEqual(report.persisted_count, 0)
        self.assertEqual(self.executor.call_count, 1)

    def test_execution_database_failure_stops_cycle(self):

        self.plan()
        self.plan()

        self.executor.side_effect = sqlite3.OperationalError(
            "Simulated database failure"
        )

        report = self.cycle()

        self.assertEqual(
            report.state,
            ArchiveCycleState.STOPPED,
        )

        self.assertEqual(self.retry_count(), 0)
        self.assertEqual(self.executor.call_count, 1)

    def test_time_budget_stops_between_operations(self):

        self.plan()
        self.plan()

        clock = Mock(
            side_effect=[0, 0, 0, 16, 16]
        )

        report = self.cycle(
            monotonic=clock,
            max_duration_seconds=15,
        )

        self.assertEqual(report.attempted_count, 1)
        self.assertEqual(report.persisted_count, 1)

        self.assertEqual(
            report.state,
            ArchiveCycleState.FINISHED,
        )

    def test_time_budget_reached_before_opening_volume(self):

        self.plan()

        clock = Mock(
            side_effect=[0, 16, 16]
        )

        report = self.cycle(monotonic=clock)

        self.assertEqual(report.attempted_count, 0)
        self.opener.assert_not_called()

    def test_clock_rollback_before_execution_stops_cycle(self):

        self.plan()

        clock = Mock(
            side_effect=[1000, 999]
        )

        report = self.cycle(clock=clock)

        self.assertEqual(
            report.state,
            ArchiveCycleState.STOPPED,
        )

        self.executor.assert_not_called()

    def test_clock_rollback_after_execution_stops_persistence(self):

        self.plan()

        clock = Mock(
            side_effect=[1000, 1000, 999]
        )

        report = self.cycle(clock=clock)

        self.assertEqual(
            report.state,
            ArchiveCycleState.STOPPED,
        )

        self.assertEqual(report.attempted_count, 1)
        self.assertEqual(report.persisted_count, 0)

    def test_nonpersistent_catalog_rejected(self):

        with closing(connect_catalog(":memory:")) as db:

            initialize_catalog(db)

            report = self.cycle(db=db)

        self.assertEqual(
            report.state,
            ArchiveCycleState.STOPPED,
        )

    def test_invalid_operation_limits_rejected(self):

        for limit in (0, -1, True, 101):

            with self.subTest(limit=limit):

                with self.assertRaises(ValueError):

                    self.cycle(
                        max_operations=limit,
                    )

    def test_catalog_integrity_after_cycle(self):

        self.plan()

        self.cycle()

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
