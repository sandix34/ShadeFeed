"""Tests for read-only archive queue selection."""

import sqlite3
import tempfile
import unittest

from contextlib import closing
from dataclasses import replace
from pathlib import Path
from uuid import uuid4

from wildlife_station.ingestion.file_snapshot import FileSnapshot

from wildlife_station.storage.archive_queue import (
    ArchiveQueueState,
    read_archive_queue,
)

from wildlife_station.storage.archive_journal import (
    ArchiveState,
    plan_archive,
    record_review,
    record_staged,
    record_published,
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


class ArchiveQueueTests(unittest.TestCase):

    def setUp(self):

        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)

        self.database = (
            Path(temporary.name) / "catalog.db"
        )

        self.db = connect_catalog(self.database)
        self.addCleanup(self.db.close)

        initialize_catalog(self.db)

        for volume in (
            "incoming",
            "archive",
            "backup",
        ):

            register_volume(
                self.db,
                volume,
                volume,
                f"{volume}-uuid",
            )

        self.counter = 0

    def plan(self, destination="archive"):

        self.counter += 1

        filename = f"video-{self.counter}.mp4"

        registration = register_recording(
            self.db,
            volume_id="incoming",
            camera_id="umbra",
            relative_path=filename,
            identity=ContentIdentity(
                sha256=f"{self.counter:064x}",
                snapshot=FileSnapshot(
                    device=1,
                    inode=self.counter + 10,
                    size=100,
                    mtime_ns=1000,
                    ctime_ns=1000,
                ),
            ),
        )

        return plan_archive(
            self.db,
            operation_id=str(uuid4()),
            recording_id=registration.recording_id,
            destination_volume_id=destination,
            destination_filename=filename,
        )

    def stage(self, record):

        plan = record.plan

        staged = StagedCopy(
            operation_id=plan.operation_id,
            temporary_name=plan.temporary_name,
            sha256=plan.expected_sha256,
            source_path=(
                Path("/incoming")
                / plan.source_relative_path
            ),
            source_snapshot=plan.source_snapshot,
            staged_snapshot=FileSnapshot(
                device=2,
                inode=plan.source_location_id + 100,
                size=plan.expected_size_bytes,
                mtime_ns=2000,
                ctime_ns=2000,
            ),
        )

        return record_staged(self.db, staged)

    def publish(self, record):

        if record.event.state == ArchiveState.PLANNED:

            record = self.stage(record)

        plan = record.plan

        published = PublishedCopy(
            operation_id=plan.operation_id,
            temporary_name=plan.temporary_name,
            final_name=plan.destination_filename,
            sha256=plan.expected_sha256,
            published_snapshot=replace(
                record.event.snapshot,
                ctime_ns=3000,
            ),
        )

        return record_published(
            self.db,
            published,
        )

    def add_location(
        self,
        record,
        *,
        filename=None,
        snapshot=None,
        ended_at=None,
    ):

        plan = record.plan

        if filename is None:
            filename = plan.destination_filename

        if snapshot is None:

            snapshot = (
                record.event.snapshot
                or FileSnapshot(
                    2, 999, 100, 2000, 2000
                )
            )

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
                    ctime_ns,
                    ended_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    plan.recording_id,
                    plan.destination_volume_id,
                    filename,
                    snapshot.device,
                    snapshot.inode,
                    snapshot.size,
                    snapshot.mtime_ns,
                    snapshot.ctime_ns,
                    ended_at,
                ),
            )

        return cursor.lastrowid

    def end_source(self, record):

        with self.db:

            self.db.execute(
                """
                UPDATE recording_locations
                SET ended_at = '2026-12-29T16:00:00Z'
                WHERE location_id = ?
                """,
                (record.plan.source_location_id,),
            )

    def queue(self, destination="archive", **kwargs):

        return read_archive_queue(
            self.db,
            destination,
            **kwargs,
        )

    def test_empty_queue(self):

        report = self.queue()

        self.assertEqual(report.total_count, 0)
        self.assertEqual(report.pending, ())
        self.assertEqual(report.review, ())

    def test_planned_operation_is_pending(self):

        record = self.plan()

        report = self.queue()

        self.assertEqual(report.pending_count, 1)
        self.assertEqual(
            report.pending[0].operation_id,
            record.plan.operation_id,
        )
        self.assertEqual(
            report.pending[0].queue_state,
            ArchiveQueueState.QUEUED,
        )
        self.assertEqual(
            report.pending[0].journal_state,
            ArchiveState.PLANNED,
        )

    def test_staged_operation_is_pending(self):

        self.stage(self.plan())

        report = self.queue()

        self.assertEqual(
            report.pending[0].journal_state,
            ArchiveState.STAGED,
        )

    def test_published_without_location_is_pending(self):

        self.publish(self.plan())

        report = self.queue()

        self.assertEqual(report.pending_count, 1)
        self.assertEqual(
            report.pending[0].journal_state,
            ArchiveState.PUBLISHED,
        )

    def test_advanced_operations_have_priority(self):

        planned = self.plan()
        staged = self.stage(self.plan())
        published = self.publish(self.plan())

        report = self.queue()

        self.assertEqual(
            [
                item.operation_id
                for item in report.pending
            ],
            [
                published.plan.operation_id,
                staged.plan.operation_id,
                planned.plan.operation_id,
            ],
        )

    def test_oldest_operation_first_within_state(self):

        records = [
            self.plan(),
            self.plan(),
            self.plan(),
        ]

        report = self.queue()

        self.assertEqual(
            [
                item.operation_id
                for item in report.pending
            ],
            [
                record.plan.operation_id
                for record in records
            ],
        )

    def test_pending_queue_is_bounded(self):

        for _ in range(5):
            self.plan()

        report = self.queue(limit=2)

        self.assertEqual(len(report.pending), 2)
        self.assertEqual(report.pending_count, 5)
        self.assertEqual(report.remaining_count, 3)

    def test_completed_operation_is_excluded(self):

        record = self.publish(self.plan())

        self.add_location(record)

        report = self.queue()

        self.assertEqual(report.complete_count, 1)
        self.assertEqual(report.pending_count, 0)
        self.assertEqual(report.review_count, 0)

    def test_mixed_queue_counts(self):

        self.plan()

        complete = self.publish(self.plan())

        self.add_location(complete)

        review = self.plan()

        record_review(
            self.db,
            review.plan.operation_id,
            "Manual review required",
        )

        report = self.queue()

        self.assertEqual(report.pending_count, 1)
        self.assertEqual(report.complete_count, 1)
        self.assertEqual(report.review_count, 1)
        self.assertEqual(report.total_count, 3)

    def test_review_operation_is_excluded(self):

        record = self.plan()

        record_review(
            self.db,
            record.plan.operation_id,
            "Manual review required",
        )

        report = self.queue()

        self.assertEqual(report.pending_count, 0)
        self.assertEqual(report.review_count, 1)
        self.assertEqual(
            report.review[0].journal_state,
            ArchiveState.REVIEW,
        )

    def test_missing_journal_requires_review(self):

        record = self.plan()

        with self.db:

            self.db.execute(
                """
                DELETE FROM archive_events
                WHERE operation_id = ?
                """,
                (record.plan.operation_id,),
            )

        report = self.queue()

        self.assertEqual(report.review_count, 1)
        self.assertEqual(report.pending_count, 0)
        self.assertIsNone(
            report.review[0].journal_state
        )

    def test_unexpected_destination_location_requires_review(self):

        record = self.plan()

        self.add_location(record)

        report = self.queue()

        self.assertEqual(report.review_count, 1)
        self.assertEqual(report.complete_count, 0)

    def test_wrong_destination_path_requires_review(self):

        record = self.publish(self.plan())

        self.add_location(
            record,
            filename="wrong-name.mp4",
        )

        report = self.queue()

        self.assertEqual(report.review_count, 1)
        self.assertEqual(report.complete_count, 0)

    def test_wrong_destination_snapshot_requires_review(self):

        record = self.publish(self.plan())

        self.add_location(
            record,
            snapshot=replace(
                record.event.snapshot,
                inode=999,
            ),
        )

        report = self.queue()

        self.assertEqual(report.review_count, 1)
        self.assertEqual(report.complete_count, 0)

    def test_historical_destination_requires_review(self):

        record = self.publish(self.plan())

        self.add_location(
            record,
            ended_at="2026-12-29T16:00:00Z",
        )

        report = self.queue()

        self.assertEqual(report.review_count, 1)
        self.assertEqual(report.complete_count, 0)

    def test_inactive_original_requires_review(self):

        record = self.plan()

        self.end_source(record)

        report = self.queue()

        self.assertEqual(report.review_count, 1)
        self.assertEqual(report.pending_count, 0)

    def test_completed_archive_remains_complete_after_source_end(self):

        record = self.publish(self.plan())

        self.add_location(record)

        self.end_source(record)

        report = self.queue()

        self.assertEqual(report.complete_count, 1)
        self.assertEqual(report.pending_count, 0)
        self.assertEqual(report.review_count, 0)

    def test_mismatched_journal_hash_requires_review(self):

        first = self.stage(self.plan())
        second = self.plan()

        with self.db:

            self.db.execute(
                """
                UPDATE archive_events
                SET verified_sha256 = ?
                WHERE event_id = ?
                """,
                (
                    second.plan.expected_sha256,
                    first.event.event_id,
                ),
            )

        report = self.queue()

        self.assertEqual(report.review_count, 1)
        self.assertEqual(report.pending_count, 1)

    def test_inconsistent_source_size_requires_review(self):

        record = self.plan()

        with self.db:

            self.db.execute(
                """
                UPDATE recording_locations
                SET size_bytes = 999
                WHERE location_id = ?
                """,
                (record.plan.source_location_id,),
            )

        report = self.queue()

        self.assertEqual(report.review_count, 1)
        self.assertEqual(report.pending_count, 0)

    def test_destination_filter(self):

        archive = self.plan("archive")
        backup = self.plan("backup")

        self.assertEqual(
            self.queue("archive").pending[0].operation_id,
            archive.plan.operation_id,
        )

        self.assertEqual(
            self.queue("backup").pending[0].operation_id,
            backup.plan.operation_id,
        )

        self.assertEqual(
            self.queue("archive").total_count,
            1,
        )

    def test_unknown_destination_rejected(self):

        with self.assertRaises(ValueError):

            self.queue("unknown")

        self.assertFalse(self.db.in_transaction)

    def test_missing_destination_uuid_rejected(self):

        register_volume(
            self.db,
            "unidentified",
            "Unidentified",
        )

        with self.assertRaises(ValueError):

            self.queue("unidentified")

        self.assertFalse(self.db.in_transaction)

    def test_invalid_limits_rejected(self):

        for limit in (0, -1, True, 1.5, 1001):

            with self.subTest(limit=limit):

                with self.assertRaises(ValueError):

                    self.queue(limit=limit)

    def test_active_transaction_rejected(self):

        self.db.execute("BEGIN")

        try:

            with self.assertRaises(ValueError):

                self.queue()

        finally:
            self.db.rollback()

    def test_non_catalog_connection_rejected(self):

        with closing(sqlite3.connect(":memory:")) as db:

            with self.assertRaises(ValueError):

                read_archive_queue(db, "archive")

    def test_readonly_connection_supported(self):

        self.plan()

        with closing(
            sqlite3.connect(
                self.database.as_uri() + "?mode=ro",
                uri=True,
            )
        ) as db:

            db.execute("PRAGMA foreign_keys = ON")
            db.execute("PRAGMA query_only = ON")

            report = read_archive_queue(
                db,
                "archive",
            )

            self.assertEqual(report.pending_count, 1)
            self.assertEqual(db.total_changes, 0)
            self.assertFalse(db.in_transaction)

    def test_repeated_reads_do_not_modify_catalog(self):

        self.plan()
        self.stage(self.plan())
        self.publish(self.plan())

        before = self.db.total_changes

        first = self.queue()
        second = self.queue()

        self.assertEqual(first, second)
        self.assertEqual(self.db.total_changes, before)
        self.assertFalse(self.db.in_transaction)

    def test_review_sample_is_bounded(self):

        for _ in range(5):

            record = self.plan()

            record_review(
                self.db,
                record.plan.operation_id,
                "Manual review required",
            )

        report = self.queue(limit=2)

        self.assertEqual(report.review_count, 5)
        self.assertEqual(len(report.review), 2)
        self.assertEqual(report.pending_count, 0)


    def add_retry_state(
        self,
        record,
        *,
        status="DEFERRED",
        last_attempt_at=1000,
        next_attempt_at=1030,
    ):

        waiting = status == "DEFERRED"

        with self.db:

            self.db.execute(
                """
                INSERT INTO archive_retry_state (
                    operation_id,
                    event_id,
                    status,
                    attempt_count,
                    consecutive_waits,
                    last_attempt_at,
                    next_attempt_at
                )
                VALUES (?, ?, ?, 1, ?, ?, ?)
                """,
                (
                    record.plan.operation_id,
                    record.event.event_id,
                    status,
                    1 if waiting else 0,
                    last_attempt_at,
                    next_attempt_at if waiting else None,
                ),
            )

    def test_schedule_without_retry_state(self):

        record = self.plan()

        report = self.queue(now=1000)

        self.assertEqual(report.due_count, 1)
        self.assertEqual(report.deferred_count, 0)
        self.assertEqual(
            report.pending[0].operation_id,
            record.plan.operation_id,
        )

    def test_deferred_operations_do_not_consume_limit(self):

        for _ in range(5):

            published = self.publish(self.plan())

            self.add_retry_state(published)

        due = self.plan()

        report = self.queue(
            now=1001,
            limit=1,
        )

        self.assertEqual(report.pending_count, 6)
        self.assertEqual(report.deferred_count, 5)
        self.assertEqual(report.due_count, 1)

        self.assertEqual(
            report.pending[0].operation_id,
            due.plan.operation_id,
        )

    def test_operation_selected_at_retry_deadline(self):

        record = self.plan()
        self.add_retry_state(record)

        before = self.queue(now=1029)
        after = self.queue(now=1030)

        self.assertEqual(before.due_count, 0)
        self.assertEqual(before.pending, ())

        self.assertEqual(after.due_count, 1)
        self.assertEqual(after.deferred_count, 0)

    def test_journal_progress_supersedes_delay(self):

        record = self.plan()

        self.add_retry_state(record)

        staged = self.stage(record)

        report = self.queue(now=1001)

        self.assertEqual(report.due_count, 1)

        self.assertEqual(
            report.pending[0].event_id,
            staged.event.event_id,
        )

    def test_clock_rollback_defers_operation(self):

        record = self.plan()

        self.add_retry_state(record)

        report = self.queue(now=999)

        self.assertEqual(report.deferred_count, 1)
        self.assertEqual(report.clock_uncertain_count, 1)
        self.assertEqual(report.due_count, 0)

    def test_retry_review_excluded(self):

        record = self.plan()

        self.add_retry_state(
            record,
            status="REVIEW",
        )

        report = self.queue(now=2000)

        self.assertEqual(report.review_count, 1)
        self.assertEqual(report.due_count, 0)

    def test_retry_review_remains_after_progress(self):

        record = self.plan()

        self.add_retry_state(
            record,
            status="REVIEW",
        )

        self.stage(record)

        report = self.queue(now=2000)

        self.assertEqual(report.review_count, 1)
        self.assertEqual(report.due_count, 0)

    def test_completed_retry_without_location_requires_review(self):

        published = self.publish(self.plan())

        self.add_retry_state(
            published,
            status="COMPLETE",
        )

        report = self.queue(now=2000)

        self.assertEqual(report.review_count, 1)
        self.assertEqual(report.complete_count, 0)
        self.assertEqual(report.due_count, 0)

    def test_completed_retry_and_location_are_complete(self):

        published = self.publish(self.plan())

        self.add_location(published)

        self.add_retry_state(
            published,
            status="COMPLETE",
        )

        report = self.queue(now=2000)

        self.assertEqual(report.complete_count, 1)
        self.assertEqual(report.review_count, 0)

    def test_catalog_completion_supersedes_old_delay(self):

        published = self.publish(self.plan())

        self.add_retry_state(published)

        self.add_location(published)

        report = self.queue(now=1001)

        self.assertEqual(report.complete_count, 1)
        self.assertEqual(report.deferred_count, 0)
        self.assertEqual(report.pending_count, 0)

    def test_completed_location_with_review_is_reported(self):

        published = self.publish(self.plan())

        self.add_location(published)

        self.add_retry_state(
            published,
            status="REVIEW",
        )

        report = self.queue(now=1001)

        self.assertEqual(report.review_count, 1)
        self.assertEqual(report.complete_count, 0)

    def test_catalog_audit_ignores_retry_delay(self):

        record = self.plan()

        self.add_retry_state(record)

        audit = self.queue()

        schedule = self.queue(now=1001)

        self.assertEqual(audit.due_count, 1)
        self.assertEqual(schedule.due_count, 0)

    def test_completed_retry_new_journal_event_is_conflict(self):

        record = self.plan()

        self.add_retry_state(
            record,
            status="COMPLETE",
        )

        self.stage(record)

        report = self.queue(now=1001)

        self.assertEqual(report.review_count, 1)
        self.assertEqual(report.due_count, 0)

    def test_due_and_deferred_counts_are_distinct(self):

        for _ in range(3):
            self.plan()

        self.add_retry_state(self.plan())

        self.add_retry_state(
            self.plan(),
            status="REVIEW",
        )

        published = self.publish(self.plan())

        self.add_location(published)

        report = self.queue(
            now=1001,
            limit=2,
        )

        self.assertEqual(report.total_count, 6)
        self.assertEqual(report.pending_count, 4)
        self.assertEqual(report.deferred_count, 1)
        self.assertEqual(report.due_count, 3)
        self.assertEqual(report.remaining_due_count, 1)
        self.assertEqual(report.review_count, 1)
        self.assertEqual(report.complete_count, 1)

    def test_retry_review_sample_is_bounded(self):

        for _ in range(5):

            self.add_retry_state(
                self.plan(),
                status="REVIEW",
            )

        report = self.queue(
            now=1001,
            limit=2,
        )

        self.assertEqual(report.review_count, 5)
        self.assertEqual(len(report.review), 2)

    def test_retry_aware_queue_is_readonly(self):

        self.add_retry_state(self.plan())

        with closing(
            sqlite3.connect(
                self.database.as_uri() + "?mode=ro",
                uri=True,
            )
        ) as db:

            db.execute("PRAGMA foreign_keys = ON")
            db.execute("PRAGMA query_only = ON")

            report = read_archive_queue(
                db,
                "archive",
                now=1001,
            )

            self.assertEqual(report.deferred_count, 1)
            self.assertEqual(db.total_changes, 0)
            self.assertFalse(db.in_transaction)

    def test_invalid_schedule_timestamp_rejected(self):

        for now in (-1, True, 1.5, "1000"):

            with self.subTest(now=now):

                with self.assertRaises(ValueError):

                    self.queue(now=now)

    def test_retry_state_isolated_by_destination(self):

        archive = self.plan("archive")
        backup = self.plan("backup")

        self.add_retry_state(archive)

        first = self.queue(
            "archive",
            now=1001,
        )

        second = self.queue(
            "backup",
            now=1001,
        )

        self.assertEqual(first.due_count, 0)
        self.assertEqual(second.due_count, 1)

        self.assertEqual(
            second.pending[0].operation_id,
            backup.plan.operation_id,
        )


    def add_cleanup_state(
        self,
        record,
        location_id,
        *,
        state="AUTHORIZED",
        final_ctime_ns=None,
        event_id=None,
    ):

        if event_id is None:

            event_id = record.event.event_id

        completed_at = (
            "2026-12-30T12:00:00Z"
            if state == "COMPLETE"
            else None
        )

        with self.db:

            self.db.execute(
                """
                INSERT INTO archive_cleanup_state (
                    operation_id,
                    publication_event_id,
                    location_id,
                    state,
                    final_ctime_ns,
                    completed_at
                )
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    record.plan.operation_id,
                    event_id,
                    location_id,
                    state,
                    final_ctime_ns,
                    completed_at,
                ),
            )

    def cleaned_archive(self):

        record = self.publish(self.plan())

        location_id = self.add_location(
            record,
            snapshot=replace(
                record.event.snapshot,
                ctime_ns=4000,
            ),
        )

        self.add_cleanup_state(
            record,
            location_id,
            state="COMPLETE",
            final_ctime_ns=4000,
        )

        return record, location_id

    def test_authorized_archive_remains_complete(self):

        record = self.publish(self.plan())
        location_id = self.add_location(record)

        self.add_cleanup_state(record, location_id)

        report = self.queue()

        self.assertEqual(report.complete_count, 1)
        self.assertEqual(report.pending_count, 0)
        self.assertEqual(report.review_count, 0)

    def test_cleaned_archive_remains_complete(self):

        self.cleaned_archive()

        report = self.queue()

        self.assertEqual(report.complete_count, 1)
        self.assertEqual(report.pending_count, 0)
        self.assertEqual(report.review_count, 0)

    def test_cleaned_archive_with_completed_retry(self):

        record, _ = self.cleaned_archive()

        self.add_retry_state(
            record, status="COMPLETE"
        )

        report = self.queue(now=2000)

        self.assertEqual(report.complete_count, 1)
        self.assertEqual(report.review_count, 0)

    def test_authorized_state_cannot_explain_new_ctime(self):

        record = self.publish(self.plan())

        location_id = self.add_location(
            record,
            snapshot=replace(
                record.event.snapshot,
                ctime_ns=4000,
            ),
        )

        self.add_cleanup_state(record, location_id)

        report = self.queue()

        self.assertEqual(report.review_count, 1)
        self.assertEqual(report.complete_count, 0)

    def test_cleanup_completion_requires_matching_ctime(self):

        record = self.publish(self.plan())
        location_id = self.add_location(record)

        self.add_cleanup_state(
            record,
            location_id,
            state="COMPLETE",
            final_ctime_ns=4000,
        )

        report = self.queue()

        self.assertEqual(report.review_count, 1)
        self.assertEqual(report.complete_count, 0)

    def test_unexplained_ctime_change_requires_review(self):

        record = self.publish(self.plan())

        self.add_location(
            record,
            snapshot=replace(
                record.event.snapshot,
                ctime_ns=4000,
            ),
        )

        self.assertEqual(self.queue().review_count, 1)

    def test_cleanup_cannot_explain_inode_change(self):

        record, location_id = self.cleaned_archive()

        with self.db:

            self.db.execute(
                """
                UPDATE recording_locations SET inode = 999
                WHERE location_id = ?
                """,
                (location_id,),
            )

        self.assertEqual(self.queue().review_count, 1)

    def test_cleanup_requires_current_publication_event(self):

        planned = self.plan()
        published = self.publish(planned)

        location_id = self.add_location(published)

        self.add_cleanup_state(
            published,
            location_id,
            event_id=planned.event.event_id,
        )

        report = self.queue()

        self.assertEqual(report.review_count, 1)
        self.assertEqual(report.complete_count, 0)

    def test_cleanup_requires_matching_location(self):

        first = self.publish(self.plan())
        second = self.publish(self.plan())

        self.add_location(first)
        wrong_location = self.add_location(second)

        self.add_cleanup_state(first, wrong_location)

        report = self.queue()

        self.assertEqual(report.review_count, 1)
        self.assertEqual(report.complete_count, 1)

    def test_cleanup_before_publication_requires_review(self):

        record = self.plan()

        self.add_cleanup_state(
            record,
            record.plan.source_location_id,
        )

        report = self.queue()

        self.assertEqual(report.review_count, 1)
        self.assertEqual(report.pending_count, 0)

    def test_ended_cleaned_location_requires_review(self):

        _, location_id = self.cleaned_archive()

        with self.db:

            self.db.execute(
                """
                UPDATE recording_locations
                SET ended_at = '2026-12-30T12:00:00Z'
                WHERE location_id = ?
                """,
                (location_id,),
            )

        self.assertEqual(self.queue().review_count, 1)

    def test_cleanup_does_not_override_retry_review(self):

        record, _ = self.cleaned_archive()

        self.add_retry_state(
            record, status="REVIEW"
        )

        report = self.queue(now=2000)

        self.assertEqual(report.complete_count, 0)
        self.assertEqual(report.review_count, 1)

    def test_cleanup_queue_reads_do_not_modify_catalog(self):

        self.cleaned_archive()

        changes = self.db.total_changes

        self.db.execute("PRAGMA query_only = ON")

        for _ in range(3):

            self.assertEqual(
                self.queue().complete_count, 1
            )

        self.assertEqual(self.db.total_changes, changes)
        self.assertFalse(self.db.in_transaction)


    def test_registered_archive_selected_for_cleanup(self):

        record = self.publish(self.plan())
        self.add_location(record)

        report = self.queue(cleanup_limit=5)

        self.assertEqual(report.cleanup_pending_count, 1)
        self.assertEqual(
            report.cleanup_pending[0].operation_id,
            record.plan.operation_id,
        )

    def test_authorized_cleanup_selected(self):

        record = self.publish(self.plan())
        location = self.add_location(record)
        self.add_cleanup_state(record, location)

        report = self.queue(cleanup_limit=5)

        self.assertEqual(report.cleanup_authorized_count, 1)
        self.assertEqual(len(report.cleanup_pending), 1)

    def test_completed_cleanup_excluded(self):

        self.cleaned_archive()
        report = self.queue(cleanup_limit=5)

        self.assertEqual(report.cleanup_pending_count, 0)
        self.assertEqual(report.cleanup_pending, ())

    def test_unregistered_publication_excluded_from_cleanup(self):

        self.publish(self.plan())
        report = self.queue(cleanup_limit=5)

        self.assertEqual(report.pending_count, 1)
        self.assertEqual(report.cleanup_pending_count, 0)

    def test_conflicting_cleanup_excluded(self):

        record = self.publish(self.plan())
        self.add_location(
            record,
            snapshot=replace(record.event.snapshot, ctime_ns=4000),
        )

        report = self.queue(cleanup_limit=5)

        self.assertEqual(report.review_count, 1)
        self.assertEqual(report.cleanup_pending_count, 0)


    def test_cleanup_selection_is_bounded(self):

        for _ in range(5):
            self.add_location(self.publish(self.plan()))

        report = self.queue(cleanup_limit=2)

        self.assertEqual(report.cleanup_pending_count, 5)
        self.assertEqual(len(report.cleanup_pending), 2)
        self.assertEqual(report.remaining_cleanup_count, 3)

    def test_cleanup_selection_rotates_and_wraps(self):

        records = [self.publish(self.plan()) for _ in range(4)]

        for record in records:
            self.add_location(record)

        first = self.queue(cleanup_limit=3)

        second = self.queue(
            cleanup_limit=3,
            cleanup_after_event_id=first.cleanup_next_cursor,
        )

        self.assertEqual(
            [item.event_id for item in second.cleanup_pending],
            [records[i].event.event_id for i in (3, 0, 1)],
        )

    def test_cleanup_cursor_beyond_last_event_wraps(self):

        record = self.publish(self.plan())
        self.add_location(record)

        report = self.queue(
            cleanup_limit=1,
            cleanup_after_event_id=record.event.event_id + 100,
        )

        self.assertEqual(
            report.cleanup_pending[0].event_id,
            record.event.event_id,
        )

    def test_cleanup_selection_disabled_by_default(self):

        self.add_location(self.publish(self.plan()))
        report = self.queue()

        self.assertEqual(report.cleanup_pending_count, 1)
        self.assertEqual(report.cleanup_pending, ())
        self.assertIsNone(report.cleanup_next_cursor)


    def test_cleanup_respects_retry_review(self):

        record = self.publish(self.plan())
        self.add_location(record)
        self.add_retry_state(record, status="REVIEW")

        report = self.queue(now=2000, cleanup_limit=5)

        self.assertEqual(report.cleanup_pending_count, 0)
        self.assertEqual(report.review_count, 1)

    def test_cleanup_isolated_by_destination(self):

        self.add_location(self.publish(self.plan("backup")))

        self.assertEqual(
            self.queue(cleanup_limit=5).cleanup_pending_count, 0
        )
        self.assertEqual(
            self.queue("backup", cleanup_limit=5).cleanup_pending_count, 1
        )

    def test_cleanup_selection_is_read_only(self):

        self.add_location(self.publish(self.plan()))
        changes = self.db.total_changes

        self.db.execute("PRAGMA query_only = ON")
        self.queue(cleanup_limit=5)

        self.assertEqual(self.db.total_changes, changes)
        self.assertFalse(self.db.in_transaction)

    def test_invalid_cleanup_parameters_rejected(self):

        for value in (-1, True, 1001, "5"):
            with self.assertRaises(ValueError):
                self.queue(cleanup_limit=value)

        for value in (-1, 0, True, "5"):
            with self.assertRaises(ValueError):
                self.queue(cleanup_after_event_id=value)

    def test_cleanup_and_archive_selection_limits_independent(self):

        for _ in range(3):
            self.plan()
            self.add_location(self.publish(self.plan()))

        report = self.queue(limit=1, cleanup_limit=2)

        self.assertEqual(len(report.pending), 1)
        self.assertEqual(len(report.cleanup_pending), 2)
        self.assertEqual(report.total_count, 6)


if __name__ == "__main__":
    unittest.main()
