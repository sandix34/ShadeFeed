"""Tests for transactional archive retry persistence."""

import sqlite3
import tempfile
import unittest

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from threading import Barrier
from unittest.mock import patch
from uuid import uuid4

from wildlife_station.ingestion.file_snapshot import FileSnapshot

from wildlife_station.storage import archive_retry_store as module

from wildlife_station.storage.archive_retry_store import (
    ArchiveRetryStoreError,
    inspect_archive_retry,
    record_archive_retry_outcome,
)

from wildlife_station.storage.archive_retry_policy import (
    ArchiveRetryStatus,
    RetryDecision,
)

from wildlife_station.storage.archive_execution import (
    ArchiveExecutionResult,
    ArchiveExecutionState,
)

from wildlife_station.storage.archive_journal import (
    ArchiveJournalConflict,
    plan_archive,
    record_staged,
    record_published,
    record_review,
)

from wildlife_station.storage.archive_location_store import (
    ArchiveLocationResult,
)

from wildlife_station.storage.archive_publication import (
    PublishedCopy,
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


class ArchiveRetryStoreTests(unittest.TestCase):

    def setUp(self):

        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)

        self.database = (
            Path(temporary.name) / "catalog.db"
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
            "destination-uuid",
        )

        self.first = self.create_plan("first", 1)
        self.second = self.create_plan("second", 2)

        self.operation_id = self.first.plan.operation_id

    def create_plan(self, name, number):

        registration = register_recording(
            self.db,
            volume_id="incoming",
            camera_id="umbra",
            relative_path=f"{name}.mp4",
            identity=ContentIdentity(
                sha256=f"{number:064x}",
                snapshot=FileSnapshot(
                    1, number, 100, 1000, 1000
                ),
            ),
        )

        return plan_archive(
            self.db,
            operation_id=str(uuid4()),
            recording_id=registration.recording_id,
            destination_volume_id="archive",
            destination_filename=f"{name}.mp4",
        )

    def observe(self, now=1000, db=None):

        return inspect_archive_retry(
            self.db if db is None else db,
            self.operation_id,
            now=now,
        )

    def execution(
        self,
        state=ArchiveExecutionState.WAIT,
        record=None,
        location=None,
    ):

        return ArchiveExecutionResult(
            operation_id=self.operation_id,
            state=state,
            reason="Synthetic execution outcome",
            record=record,
            location=location,
        )

    def save(
        self,
        observation,
        execution=None,
        *,
        now=1000,
        db=None,
    ):

        return record_archive_retry_outcome(
            self.db if db is None else db,
            observation,
            self.execution() if execution is None else execution,
            now=now,
        )

    def stage(self):

        plan = self.first.plan

        return record_staged(
            self.db,
            StagedCopy(
                operation_id=self.operation_id,
                temporary_name=plan.temporary_name,
                sha256=plan.expected_sha256,
                source_path=(
                    Path("/incoming")
                    / plan.source_relative_path
                ),
                source_snapshot=plan.source_snapshot,
                staged_snapshot=FileSnapshot(
                    2, 100, 100, 2000, 2000
                ),
            ),
        )

    def publish(self, staged=None):

        if staged is None:
            staged = self.stage()

        plan = staged.plan

        return record_published(
            self.db,
            PublishedCopy(
                operation_id=self.operation_id,
                temporary_name=plan.temporary_name,
                final_name=plan.destination_filename,
                sha256=plan.expected_sha256,
                published_snapshot=replace(
                    staged.event.snapshot,
                    ctime_ns=3000,
                ),
            ),
        )

    def add_archive_location(
        self,
        record,
        *,
        snapshot=None,
    ):

        plan = record.plan

        if snapshot is None:
            snapshot = record.event.snapshot

        with self.db:

            cursor = self.db.execute(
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

        return ArchiveLocationResult(
            operation_id=self.operation_id,
            recording_id=plan.recording_id,
            location_id=cursor.lastrowid,
            volume_id=plan.destination_volume_id,
            relative_path=plan.destination_filename,
            sha256=plan.expected_sha256,
            status="CREATED",
        )

    def count(self):

        return self.db.execute(
            "SELECT COUNT(*) FROM archive_retry_state"
        ).fetchone()[0]

    def test_initial_observation_is_due(self):

        observation = self.observe()

        self.assertIsNone(observation.state)

        self.assertEqual(
            observation.decision,
            RetryDecision.DUE,
        )

        self.assertFalse(self.db.in_transaction)

    def test_readonly_observation(self):

        with closing(
            sqlite3.connect(
                self.database.as_uri() + "?mode=ro",
                uri=True,
            )
        ) as db:

            db.execute("PRAGMA foreign_keys = ON")
            db.execute("PRAGMA query_only = ON")

            observation = self.observe(db=db)

            self.assertEqual(
                observation.decision,
                RetryDecision.DUE,
            )

            self.assertEqual(db.total_changes, 0)
            self.assertFalse(db.in_transaction)

    def test_first_wait_persisted(self):

        result = self.save(self.observe())

        self.assertEqual(result.status, "CREATED")
        self.assertEqual(result.state.attempt_count, 1)
        self.assertEqual(result.state.next_attempt_at, 1030)
        self.assertEqual(self.count(), 1)

    def test_deferred_operation_not_due(self):

        self.save(self.observe())

        self.assertEqual(
            self.observe(now=1029).decision,
            RetryDecision.WAIT,
        )

        self.assertEqual(
            self.observe(now=1030).decision,
            RetryDecision.DUE,
        )

    def test_identical_outcome_retry_is_idempotent(self):

        observation = self.observe()

        first = self.save(observation)
        second = self.save(observation)

        self.assertEqual(second.status, "UNCHANGED")
        self.assertEqual(first.state, second.state)
        self.assertEqual(second.state.attempt_count, 1)

    def test_second_wait_updates_existing_state(self):

        self.save(self.observe())

        result = self.save(
            self.observe(now=1030),
            now=1030,
        )

        self.assertEqual(result.status, "UPDATED")
        self.assertEqual(result.state.attempt_count, 2)
        self.assertEqual(result.state.consecutive_waits, 2)
        self.assertEqual(result.state.next_attempt_at, 1090)

    def test_retry_state_survives_reopen(self):

        first = self.save(self.observe())

        with closing(connect_catalog(self.database)) as db:

            reopened = self.observe(
                now=1010,
                db=db,
            )

        self.assertEqual(
            reopened.state,
            first.state,
        )

        self.assertEqual(
            reopened.decision,
            RetryDecision.WAIT,
        )

    def test_progress_resets_persistent_wait_count(self):

        self.save(self.observe())

        observation = self.observe(now=1030)

        staged = self.stage()

        result = self.save(
            observation,
            self.execution(
                ArchiveExecutionState.ADVANCED,
                record=staged,
            ),
            now=1030,
        )

        self.assertEqual(
            result.state.status,
            ArchiveRetryStatus.READY,
        )

        self.assertEqual(result.state.consecutive_waits, 0)
        self.assertEqual(result.state.attempt_count, 2)
        self.assertEqual(
            result.state.event_id,
            staged.event.event_id,
        )

    def test_journal_progress_supersedes_stored_delay(self):

        self.save(self.observe())

        self.stage()

        observation = self.observe(now=1001)

        self.assertEqual(
            observation.decision,
            RetryDecision.DUE,
        )

    def test_review_is_persisted(self):

        result = self.save(
            self.observe(),
            self.execution(
                ArchiveExecutionState.REVIEW,
                record=self.first,
            ),
        )

        self.assertEqual(
            result.state.status,
            ArchiveRetryStatus.REVIEW,
        )

        self.assertEqual(
            self.observe(now=2000).decision,
            RetryDecision.HOLD_REVIEW,
        )

    def test_journal_review_blocks_operation(self):

        record_review(
            self.db,
            self.operation_id,
            "Manual review required",
        )

        self.assertEqual(
            self.observe().decision,
            RetryDecision.HOLD_REVIEW,
        )

    def test_confirmed_completion_is_persisted(self):

        published = self.publish()

        observation = self.observe()

        location = self.add_archive_location(
            published
        )

        result = self.save(
            observation,
            self.execution(
                ArchiveExecutionState.COMPLETE,
                record=published,
                location=location,
            ),
        )

        self.assertEqual(
            result.state.status,
            ArchiveRetryStatus.COMPLETE,
        )

        self.assertEqual(
            self.observe(now=2000).decision,
            RetryDecision.COMPLETE,
        )

    def test_completion_without_location_rejected(self):

        published = self.publish()

        with self.assertRaises(ArchiveRetryStoreError):

            self.save(
                self.observe(),
                self.execution(
                    ArchiveExecutionState.COMPLETE,
                    record=published,
                ),
            )

        self.assertEqual(self.count(), 0)

    def test_completion_with_wrong_snapshot_rejected(self):

        published = self.publish()

        location = self.add_archive_location(
            published,
            snapshot=replace(
                published.event.snapshot,
                inode=999,
            ),
        )

        with self.assertRaises(ArchiveRetryStoreError):

            self.save(
                self.observe(),
                self.execution(
                    ArchiveExecutionState.COMPLETE,
                    record=published,
                    location=location,
                ),
            )

        self.assertEqual(self.count(), 0)

    def test_advanced_without_journal_progress_rejected(self):

        with self.assertRaises(ArchiveRetryStoreError):

            self.save(
                self.observe(),
                self.execution(
                    ArchiveExecutionState.ADVANCED,
                    record=self.first,
                ),
            )

    def test_stale_progress_rejected(self):

        observation = self.observe()

        staged = self.stage()

        self.publish(staged)

        with self.assertRaises(ArchiveRetryStoreError):

            self.save(
                observation,
                self.execution(
                    ArchiveExecutionState.ADVANCED,
                    record=staged,
                ),
            )

    def test_wrong_execution_operation_rejected(self):

        execution = replace(
            self.execution(),
            operation_id=self.second.plan.operation_id,
        )

        with self.assertRaises(ArchiveRetryStoreError):

            self.save(self.observe(), execution)

    def test_execution_referencing_another_plan_rejected(self):

        with self.assertRaises(ArchiveRetryStoreError):

            self.save(
                self.observe(),
                self.execution(record=self.second),
            )

    def test_stale_retry_observation_rejected(self):

        observation = self.observe()

        first = self.save(observation)

        with self.assertRaises(ArchiveRetryStoreError):

            self.save(
                observation,
                now=1001,
            )

        self.assertEqual(
            self.observe(now=1001).state,
            first.state,
        )

    def test_changed_historical_event_rejected(self):

        observation = self.observe()

        with self.db:

            self.db.execute(
                """
                UPDATE archive_events
                SET reason = 'Changed evidence'
                WHERE event_id = ?
                """,
                (self.first.event.event_id,),
            )

        with self.assertRaises(ArchiveRetryStoreError):

            self.save(observation)

    def test_changed_plan_rejected(self):

        observation = self.observe()

        with self.db:

            self.db.execute(
                """
                UPDATE archive_operations
                SET destination_filename = 'changed.mp4'
                WHERE operation_id = ?
                """,
                (self.operation_id,),
            )

        with self.assertRaises(ArchiveRetryStoreError):

            self.save(observation)

    def test_clock_rollback_before_storage_rejected(self):

        observation = self.observe()

        with self.assertRaises(ArchiveRetryStoreError):

            self.save(observation, now=999)

    def test_not_due_observation_rejected(self):

        self.save(self.observe())

        observation = self.observe(now=1001)

        with self.assertRaises(ArchiveRetryStoreError):

            self.save(observation, now=1001)

    def test_readonly_write_rejected(self):

        observation = self.observe()

        self.db.execute("PRAGMA query_only = ON")

        with self.assertRaises(ValueError):

            self.save(observation)

        self.assertEqual(self.count(), 0)

    def test_transaction_rolls_back_on_invalid_readback(self):

        observation = self.observe()

        with patch.object(
            module,
            "_read_retry_state",
            return_value=None,
        ):

            with self.assertRaises(ArchiveRetryStoreError):

                self.save(observation)

        self.assertEqual(self.count(), 0)
        self.assertFalse(self.db.in_transaction)

    def test_concurrent_identical_updates_are_idempotent(self):

        observation = self.observe()
        execution = self.execution()

        barrier = Barrier(2)

        def worker():

            with closing(
                connect_catalog(self.database)
            ) as db:

                barrier.wait(timeout=5)

                return self.save(
                    observation,
                    execution,
                    db=db,
                )

        with ThreadPoolExecutor(max_workers=2) as executor:

            futures = [
                executor.submit(worker)
                for _ in range(2)
            ]

            results = [
                future.result()
                for future in futures
            ]

        self.assertEqual(
            {result.status for result in results},
            {"CREATED", "UNCHANGED"},
        )

        self.assertEqual(self.count(), 1)

        self.assertEqual(
            self.observe().state.attempt_count,
            1,
        )

    def test_concurrent_conflicting_update_preserves_first(self):

        observation = self.observe()

        stored = self.save(observation)

        with closing(connect_catalog(self.database)) as db:

            with self.assertRaises(ArchiveRetryStoreError):

                self.save(
                    observation,
                    self.execution(
                        ArchiveExecutionState.REVIEW,
                        record=self.first,
                    ),
                    db=db,
                )

        self.assertEqual(
            self.observe().state,
            stored.state,
        )

    def test_unknown_operation_rejected(self):

        with self.assertRaises(ArchiveJournalConflict):

            inspect_archive_retry(
                self.db,
                str(uuid4()),
                now=1000,
            )

    def test_new_journal_review_blocks_stale_outcome(self):

        observation = self.observe()

        record_review(
            self.db,
            self.operation_id,
            "Manual review required",
        )

        with self.assertRaises(ArchiveRetryStoreError):

            self.save(observation)

    def test_integrity_after_retry_update(self):

        self.save(self.observe())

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
