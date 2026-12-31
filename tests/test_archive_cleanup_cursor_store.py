"""Tests for transactional cleanup cursor persistence."""

import sqlite3
import tempfile
import unittest

from contextlib import closing
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from wildlife_station.ingestion.file_snapshot import FileSnapshot
from wildlife_station.storage.catalog_store import (
    connect_catalog, initialize_catalog,
)
from wildlife_station.storage.catalog_registration import (
    register_volume, register_recording,
)
from wildlife_station.storage.content_identity import ContentIdentity
from wildlife_station.storage.archive_journal import plan_archive

from wildlife_station.storage import archive_cleanup_cursor_store as module
from wildlife_station.storage.archive_cleanup_cursor_store import (
    ArchiveCleanupCursor,
    CleanupCursorStoreError,
    CleanupCursorWriteStatus,
    load_cleanup_cursor,
    save_cleanup_cursor,
)


class CleanupCursorStoreTests(unittest.TestCase):

    def setUp(self):

        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)

        self.path = Path(temporary.name) / "catalog.db"
        self.db = connect_catalog(self.path)
        self.addCleanup(self.db.close)

        initialize_catalog(self.db)

        for volume in ("incoming", "archive", "backup"):
            register_volume(
                self.db, volume, volume, f"{volume}-uuid"
            )

        self.counter = 0

        self.first = self.create_event("archive")
        self.second = self.create_event("archive")
        self.backup = self.create_event("backup")
        self.planned = self.create_event("archive", published=False)

    def create_event(self, destination, published=True):

        self.counter += 1
        number = self.counter
        digest = f"{number:064x}"
        filename = f"recording-{number}.mp4"

        registration = register_recording(
            self.db,
            volume_id="incoming",
            camera_id="umbra",
            relative_path=filename,
            identity=ContentIdentity(
                sha256=digest,
                snapshot=FileSnapshot(
                    1, number, 100, 1000, 1000
                ),
            ),
        )

        record = plan_archive(
            self.db,
            operation_id=str(uuid4()),
            recording_id=registration.recording_id,
            destination_volume_id=destination,
            destination_filename=filename,
        )

        if not published:
            return record.event.event_id

        with self.db:

            event = self.db.execute(
                """
                INSERT INTO archive_events (
                    operation_id, state, reason,
                    verified_sha256, device, inode,
                    size_bytes, mtime_ns, ctime_ns
                )
                VALUES (?, 'PUBLISHED', 'Test publication',
                        ?, 2, ?, 100, 2000, 3000)
                """,
                (record.plan.operation_id, digest, number + 10),
            )

        return event.lastrowid

    def load(self, volume="archive"):
        return load_cleanup_cursor(self.db, volume)

    def save(self, event, expected=None, volume="archive"):
        return save_cleanup_cursor(
            self.db, volume, event, expected_cursor=expected
        )

    def test_initial_cursor_absent(self):

        self.assertIsNone(self.load())

    def test_cursor_created(self):

        result = self.save(self.first)

        self.assertEqual(result.status, CleanupCursorWriteStatus.CREATED)
        self.assertEqual(result.cursor.last_event_id, self.first)
        self.assertEqual(self.load(), result.cursor)

    def test_cursor_updated(self):

        first = self.save(self.first).cursor
        second = self.save(self.second, first)

        self.assertEqual(second.status, CleanupCursorWriteStatus.UPDATED)
        self.assertEqual(self.load().last_event_id, self.second)

    def test_retry_is_idempotent(self):

        first = self.save(self.first)
        changes = self.db.total_changes

        second = self.save(self.first)

        self.assertEqual(second.status, CleanupCursorWriteStatus.UNCHANGED)
        self.assertEqual(first.cursor, second.cursor)
        self.assertEqual(self.db.total_changes, changes)

    def test_cursor_can_wrap(self):

        second = self.save(self.second).cursor
        wrapped = self.save(self.first, second)

        self.assertEqual(wrapped.cursor.last_event_id, self.first)
        self.assertEqual(wrapped.status, CleanupCursorWriteStatus.UPDATED)

    def test_cursor_restored_after_reopen(self):

        expected = self.save(self.first).cursor

        with closing(connect_catalog(self.path)) as db:

            self.assertEqual(
                load_cleanup_cursor(db, "archive"),
                expected,
            )

    def test_stale_concurrent_update_rejected(self):

        first = self.save(self.first).cursor

        with closing(connect_catalog(self.path)) as db:

            save_cleanup_cursor(
                db, "archive", self.second,
                expected_cursor=first,
            )

        with self.assertRaises(CleanupCursorStoreError):
            self.save(self.first, first)

        self.assertEqual(self.load().last_event_id, self.second)

    def test_stale_update_after_full_rotation_rejected(self):

        first = self.save(self.first).cursor
        second = self.save(self.second, first).cursor
        wrapped = self.save(self.first, second).cursor

        self.assertNotEqual(first, wrapped)

        with self.assertRaises(CleanupCursorStoreError):
            self.save(self.second, first)

    def test_volume_isolation(self):

        archive = self.save(self.first).cursor
        backup = self.save(self.backup, volume="backup").cursor

        self.assertEqual(self.load("archive"), archive)
        self.assertEqual(self.load("backup"), backup)

    def test_wrong_and_unknown_events_rejected(self):

        for event in (self.backup, 999999):
            with self.assertRaises(CleanupCursorStoreError):
                self.save(event)

        self.assertIsNone(self.load())

    def test_unpublished_event_rejected(self):

        with self.assertRaises(CleanupCursorStoreError):
            self.save(self.planned)

        self.assertIsNone(self.load())

    def test_unknown_volume_rejected(self):

        with self.assertRaises(CleanupCursorStoreError):
            self.load("missing")

    def test_volume_without_uuid_rejected(self):

        register_volume(self.db, "unidentified", "Unidentified")

        with self.assertRaises(CleanupCursorStoreError):
            self.load("unidentified")

    def test_invalid_parameters_rejected(self):

        for event in (0, -1, True, "1", 2**63):
            with self.assertRaises(ValueError):
                self.save(event)

    def test_wrong_expected_scope_rejected(self):

        backup = self.save(self.backup, volume="backup").cursor

        with self.assertRaises(ValueError):
            self.save(self.first, backup)

    def test_clock_rollback_rejected(self):

        self.save(self.first)

        with self.db:

            self.db.execute(
                """
                UPDATE archive_cleanup_cursor
                SET updated_at = '2099-01-01T00:00:00.000000Z'
                """
            )

        current = self.load()

        with self.assertRaises(CleanupCursorStoreError):
            self.save(self.second, current)

        self.assertEqual(self.load(), current)

    def test_conflicting_persistent_event_rejected(self):

        self.save(self.first)

        with self.db:

            self.db.execute(
                "UPDATE archive_cleanup_cursor SET last_event_id = ?",
                (self.backup,),
            )

        with self.assertRaises(CleanupCursorStoreError):
            self.load()

    def test_read_only_connection_supported(self):

        expected = self.save(self.first).cursor

        with closing(sqlite3.connect(
            self.path.as_uri() + "?mode=ro", uri=True
        )) as db:

            db.execute("PRAGMA foreign_keys = ON")
            db.execute("PRAGMA query_only = ON")

            self.assertEqual(
                load_cleanup_cursor(db, "archive"), expected
            )
            self.assertEqual(db.total_changes, 0)
            self.assertFalse(db.in_transaction)

    def test_active_transaction_rejected(self):

        self.db.execute("BEGIN")

        try:
            with self.assertRaises(ValueError):
                self.load()
        finally:
            self.db.rollback()

    def test_failed_verification_rolls_back(self):

        with patch.object(
            module, "_read_cursor", side_effect=[None, None]
        ):
            with self.assertRaises(CleanupCursorStoreError):
                self.save(self.first)

        self.assertIsNone(self.load())
        self.assertFalse(self.db.in_transaction)

    def test_historical_publication_remains_valid(self):

        expected = self.save(self.first).cursor

        with self.db:

            self.db.execute(
                """
                INSERT INTO archive_events (
                    operation_id, state, reason
                )
                SELECT operation_id, 'REVIEW', 'Test review'
                FROM archive_events
                WHERE event_id = ?
                """,
                (self.first,),
            )

        self.assertEqual(self.load(), expected)

    def test_invalid_timestamp_rejected(self):

        with self.assertRaises(ValueError):
            ArchiveCleanupCursor("archive", self.first, "invalidZ")


if __name__ == "__main__":
    unittest.main()
