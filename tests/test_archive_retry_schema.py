"""Tests for persistent retry schema and version 5 migration."""

import sqlite3
import tempfile
import unittest

from contextlib import closing
from pathlib import Path
from uuid import uuid4

from wildlife_station.ingestion.file_snapshot import FileSnapshot

from wildlife_station.storage.catalog_store import (
    CATALOG_SCHEMA_VERSION,
    SCHEMA_V4_OBJECTS,
    SCHEMA_OBJECTS,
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

from wildlife_station.storage.archive_journal import plan_archive


def schema_objects(db):

    return {
        row[0]
        for row in db.execute(
            """
            SELECT name
            FROM sqlite_schema
            WHERE name NOT GLOB 'sqlite_*'
            """
        )
    }


def table_contents(db):

    return {
        table: db.execute(
            f"SELECT * FROM {table}"
        ).fetchall()
        for (table,) in db.execute(
            """
            SELECT name
            FROM sqlite_schema
            WHERE type = 'table'
                AND name NOT GLOB 'sqlite_*'
            """
        ).fetchall()
    }


def make_version_four(db):

    with db:

        db.execute("DROP TABLE archive_cleanup_cursor")
        db.execute(
            "DROP TABLE archive_cleanup_state"
        )

        db.execute(
            "DROP TABLE archive_discovery_state"
        )

        db.execute(
            "DROP TABLE archive_retry_state"
        )

        db.execute(
            "DROP INDEX idx_archive_event_identity"
        )

        db.execute("PRAGMA user_version = 4")


class FailingConnection(sqlite3.Connection):

    fail_retry_schema = False

    def execute(self, sql, parameters=()):

        if (
            self.fail_retry_schema
            and "CREATE TABLE archive_retry_state" in sql
        ):
            raise sqlite3.OperationalError(
                "Simulated retry schema failure"
            )

        return super().execute(sql, parameters)


class ArchiveRetrySchemaTests(unittest.TestCase):

    def setUp(self):

        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)

        self.database = (
            Path(temporary.name) / "catalog.db"
        )

        self.db = connect_catalog(self.database)
        self.addCleanup(self.db.close)

        initialize_catalog(self.db)

        self.first = self.create_plan(
            self.db,
            "first",
            1,
        )

        self.second = self.create_plan(
            self.db,
            "second",
            2,
        )

    def create_plan(self, db, name, number):

        for volume in ("incoming", "archive"):

            register_volume(
                db,
                volume,
                volume,
                f"{volume}-uuid",
            )

        registration = register_recording(
            db,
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
            db,
            operation_id=str(uuid4()),
            recording_id=registration.recording_id,
            destination_volume_id="archive",
            destination_filename=f"{name}.mp4",
        )

    def insert_retry(self, record=None, **overrides):

        record = self.first if record is None else record

        values = {
            "operation_id": record.plan.operation_id,
            "event_id": record.event.event_id,
            "status": "DEFERRED",
            "attempt_count": 1,
            "consecutive_waits": 1,
            "last_attempt_at": 1000,
            "next_attempt_at": 1030,
        }

        values.update(overrides)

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
                VALUES (
                    :operation_id,
                    :event_id,
                    :status,
                    :attempt_count,
                    :consecutive_waits,
                    :last_attempt_at,
                    :next_attempt_at
                )
                """,
                values,
            )

    def test_new_catalog_uses_current_version(self):

        self.assertEqual(CATALOG_SCHEMA_VERSION, 8)

        self.assertEqual(
            self.db.execute(
                "PRAGMA user_version"
            ).fetchone()[0],
            8,
        )

        self.assertEqual(
            schema_objects(self.db),
            SCHEMA_OBJECTS,
        )

    def test_catalog_contains_eleven_tables(self):

        self.assertEqual(
            len(table_contents(self.db)),
            11,
        )

    def test_version_four_migration_preserves_existing_rows(self):

        make_version_four(self.db)

        before = table_contents(self.db)

        self.assertEqual(
            schema_objects(self.db),
            SCHEMA_V4_OBJECTS,
        )

        initialize_catalog(self.db)

        after = table_contents(self.db)

        self.assertEqual(
            after.pop("archive_retry_state"),
            [],
        )

        self.assertEqual(
            after.pop("archive_discovery_state"),
            [],
        )

        self.assertEqual(
            after.pop("archive_cleanup_state"),
            [],
        )

        self.assertEqual(after.pop("archive_cleanup_cursor"), [])

        self.assertEqual(before, after)

    def test_version_four_migration_can_reopen(self):

        make_version_four(self.db)

        initialize_catalog(self.db)

        with closing(connect_catalog(self.database)) as db:

            initialize_catalog(db)

            self.assertEqual(
                schema_objects(db),
                SCHEMA_OBJECTS,
            )

    def test_incomplete_legacy_schema_rejected(self):

        make_version_four(self.db)

        self.db.execute(
            "DROP INDEX idx_current_recording_volume"
        )

        with self.assertRaises(ValueError):

            initialize_catalog(self.db)

        self.assertEqual(
            self.db.execute(
                "PRAGMA user_version"
            ).fetchone()[0],
            4,
        )

    def test_version_four_migration_rollback(self):

        with closing(
            sqlite3.connect(
                ":memory:",
                factory=FailingConnection,
            )
        ) as db:

            db.execute("PRAGMA foreign_keys = ON")

            initialize_catalog(db)

            self.create_plan(db, "rollback", 3)

            make_version_four(db)

            before = table_contents(db)

            db.fail_retry_schema = True

            with self.assertRaises(sqlite3.OperationalError):

                initialize_catalog(db)

            self.assertEqual(
                schema_objects(db),
                SCHEMA_V4_OBJECTS,
            )

            self.assertEqual(
                db.execute(
                    "PRAGMA user_version"
                ).fetchone()[0],
                4,
            )

            self.assertEqual(
                table_contents(db),
                before,
            )

            self.assertFalse(db.in_transaction)

            db.fail_retry_schema = False

            initialize_catalog(db)

            self.assertEqual(
                schema_objects(db),
                SCHEMA_OBJECTS,
            )

    def test_missing_retry_table_rejected(self):

        self.db.execute(
            "DROP TABLE archive_retry_state"
        )

        with self.assertRaises(ValueError):

            initialize_catalog(self.db)

    def test_wrong_event_identity_index_rejected(self):

        self.db.execute(
            "DROP INDEX idx_archive_event_identity"
        )

        self.db.execute(
            """
            CREATE UNIQUE INDEX idx_archive_event_identity
            ON archive_events (operation_id, event_id)
            """
        )

        with self.assertRaises(ValueError):

            initialize_catalog(self.db)

    def test_nonunique_event_index_rejected(self):

        self.db.execute(
            "DROP INDEX idx_archive_event_identity"
        )

        self.db.execute(
            """
            CREATE INDEX idx_archive_event_identity
            ON archive_events (event_id, operation_id)
            """
        )

        with self.assertRaises(ValueError):

            initialize_catalog(self.db)

    def test_missing_retry_foreign_keys_rejected(self):

        self.db.execute(
            "DROP TABLE archive_retry_state"
        )

        self.db.execute(
            """
            CREATE TABLE archive_retry_state (
                operation_id TEXT,
                event_id INTEGER,
                status TEXT,
                attempt_count INTEGER,
                consecutive_waits INTEGER,
                last_attempt_at INTEGER,
                next_attempt_at INTEGER
            )
            """
        )

        with self.assertRaises(ValueError):

            initialize_catalog(self.db)

    def test_valid_deferred_state(self):

        self.insert_retry()

        row = self.db.execute(
            """
            SELECT status, next_attempt_at
            FROM archive_retry_state
            """
        ).fetchone()

        self.assertEqual(
            row,
            ("DEFERRED", 1030),
        )

    def test_valid_ready_state(self):

        self.insert_retry(
            status="READY",
            consecutive_waits=0,
            next_attempt_at=None,
        )

        self.assertEqual(
            self.db.execute(
                "SELECT status FROM archive_retry_state"
            ).fetchone()[0],
            "READY",
        )

    def test_valid_review_state(self):

        self.insert_retry(
            status="REVIEW",
            consecutive_waits=0,
            next_attempt_at=None,
        )

        self.assertEqual(
            self.db.execute(
                "SELECT status FROM archive_retry_state"
            ).fetchone()[0],
            "REVIEW",
        )

    def test_valid_complete_state(self):

        self.insert_retry(
            status="COMPLETE",
            consecutive_waits=0,
            next_attempt_at=None,
        )

        self.assertEqual(
            self.db.execute(
                "SELECT status FROM archive_retry_state"
            ).fetchone()[0],
            "COMPLETE",
        )

    def test_duplicate_retry_state_rejected(self):

        self.insert_retry()

        with self.assertRaises(sqlite3.IntegrityError):

            self.insert_retry()

    def test_unknown_operation_rejected(self):

        with self.assertRaises(sqlite3.IntegrityError):

            self.insert_retry(
                operation_id=str(uuid4()),
            )

    def test_unknown_event_rejected(self):

        with self.assertRaises(sqlite3.IntegrityError):

            self.insert_retry(event_id=999)

    def test_event_from_other_operation_rejected(self):

        with self.assertRaises(sqlite3.IntegrityError):

            self.insert_retry(
                event_id=self.second.event.event_id,
            )

    def test_invalid_status_rejected(self):

        with self.assertRaises(sqlite3.IntegrityError):

            self.insert_retry(status="UNKNOWN")

    def test_invalid_attempt_counters_rejected(self):

        for changes in (
            {"attempt_count": 0},
            {"attempt_count": -1},
            {"attempt_count": 1.5},
            {"consecutive_waits": -1},
            {"consecutive_waits": 2},
            {"consecutive_waits": 0},
        ):

            with self.subTest(changes=changes):

                with self.assertRaises(sqlite3.IntegrityError):

                    self.insert_retry(**changes)

    def test_invalid_deferred_deadlines_rejected(self):

        for deadline in (
            None,
            999,
            1000,
            1030.5,
        ):

            with self.subTest(deadline=deadline):

                with self.assertRaises(sqlite3.IntegrityError):

                    self.insert_retry(
                        next_attempt_at=deadline,
                    )

    def test_nondeferred_states_cannot_have_deadlines(self):

        for status in (
            "READY",
            "REVIEW",
            "COMPLETE",
        ):

            with self.subTest(status=status):

                with self.assertRaises(sqlite3.IntegrityError):

                    self.insert_retry(
                        status=status,
                        consecutive_waits=0,
                    )

    def test_negative_timestamp_rejected(self):

        with self.assertRaises(sqlite3.IntegrityError):

            self.insert_retry(last_attempt_at=-1)

    def test_referenced_event_cannot_be_deleted(self):

        self.insert_retry()

        with self.assertRaises(sqlite3.IntegrityError):

            with self.db:

                self.db.execute(
                    """
                    DELETE FROM archive_events
                    WHERE event_id = ?
                    """,
                    (self.first.event.event_id,),
                )

    def test_retry_state_survives_reopen(self):

        self.insert_retry()

        before = table_contents(self.db)

        with closing(connect_catalog(self.database)) as db:

            initialize_catalog(db)

            self.assertEqual(
                table_contents(db),
                before,
            )

    def test_catalog_integrity(self):

        self.insert_retry()
        self.insert_retry(record=self.second)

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
