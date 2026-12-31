"""Tests for archive cleanup state and catalog versions 7 and 8."""

import sqlite3
import tempfile
import unittest

from contextlib import closing
from pathlib import Path
from uuid import uuid4

from wildlife_station.ingestion.file_snapshot import FileSnapshot

from wildlife_station.storage.catalog_store import (
    CATALOG_SCHEMA_VERSION,
    SCHEMA_V6_OBJECTS,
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
        name for (name,) in db.execute(
            """
            SELECT name FROM sqlite_schema
            WHERE name NOT GLOB 'sqlite_*'
            """
        )
    }


def table_contents(db):

    return {
        name: db.execute(
            f"SELECT * FROM {name}"
        ).fetchall()

        for (name,) in db.execute(
            """
            SELECT name FROM sqlite_schema
            WHERE type = 'table'
            AND name NOT GLOB 'sqlite_*'
            """
        ).fetchall()
    }


def make_version_six(db):

    with db:

        db.execute("DROP TABLE archive_cleanup_cursor")
        db.execute("DROP TABLE archive_cleanup_state")
        db.execute("PRAGMA user_version = 6")


class FailingConnection(sqlite3.Connection):

    fail_cleanup_schema = False

    def execute(self, sql, parameters=()):

        result = super().execute(sql, parameters)

        if (
            self.fail_cleanup_schema
            and "CREATE TABLE archive_cleanup_state" in sql
        ):

            raise sqlite3.OperationalError(
                "Simulated cleanup migration failure"
            )

        return result


