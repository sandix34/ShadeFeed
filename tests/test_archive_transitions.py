"""Tests for transactional archive state transitions."""

import sqlite3
import tempfile
import unittest

from contextlib import closing
from dataclasses import replace
from pathlib import Path

from wildlife_station.ingestion.file_snapshot import FileSnapshot

from wildlife_station.storage.catalog_store import (
    connect_catalog,
    initialize_catalog,
)

from wildlife_station.storage.archive_journal import (
    ArchiveJournalConflict,
    ArchiveState,
    plan_archive,
    read_archive_record,
    read_archive_history,
    record_staged,
    record_published,
    record_review,
)

from wildlife_station.storage.verified_copy import StagedCopy
from wildlife_station.storage.archive_publication import PublishedCopy


OPERATION_ID = "11111111-1111-4111-8111-111111111111"
UNKNOWN_ID = "22222222-2222-4222-8222-222222222222"
DIGEST = "a" * 64


class ArchiveTransitionTests(unittest.TestCase):

    def setUp(self):
        self.db = connect_catalog(":memory:")
        self.addCleanup(self.db.close)

        initialize_catalog(self.db)

        self.db.executemany(
            """
            INSERT INTO storage_volumes (
                volume_id, label, filesystem_uuid
            )
            VALUES (?, ?, ?)
            """,
            (
                ("incoming", "Incoming", "source-uuid"),
                ("archive", "Archive", "destination-uuid"),
            ),
        )

        self.db.execute(
            """
            INSERT INTO contents (sha256, size_bytes)
            VALUES (?, 100)
            """,
            (DIGEST,),
        )

        self.db.execute(
            """
            INSERT INTO recordings (
                recording_id, camera_id,
                original_filename, sha256
            )
            VALUES ('recording-1', 'umbra', 'video.mp4', ?)
            """,
            (DIGEST,),
        )

        self.db.execute(
            """
            INSERT INTO recording_locations (
                recording_id, volume_id, relative_path,
                device, inode, size_bytes, mtime_ns, ctime_ns
            )
            VALUES (
                'recording-1', 'incoming', 'video.mp4',
                1, 10, 100, 1000, 1000
            )
            """
        )

        self.db.commit()

        self.planned = plan_archive(
            self.db,
            operation_id=OPERATION_ID,
            recording_id="recording-1",
            destination_volume_id="archive",
            destination_filename="video.mp4",
        )

        self.staged = StagedCopy(
            operation_id=OPERATION_ID,
            temporary_name=self.planned.plan.temporary_name,
            sha256=DIGEST,
            source_path=Path("/incoming/video.mp4"),
            source_snapshot=FileSnapshot(
                1, 10, 100, 1000, 1000
            ),
            staged_snapshot=FileSnapshot(
                2, 20, 100, 2000, 2000
            ),
        )

        self.published = PublishedCopy(
            operation_id=OPERATION_ID,
            temporary_name=self.planned.plan.temporary_name,
            final_name="video.mp4",
            sha256=DIGEST,
            published_snapshot=FileSnapshot(
                2, 20, 100, 2000, 3000
            ),
        )

    def assert_state(self, expected):
        record = read_archive_record(
            self.db, OPERATION_ID
        )
        self.assertEqual(record.event.state, expected)

    def history_states(self):
        return [
            event.state
            for event in read_archive_history(
                self.db, OPERATION_ID
            )
        ]

    def test_planned_to_staged(self):
        result = record_staged(self.db, self.staged)

        self.assertEqual(
            result.event.state, ArchiveState.STAGED
        )
        self.assertEqual(
            result.event.verified_sha256, DIGEST
        )
        self.assertEqual(
            result.event.snapshot,
            self.staged.staged_snapshot,
        )

    def test_staged_to_published(self):
        record_staged(self.db, self.staged)
        result = record_published(
            self.db, self.published
        )

        self.assertEqual(
            result.event.state, ArchiveState.PUBLISHED
        )
        self.assertEqual(
            result.event.snapshot,
            self.published.published_snapshot,
        )

    def test_staged_retry_is_idempotent(self):
        first = record_staged(self.db, self.staged)
        second = record_staged(self.db, self.staged)

        self.assertEqual(first, second)
        self.assertEqual(len(self.history_states()), 2)

    def test_published_retry_is_idempotent(self):
        record_staged(self.db, self.staged)

        first = record_published(
            self.db, self.published
        )
        second = record_published(
            self.db, self.published
        )

        self.assertEqual(first, second)
        self.assertEqual(len(self.history_states()), 3)

    def test_publication_without_staging_rejected(self):
        with self.assertRaises(ArchiveJournalConflict):
            record_published(self.db, self.published)

        self.assert_state(ArchiveState.PLANNED)

    def test_backward_transition_rejected(self):
        record_staged(self.db, self.staged)
        record_published(self.db, self.published)

        with self.assertRaises(ArchiveJournalConflict):
            record_staged(self.db, self.staged)

        self.assert_state(ArchiveState.PUBLISHED)

    def test_wrong_source_snapshot_rejected(self):
        invalid = replace(
            self.staged,
            source_snapshot=FileSnapshot(
                1, 99, 100, 1000, 1000
            ),
        )

        with self.assertRaises(ArchiveJournalConflict):
            record_staged(self.db, invalid)

    def test_wrong_source_path_rejected(self):
        invalid = replace(
            self.staged,
            source_path=Path("/incoming/other.mp4"),
        )

        with self.assertRaises(ArchiveJournalConflict):
            record_staged(self.db, invalid)

    def test_wrong_temporary_name_rejected(self):
        invalid = replace(
            self.staged,
            temporary_name="wrong.part",
        )

        with self.assertRaises(ArchiveJournalConflict):
            record_staged(self.db, invalid)

    def test_wrong_staged_hash_rejected(self):
        invalid = replace(
            self.staged, sha256="b" * 64
        )

        with self.assertRaises(ArchiveJournalConflict):
            record_staged(self.db, invalid)

    def test_wrong_staged_size_rejected(self):
        invalid = replace(
            self.staged,
            staged_snapshot=FileSnapshot(
                2, 20, 99, 2000, 2000
            ),
        )

        with self.assertRaises(ArchiveJournalConflict):
            record_staged(self.db, invalid)

    def test_invalid_staged_snapshot_rejected(self):
        for snapshot in (
            FileSnapshot(-1, 20, 100, 2000, 2000),
            FileSnapshot(2, 0, 100, 2000, 2000),
        ):
            with self.subTest(snapshot=snapshot):
                invalid = replace(
                    self.staged,
                    staged_snapshot=snapshot,
                )

                with self.assertRaises(
                    ArchiveJournalConflict
                ):
                    record_staged(self.db, invalid)

    def test_conflicting_staging_retry_rejected(self):
        record_staged(self.db, self.staged)

        invalid = replace(
            self.staged,
            staged_snapshot=FileSnapshot(
                2, 21, 100, 2000, 2000
            ),
        )

        with self.assertRaises(ArchiveJournalConflict):
            record_staged(self.db, invalid)

    def test_wrong_publication_names_rejected(self):
        record_staged(self.db, self.staged)

        for invalid in (
            replace(
                self.published, final_name="other.mp4"
            ),
            replace(
                self.published, temporary_name="wrong.part"
            ),
        ):
            with self.subTest(result=invalid):
                with self.assertRaises(
                    ArchiveJournalConflict
                ):
                    record_published(self.db, invalid)

    def test_wrong_publication_hash_rejected(self):
        record_staged(self.db, self.staged)

        invalid = replace(
            self.published, sha256="b" * 64
        )

        with self.assertRaises(ArchiveJournalConflict):
            record_published(self.db, invalid)

    def test_changed_publication_identity_rejected(self):
        record_staged(self.db, self.staged)

        for snapshot in (
            FileSnapshot(3, 20, 100, 2000, 3000),
            FileSnapshot(2, 21, 100, 2000, 3000),
            FileSnapshot(2, 20, 99, 2000, 3000),
            FileSnapshot(2, 20, 100, 2100, 3000),
        ):
            with self.subTest(snapshot=snapshot):
                invalid = replace(
                    self.published,
                    published_snapshot=snapshot,
                )

                with self.assertRaises(
                    ArchiveJournalConflict
                ):
                    record_published(self.db, invalid)

        self.assert_state(ArchiveState.STAGED)

    def test_hard_link_ctime_change_allowed(self):
        record_staged(self.db, self.staged)
        record_published(self.db, self.published)

        self.assert_state(ArchiveState.PUBLISHED)

    def test_conflicting_publication_retry_rejected(self):
        record_staged(self.db, self.staged)
        record_published(self.db, self.published)

        invalid = replace(
            self.published,
            published_snapshot=FileSnapshot(
                2, 20, 100, 2000, 4000
            ),
        )

        with self.assertRaises(ArchiveJournalConflict):
            record_published(self.db, invalid)

    def test_review_from_planned(self):
        record_review(
            self.db, OPERATION_ID, "Copy interrupted"
        )

        self.assert_state(ArchiveState.REVIEW)

    def test_review_preserves_staged_evidence(self):
        record_staged(self.db, self.staged)
        record_review(
            self.db, OPERATION_ID, "Staging uncertain"
        )

        history = read_archive_history(
            self.db, OPERATION_ID
        )

        self.assertEqual(
            history[1].snapshot,
            self.staged.staged_snapshot,
        )
        self.assertEqual(
            history[-1].state, ArchiveState.REVIEW
        )

    def test_review_preserves_publication_evidence(self):
        record_staged(self.db, self.staged)
        record_published(self.db, self.published)
        record_review(
            self.db, OPERATION_ID, "Archive uncertain"
        )

        self.assertEqual(
            self.history_states(),
            [
                ArchiveState.PLANNED,
                ArchiveState.STAGED,
                ArchiveState.PUBLISHED,
                ArchiveState.REVIEW,
            ],
        )

    def test_review_retry_is_idempotent(self):
        first = record_review(
            self.db, OPERATION_ID, "Interrupted"
        )
        second = record_review(
            self.db, OPERATION_ID, "Interrupted"
        )

        self.assertEqual(first, second)

        with self.assertRaises(ArchiveJournalConflict):
            record_review(
                self.db, OPERATION_ID, "Different reason"
            )

    def test_review_blocks_progression(self):
        record_review(
            self.db, OPERATION_ID, "Interrupted"
        )

        with self.assertRaises(ArchiveJournalConflict):
            record_staged(self.db, self.staged)

        with self.assertRaises(ArchiveJournalConflict):
            record_published(self.db, self.published)

        self.assert_state(ArchiveState.REVIEW)

    def test_unknown_operation_rejected(self):
        invalid = replace(
            self.staged, operation_id=UNKNOWN_ID
        )

        with self.assertRaises(ArchiveJournalConflict):
            record_staged(self.db, invalid)

        with self.assertRaises(ArchiveJournalConflict):
            record_review(
                self.db, UNKNOWN_ID, "Unknown operation"
            )

    def test_invalid_result_types_rejected(self):
        with self.assertRaises(ValueError):
            record_staged(self.db, None)

        with self.assertRaises(ValueError):
            record_published(self.db, None)

    def test_transaction_rollback_on_event_failure(self):
        self.db.execute(
            """
            CREATE TRIGGER reject_staging
            BEFORE INSERT ON archive_events
            WHEN NEW.state = 'STAGED'
            BEGIN
                SELECT RAISE(ABORT, 'Simulated failure');
            END
            """
        )
        self.db.commit()

        with self.assertRaises(sqlite3.IntegrityError):
            record_staged(self.db, self.staged)

        self.assert_state(ArchiveState.PLANNED)
        self.assertEqual(len(self.history_states()), 1)
        self.assertFalse(self.db.in_transaction)

        self.db.execute("DROP TRIGGER reject_staging")
        self.db.commit()

        record_staged(self.db, self.staged)
        self.assert_state(ArchiveState.STAGED)

    def test_original_catalog_records_unchanged(self):
        tables = (
            "recordings",
            "recording_locations",
            "contents",
        )

        before = {
            table: self.db.execute(
                f"SELECT * FROM {table}"
            ).fetchall()
            for table in tables
        }

        record_staged(self.db, self.staged)
        record_published(self.db, self.published)

        after = {
            table: self.db.execute(
                f"SELECT * FROM {table}"
            ).fetchall()
            for table in tables
        }

        self.assertEqual(before, after)

    def test_history_persisted_after_reopening(self):
        record_staged(self.db, self.staged)
        record_published(self.db, self.published)

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "catalog.db"

            with closing(connect_catalog(path)) as db:
                self.db.backup(db)

            with closing(connect_catalog(path)) as db:
                initialize_catalog(db)

                history = read_archive_history(
                    db, OPERATION_ID
                )

                self.assertEqual(
                    [event.state for event in history],
                    [
                        ArchiveState.PLANNED,
                        ArchiveState.STAGED,
                        ArchiveState.PUBLISHED,
                    ],
                )

                self.assertEqual(
                    db.execute(
                        "PRAGMA integrity_check"
                    ).fetchone()[0],
                    "ok",
                )

                self.assertEqual(
                    db.execute(
                        "PRAGMA foreign_key_check"
                    ).fetchall(),
                    [],
                )


if __name__ == "__main__":
    unittest.main()