"""Tests for transactional archive operation planning."""

import sqlite3
import tempfile
import unittest

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from threading import Barrier
from uuid import uuid4

from wildlife_station.ingestion.file_snapshot import FileSnapshot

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

from wildlife_station.storage.archive_journal import (
    ArchiveJournalConflict,
    ArchiveState,
    plan_archive,
    read_archive_record,
)


class ArchiveJournalTests(unittest.TestCase):

    def setUp(self):
        self.db = connect_catalog(":memory:")
        self.addCleanup(self.db.close)

        initialize_catalog(self.db)

        for volume_id, uuid in (
            ("incoming", "source-uuid"),
            ("archive", "destination-uuid"),
            ("archive-2", "second-destination-uuid"),
            ("unverified", None),
        ):
            register_volume(
                self.db,
                volume_id,
                volume_id,
                uuid,
            )

        self.snapshot = FileSnapshot(
            device=1,
            inode=10,
            size=100,
            mtime_ns=1000,
            ctime_ns=1000,
        )

        first = register_recording(
            self.db,
            volume_id="incoming",
            camera_id="umbra",
            relative_path="video.mp4",
            identity=ContentIdentity(
                "a" * 64,
                self.snapshot,
            ),
        )

        second = register_recording(
            self.db,
            volume_id="incoming",
            camera_id="umbra",
            relative_path="other.mp4",
            identity=ContentIdentity(
                "b" * 64,
                FileSnapshot(1, 11, 100, 1000, 1000),
            ),
        )

        self.recording_id = first.recording_id
        self.other_recording_id = second.recording_id
        self.operation_id = str(uuid4())

    def arguments(self):
        return {
            "operation_id": self.operation_id,
            "recording_id": self.recording_id,
            "destination_volume_id": "archive",
            "destination_filename": "video.mp4",
        }

    def plan(self, **overrides):
        values = self.arguments()
        values.update(overrides)

        return plan_archive(self.db, **values)

    def counts(self):
        return tuple(
            self.db.execute(
                f"SELECT COUNT(*) FROM {table}"
            ).fetchone()[0]
            for table in (
                "archive_operations",
                "archive_events",
            )
        )

    def test_planned_operation_created(self):
        result = self.plan()

        self.assertEqual(
            result.event.state,
            ArchiveState.PLANNED,
        )

        self.assertEqual(
            result.plan.operation_id,
            self.operation_id,
        )

        self.assertEqual(
            result.plan.source_snapshot,
            self.snapshot,
        )

        self.assertEqual(
            result.plan.expected_sha256,
            "a" * 64,
        )

        self.assertEqual(
            result.plan.temporary_name,
            f".shadefeed-{self.operation_id}.part",
        )

        self.assertEqual(self.counts(), (1, 1))

        self.assertEqual(
            self.db.execute(
                """
                SELECT COUNT(*)
                FROM recording_locations
                WHERE ended_at IS NULL
                """
            ).fetchone()[0],
            2,
        )

    def test_identical_plan_is_idempotent(self):
        first = self.plan()
        second = self.plan()

        self.assertEqual(first, second)
        self.assertEqual(self.counts(), (1, 1))

    def test_existing_operation_cannot_be_changed(self):
        self.plan()

        with self.assertRaises(ArchiveJournalConflict):
            self.plan(destination_filename="different.mp4")

        self.assertEqual(self.counts(), (1, 1))

    def test_duplicate_destination_reservation_rejected(self):
        self.plan()

        with self.assertRaises(ArchiveJournalConflict):
            self.plan(
                operation_id=str(uuid4()),
                recording_id=self.other_recording_id,
            )

    def test_duplicate_source_destination_pair_rejected(self):
        self.plan()

        with self.assertRaises(ArchiveJournalConflict):
            self.plan(
                operation_id=str(uuid4()),
                destination_filename="second.mp4",
            )

    def test_same_filename_on_separate_volumes(self):
        self.plan()

        self.plan(
            operation_id=str(uuid4()),
            destination_volume_id="archive-2",
        )

        self.assertEqual(self.counts(), (2, 2))

    def test_unknown_recording_rejected(self):
        with self.assertRaises(ArchiveJournalConflict):
            self.plan(recording_id="unknown")

    def test_inactive_source_location_rejected(self):
        self.db.execute(
            """
            UPDATE recording_locations
            SET ended_at = '2026-12-28T15:00:00Z'
            WHERE recording_id = ?
            """,
            (self.recording_id,),
        )
        self.db.commit()

        with self.assertRaises(ArchiveJournalConflict):
            self.plan()

    def test_unknown_destination_volume_rejected(self):
        with self.assertRaises(ValueError):
            self.plan(destination_volume_id="unknown")

    def test_destination_requires_filesystem_uuid(self):
        with self.assertRaises(ArchiveJournalConflict):
            self.plan(destination_volume_id="unverified")

    def test_source_content_size_mismatch(self):
        self.db.execute(
            "UPDATE contents SET size_bytes = 101 "
            "WHERE sha256 = ?",
            ("a" * 64,),
        )
        self.db.commit()

        with self.assertRaises(ArchiveJournalConflict):
            self.plan()

    def test_source_cannot_be_its_own_destination(self):
        with self.assertRaises(ArchiveJournalConflict):
            self.plan(
                destination_volume_id="incoming",
                destination_filename="video.mp4",
            )

    def test_invalid_operation_identifier(self):
        for identifier in ("invalid", None, "../escape"):
            with self.subTest(identifier=identifier):
                with self.assertRaises(ValueError):
                    self.plan(operation_id=identifier)

    def test_invalid_destination_filename(self):
        for filename in (
            "../video.mp4",
            "/video.mp4",
            ".hidden.mp4",
            "video.txt",
        ):
            with self.subTest(filename=filename):
                with self.assertRaises(ValueError):
                    self.plan(destination_filename=filename)

    def test_invalid_identifiers_rejected(self):
        for changes in (
            {"recording_id": ""},
            {"destination_volume_id": None},
            {"recording_id": "a\x00b"},
        ):
            with self.subTest(changes=changes):
                with self.assertRaises(ValueError):
                    self.plan(**changes)

    def test_missing_operation_returns_none(self):
        self.assertIsNone(
            read_archive_record(
                self.db,
                self.operation_id,
            )
        )

    def test_operation_without_event_rejected(self):
        self.plan()

        self.db.execute("DELETE FROM archive_events")
        self.db.commit()

        with self.assertRaises(ArchiveJournalConflict):
            read_archive_record(
                self.db,
                self.operation_id,
            )

    def test_failed_initial_event_rolls_back_operation(self):
        self.db.execute(
            """
            CREATE TRIGGER simulate_event_failure
            BEFORE INSERT ON archive_events
            BEGIN
                SELECT RAISE(ABORT, 'Simulated failure');
            END
            """
        )
        self.db.commit()

        with self.assertRaises(sqlite3.IntegrityError):
            self.plan()

        self.assertEqual(self.counts(), (0, 0))
        self.assertFalse(self.db.in_transaction)

        self.db.execute("DROP TRIGGER simulate_event_failure")
        self.db.commit()

        self.plan()

        self.assertEqual(self.counts(), (1, 1))

    def test_active_transaction_rejected(self):
        self.db.execute("BEGIN")

        with self.assertRaises(ValueError):
            self.plan()

        self.assertTrue(self.db.in_transaction)
        self.db.rollback()

    def test_foreign_keys_required(self):
        self.db.execute("PRAGMA foreign_keys = OFF")

        with self.assertRaises(ValueError):
            self.plan()

    def test_unrelated_database_rejected(self):
        with closing(connect_catalog(":memory:")) as db:

            with self.assertRaises(ValueError):
                plan_archive(db, **self.arguments())

    def test_archive_intention_persists_after_reopening(self):
        expected = self.plan()

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "catalog.db"

            with closing(connect_catalog(path)) as db:
                self.db.backup(db)

            with closing(connect_catalog(path)) as db:
                initialize_catalog(db)

                actual = read_archive_record(
                    db, self.operation_id
                )

        self.assertEqual(expected, actual)

    def test_concurrent_planning_creates_one_operation(self):

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "catalog.db"

            with closing(connect_catalog(path)) as db:
                self.db.backup(db)

            barrier = Barrier(2)

            def worker():
                with closing(connect_catalog(path)) as db:
                    barrier.wait(timeout=10)
                    return plan_archive(
                        db,
                        **self.arguments(),
                    )

            with ThreadPoolExecutor(max_workers=2) as pool:
                tasks = [
                    pool.submit(worker),
                    pool.submit(worker),
                ]

                results = [
                    task.result(timeout=15)
                    for task in tasks
                ]

            self.assertEqual(results[0], results[1])

            with closing(connect_catalog(path)) as db:

                self.assertEqual(
                    db.execute(
                        "SELECT COUNT(*) FROM archive_operations"
                    ).fetchone()[0],
                    1,
                )

                self.assertEqual(
                    db.execute(
                        "SELECT COUNT(*) FROM archive_events"
                    ).fetchone()[0],
                    1,
                )


if __name__ == "__main__":
    unittest.main()