class ArchiveCleanupSchemaTests(unittest.TestCase):

    def setUp(self):

        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)

        self.path = Path(temporary.name) / "catalog.db"

        self.db = connect_catalog(self.path)
        self.addCleanup(self.db.close)

        initialize_catalog(self.db)

        for volume in ("incoming", "archive"):

            register_volume(
                self.db, volume, volume, f"{volume}-uuid"
            )

        self.first = self.create_archive(1)
        self.second = self.create_archive(2)

    def create_archive(self, number):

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
            destination_volume_id="archive",
            destination_filename=filename,
        )

        operation_id = record.plan.operation_id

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
                (operation_id, digest, number + 10),
            )

            location = self.db.execute(
                """
                INSERT INTO recording_locations (
                    recording_id, volume_id, relative_path,
                    device, inode, size_bytes, mtime_ns, ctime_ns
                )
                VALUES (?, 'archive', ?, 2, ?, 100, 2000, 3000)
                """,
                (
                    registration.recording_id,
                    filename,
                    number + 10,
                ),
            )

        return {
            "operation_id": operation_id,
            "publication_event_id": event.lastrowid,
            "location_id": location.lastrowid,
        }

    def insert_cleanup(self, record=None, **overrides):

        values = {
            **(self.first if record is None else record),
            "state": "AUTHORIZED",
            "final_ctime_ns": None,
            "completed_at": None,
        }

        values.update(overrides)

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
                VALUES (
                    :operation_id,
                    :publication_event_id,
                    :location_id,
                    :state,
                    :final_ctime_ns,
                    :completed_at
                )
                """,
                values,
            )

    def test_current_schema_version(self):

        self.assertEqual(CATALOG_SCHEMA_VERSION, 8)

        self.assertEqual(
            self.db.execute(
                "PRAGMA user_version"
            ).fetchone()[0],
            8,
        )

        self.assertEqual(
            schema_objects(self.db), SCHEMA_OBJECTS
        )

    def test_catalog_contains_eleven_tables(self):

        self.assertEqual(len(table_contents(self.db)), 11)

    def test_cleanup_state_initially_empty(self):

        self.assertEqual(
            table_contents(self.db)["archive_cleanup_state"],
            [],
        )

    def test_version_six_migration_preserves_rows(self):

        with self.db:

            self.db.execute(
                """
                INSERT INTO archive_discovery_state (
                    source_id, source_volume_id,
                    destination_volume_id, camera_id,
                    incoming_root, cursor_priority,
                    cursor_mtime_ns, cursor_filename
                )
                VALUES (?, 'incoming', 'archive', 'umbra',
                        '/incoming', 1, 1000, 'recording.mp4')
                """,
                (str(uuid4()),),
            )

        make_version_six(self.db)

        before = table_contents(self.db)

        self.assertEqual(
            schema_objects(self.db), SCHEMA_V6_OBJECTS
        )

        initialize_catalog(self.db)

        after = table_contents(self.db)

        self.assertEqual(
            after.pop("archive_cleanup_state"), []
        )

        self.assertEqual(after.pop("archive_cleanup_cursor"), [])

        self.assertEqual(before, after)

    def test_migration_persists_after_reopen(self):

        make_version_six(self.db)
        initialize_catalog(self.db)

        with closing(connect_catalog(self.path)) as db:

            initialize_catalog(db)

            self.assertEqual(
                schema_objects(db), SCHEMA_OBJECTS
            )

    def test_migration_failure_rolls_back(self):

        with closing(sqlite3.connect(
            ":memory:",
            factory=FailingConnection,
        )) as db:

            db.execute("PRAGMA foreign_keys = ON")

            initialize_catalog(db)
            make_version_six(db)

            before = table_contents(db)

            db.fail_cleanup_schema = True

            with self.assertRaises(sqlite3.OperationalError):

                initialize_catalog(db)

            self.assertEqual(
                schema_objects(db), SCHEMA_V6_OBJECTS
            )

            self.assertEqual(
                db.execute(
                    "PRAGMA user_version"
                ).fetchone()[0],
                6,
            )

            self.assertEqual(before, table_contents(db))
            self.assertFalse(db.in_transaction)

            db.fail_cleanup_schema = False

            initialize_catalog(db)

            self.assertEqual(
                schema_objects(db), SCHEMA_OBJECTS
            )

    def test_incomplete_legacy_schema_rejected(self):

        make_version_six(self.db)

        with self.db:

            self.db.execute(
                "DROP TABLE archive_discovery_state"
            )

        with self.assertRaises(ValueError):

            initialize_catalog(self.db)

    def test_missing_cleanup_table_rejected(self):

        with self.db:

            self.db.execute("DROP TABLE archive_cleanup_state")

        with self.assertRaises(ValueError):

            initialize_catalog(self.db)

    def test_wrong_cleanup_definition_rejected(self):

        with self.db:

            self.db.execute("DROP TABLE archive_cleanup_state")

            self.db.execute(
                """
                CREATE TABLE archive_cleanup_state (
                    invalid_column TEXT
                )
                """
            )

        with self.assertRaises(ValueError):

            initialize_catalog(self.db)

    def test_valid_authorization(self):

        self.insert_cleanup()

        row = self.db.execute(
            """
            SELECT state, final_ctime_ns, completed_at
            FROM archive_cleanup_state
            """
        ).fetchone()

        self.assertEqual(row, ("AUTHORIZED", None, None))

    def test_valid_completion(self):

        self.insert_cleanup(
            state="COMPLETE",
            final_ctime_ns=4000,
            completed_at="2026-12-30T12:00:00.000Z",
        )

        self.assertEqual(
            self.db.execute(
                "SELECT state FROM archive_cleanup_state"
            ).fetchone()[0],
            "COMPLETE",
        )

    def test_authorization_survives_reopen(self):

        self.insert_cleanup()

        before = table_contents(self.db)

        with closing(connect_catalog(self.path)) as db:

            initialize_catalog(db)

            self.assertEqual(table_contents(db), before)

    def test_duplicate_operation_rejected(self):

        self.insert_cleanup()

        with self.assertRaises(sqlite3.IntegrityError):

            self.insert_cleanup()

    def test_duplicate_location_rejected(self):

        self.insert_cleanup()

        with self.assertRaises(sqlite3.IntegrityError):

            self.insert_cleanup(
                self.second,
                location_id=self.first["location_id"],
            )

    def test_unknown_operation_rejected(self):

        with self.assertRaises(sqlite3.IntegrityError):

            self.insert_cleanup(
                operation_id=str(uuid4())
            )

    def test_unknown_event_rejected(self):

        with self.assertRaises(sqlite3.IntegrityError):

            self.insert_cleanup(
                publication_event_id=999
            )

    def test_cross_operation_event_rejected(self):

        with self.assertRaises(sqlite3.IntegrityError):

            self.insert_cleanup(
                publication_event_id=(
                    self.second["publication_event_id"]
                )
            )

    def test_unknown_location_rejected(self):

        with self.assertRaises(sqlite3.IntegrityError):

            self.insert_cleanup(location_id=999)

    def test_invalid_state_rejected(self):

        with self.assertRaises(sqlite3.IntegrityError):

            self.insert_cleanup(state="INVALID")

    def test_authorization_cannot_claim_completion(self):

        for fields in (
            {"final_ctime_ns": 4000},
            {"completed_at": "2026-12-30T12:00:00Z"},
        ):

            with self.assertRaises(sqlite3.IntegrityError):

                self.insert_cleanup(**fields)

    def test_completion_requires_complete_proof(self):

        for fields in (
            {},
            {"final_ctime_ns": 4000},
            {"completed_at": "2026-12-30T12:00:00Z"},
            {"final_ctime_ns": 4000, "completed_at": ""},
            {"final_ctime_ns": "invalid", "completed_at": "now"},
        ):

            with self.assertRaises(sqlite3.IntegrityError):

                self.insert_cleanup(
                    state="COMPLETE", **fields
                )

    def test_referenced_event_cannot_be_deleted(self):

        self.insert_cleanup()

        with self.assertRaises(sqlite3.IntegrityError):

            with self.db:

                self.db.execute(
                    "DELETE FROM archive_events WHERE event_id = ?",
                    (self.first["publication_event_id"],),
                )

    def test_referenced_location_cannot_be_deleted(self):

        self.insert_cleanup()

        with self.assertRaises(sqlite3.IntegrityError):

            with self.db:

                self.db.execute(
                    "DELETE FROM recording_locations WHERE location_id = ?",
                    (self.first["location_id"],),
                )

    def test_catalog_integrity(self):

        self.insert_cleanup()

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


    def make_version_seven(self):
        with self.db:
            self.db.execute("DROP TABLE archive_cleanup_cursor")
            self.db.execute("PRAGMA user_version = 7")

    def insert_cursor(self, volume="archive", event=None):

        if event is None:
            event = self.first["publication_event_id"]

        with self.db:
            self.db.execute(
                """
                INSERT INTO archive_cleanup_cursor (
                    destination_volume_id, last_event_id
                )
                VALUES (?, ?)
                """,
                (volume, event),
            )

    def test_cleanup_cursor_initially_empty(self):

        self.assertEqual(
            table_contents(self.db)["archive_cleanup_cursor"], []
        )

    def test_version_seven_migration_preserves_cleanup_state(self):

        self.insert_cleanup()

        self.insert_cleanup(
            self.second,
            state="COMPLETE",
            final_ctime_ns=4000,
            completed_at="2026-12-30T12:00:00Z",
        )

        self.make_version_seven()
        before = table_contents(self.db)

        initialize_catalog(self.db)

        after = table_contents(self.db)
        self.assertEqual(after.pop("archive_cleanup_cursor"), [])
        self.assertEqual(before, after)
        self.assertEqual(schema_objects(self.db), SCHEMA_OBJECTS)

    def test_version_seven_migration_failure_rolls_back(self):

        from unittest.mock import patch
        from wildlife_station.storage import catalog_store

        self.insert_cleanup()
        self.make_version_seven()
        before = table_contents(self.db)

        original = catalog_store._create_cleanup_cursor_schema

        def fail(connection):
            original(connection)
            raise sqlite3.OperationalError("Simulated migration failure")

        with patch.object(
            catalog_store, "_create_cleanup_cursor_schema",
            side_effect=fail,
        ):
            with self.assertRaises(sqlite3.OperationalError):
                initialize_catalog(self.db)

        self.assertEqual(
            self.db.execute("PRAGMA user_version").fetchone()[0], 7
        )
        self.assertEqual(table_contents(self.db), before)
        self.assertFalse(self.db.in_transaction)

        initialize_catalog(self.db)

    def test_incomplete_version_seven_rejected(self):

        self.make_version_seven()

        with self.db:
            self.db.execute("DROP TABLE archive_cleanup_state")

        with self.assertRaises(ValueError):
            initialize_catalog(self.db)


    def test_valid_cleanup_cursor(self):

        self.insert_cursor()

        row = self.db.execute(
            "SELECT destination_volume_id, last_event_id "
            "FROM archive_cleanup_cursor"
        ).fetchone()

        self.assertEqual(row, (
            "archive", self.first["publication_event_id"]
        ))

    def test_duplicate_cleanup_cursor_rejected(self):

        self.insert_cursor()

        with self.assertRaises(sqlite3.IntegrityError):
            self.insert_cursor()

    def test_unknown_cleanup_cursor_volume_rejected(self):

        with self.assertRaises(sqlite3.IntegrityError):
            self.insert_cursor(volume="missing-volume")

    def test_unknown_cleanup_cursor_event_rejected(self):

        with self.assertRaises(sqlite3.IntegrityError):
            self.insert_cursor(event=999999)

    def test_invalid_cleanup_cursor_event_rejected(self):

        for value in (0, -1, "invalid"):
            with self.assertRaises(sqlite3.IntegrityError):
                self.insert_cursor(event=value)

    def test_cleanup_cursor_survives_reopen(self):

        self.insert_cursor()
        before = table_contents(self.db)

        with closing(connect_catalog(self.path)) as db:
            initialize_catalog(db)
            self.assertEqual(table_contents(db), before)

    def test_missing_current_cursor_table_rejected(self):

        with self.db:
            self.db.execute("DROP TABLE archive_cleanup_cursor")

        with self.assertRaises(ValueError):
            initialize_catalog(self.db)

    def test_invalid_current_cursor_definition_rejected(self):

        with self.db:
            self.db.execute("DROP TABLE archive_cleanup_cursor")
            self.db.execute(
                "CREATE TABLE archive_cleanup_cursor (invalid TEXT)"
            )

        with self.assertRaises(ValueError):
            initialize_catalog(self.db)


if __name__ == "__main__":
    unittest.main()
