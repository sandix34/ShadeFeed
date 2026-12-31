"""Tests for persistent archive discovery schema and migration."""

import sqlite3
import tempfile
import unittest

from contextlib import closing
from pathlib import Path
from uuid import uuid4

from wildlife_station.storage.catalog_store import (
    CATALOG_SCHEMA_VERSION,
    SCHEMA_V5_OBJECTS,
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

from wildlife_station.ingestion.file_snapshot import (
    FileSnapshot,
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
        name: db.execute(
            f"SELECT * FROM {name}"
        ).fetchall()

        for (name,) in db.execute(
            """
            SELECT name
            FROM sqlite_schema
            WHERE type = 'table'
            AND name NOT GLOB 'sqlite_*'
            """
        ).fetchall()
    }


def make_version_five(db):

    with db:

        db.execute("DROP TABLE archive_cleanup_cursor")
        db.execute(
            "DROP TABLE archive_cleanup_state"
        )

        db.execute(
            "DROP TABLE archive_discovery_state"
        )

        db.execute("PRAGMA user_version = 5")


class FailingConnection(sqlite3.Connection):

    fail_discovery_schema = False

    def execute(self, sql, parameters=()):

        result = super().execute(sql, parameters)

        if (
            self.fail_discovery_schema
            and "CREATE TABLE archive_discovery_state" in sql
        ):
            raise sqlite3.OperationalError(
                "Simulated discovery migration failure"
            )

        return result


class ArchiveDiscoverySchemaTests(unittest.TestCase):

    def setUp(self):

        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)

        self.path = Path(temporary.name) / "catalog.db"

        self.db = connect_catalog(self.path)
        self.addCleanup(self.db.close)

        initialize_catalog(self.db)

        self.source_id = str(uuid4())

        for volume in (
            "incoming",
            "archive",
            "secondary",
        ):

            register_volume(
                self.db,
                volume,
                volume,
                f"{volume}-uuid",
            )

    def insert_cursor(self, **overrides):

        values = {
            "source_id": self.source_id,
            "source_volume_id": "incoming",
            "destination_volume_id": "archive",
            "camera_id": "umbra",
            "incoming_root": "/srv/shadefeed/umbra/incoming",
            "cursor_priority": 1,
            "cursor_mtime_ns": 1000,
            "cursor_filename": "recording.mp4",
        }

        values.update(overrides)

        with self.db:

            self.db.execute(
                """
                INSERT INTO archive_discovery_state (
                    source_id,
                    source_volume_id,
                    destination_volume_id,
                    camera_id,
                    incoming_root,
                    cursor_priority,
                    cursor_mtime_ns,
                    cursor_filename
                )
                VALUES (
                    :source_id,
                    :source_volume_id,
                    :destination_volume_id,
                    :camera_id,
                    :incoming_root,
                    :cursor_priority,
                    :cursor_mtime_ns,
                    :cursor_filename
                )
                """,
                values,
            )

    def seed_archive(self):

        registration = register_recording(
            self.db,
            volume_id="incoming",
            camera_id="umbra",
            relative_path="recording.mp4",
            identity=ContentIdentity(
                sha256="a" * 64,
                snapshot=FileSnapshot(
                    1, 10, 100, 1000, 1000
                ),
            ),
        )

        record = plan_archive(
            self.db,
            operation_id=str(uuid4()),
            recording_id=registration.recording_id,
            destination_volume_id="archive",
            destination_filename="recording.mp4",
        )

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
                VALUES (?, ?, 'DEFERRED', 1, 1, 1000, 1030)
                """,
                (
                    record.plan.operation_id,
                    record.event.event_id,
                ),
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
            schema_objects(self.db),
            SCHEMA_OBJECTS,
        )

    def test_discovery_state_initially_empty(self):

        self.assertEqual(
            table_contents(self.db)[
                "archive_discovery_state"
            ],
            [],
        )

    def test_version_five_migration_preserves_rows(self):

        self.seed_archive()
        make_version_five(self.db)

        before = table_contents(self.db)

        self.assertEqual(
            schema_objects(self.db),
            SCHEMA_V5_OBJECTS,
        )

        initialize_catalog(self.db)

        after = table_contents(self.db)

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

    def test_migration_persists_after_reopen(self):

        make_version_five(self.db)
        initialize_catalog(self.db)

        with closing(connect_catalog(self.path)) as db:

            initialize_catalog(db)

            self.assertEqual(
                schema_objects(db),
                SCHEMA_OBJECTS,
            )

    def test_migration_failure_rolls_back(self):

        with closing(sqlite3.connect(
            ":memory:",
            factory=FailingConnection,
        )) as db:

            db.execute("PRAGMA foreign_keys = ON")

            initialize_catalog(db)
            make_version_five(db)

            before = table_contents(db)

            db.fail_discovery_schema = True

            with self.assertRaises(
                sqlite3.OperationalError
            ):
                initialize_catalog(db)

            self.assertEqual(
                schema_objects(db),
                SCHEMA_V5_OBJECTS,
            )

            self.assertEqual(
                db.execute(
                    "PRAGMA user_version"
                ).fetchone()[0],
                5,
            )

            self.assertEqual(
                table_contents(db),
                before,
            )

            self.assertFalse(db.in_transaction)

            db.fail_discovery_schema = False

            initialize_catalog(db)

            self.assertEqual(
                schema_objects(db),
                SCHEMA_OBJECTS,
            )

    def test_incomplete_legacy_schema_rejected(self):

        make_version_five(self.db)

        with self.db:

            self.db.execute(
                "DROP TABLE archive_retry_state"
            )

        with self.assertRaises(ValueError):

            initialize_catalog(self.db)

    def test_missing_discovery_table_rejected(self):

        with self.db:

            self.db.execute(
                "DROP TABLE archive_discovery_state"
            )

        with self.assertRaises(ValueError):

            initialize_catalog(self.db)

    def test_wrong_discovery_definition_rejected(self):

        with self.db:

            self.db.execute(
                "DROP TABLE archive_discovery_state"
            )

            self.db.execute(
                """
                CREATE TABLE archive_discovery_state (
                    invalid_column TEXT
                )
                """
            )

        with self.assertRaises(ValueError):

            initialize_catalog(self.db)

    def test_valid_cursor_persists_after_reopen(self):

        self.insert_cursor()

        before = table_contents(self.db)

        with closing(connect_catalog(self.path)) as db:

            initialize_catalog(db)

            self.assertEqual(
                table_contents(db),
                before,
            )

    def test_duplicate_scope_rejected(self):

        self.insert_cursor()

        with self.assertRaises(sqlite3.IntegrityError):

            self.insert_cursor(
                cursor_filename="another.mp4"
            )

    def test_distinct_scopes_are_independent(self):

        self.insert_cursor()

        for values in (
            {"source_id": str(uuid4())},
            {"camera_id": "other-camera"},
            {"source_volume_id": "secondary"},
            {"destination_volume_id": "secondary"},
            {"incoming_root": "/different/incoming"},
        ):

            self.insert_cursor(**values)

        self.assertEqual(
            len(
                table_contents(self.db)[
                    "archive_discovery_state"
                ]
            ),
            6,
        )

    def test_unknown_volume_rejected(self):

        for values in (
            {"source_volume_id": "unknown"},
            {"destination_volume_id": "unknown"},
        ):

            with self.subTest(values=values):

                with self.assertRaises(
                    sqlite3.IntegrityError
                ):
                    self.insert_cursor(**values)

    def test_identical_source_destination_rejected(self):

        with self.assertRaises(sqlite3.IntegrityError):

            self.insert_cursor(
                destination_volume_id="incoming"
            )

    def test_invalid_priorities_rejected(self):

        for value in (-1, 2, 1.5, None):

            with self.subTest(value=value):

                with self.assertRaises(
                    sqlite3.IntegrityError
                ):
                    self.insert_cursor(
                        cursor_priority=value
                    )

    def test_negative_timestamp_allowed(self):

        self.insert_cursor(cursor_mtime_ns=-1000)

        self.assertEqual(
            self.db.execute(
                """
                SELECT cursor_mtime_ns
                FROM archive_discovery_state
                """
            ).fetchone()[0],
            -1000,
        )

    def test_invalid_timestamp_rejected(self):

        for value in (1.5, "invalid", None):

            with self.subTest(value=value):

                with self.assertRaises(
                    sqlite3.IntegrityError
                ):
                    self.insert_cursor(
                        cursor_mtime_ns=value
                    )

    def test_invalid_filenames_rejected(self):

        for value in (
            "",
            ".hidden.mp4",
            "recording.txt",
            "/recording.mp4",
            "folder/recording.mp4",
            "bad\x00name.mp4",
        ):

            with self.subTest(value=value):

                with self.assertRaises(
                    sqlite3.IntegrityError
                ):
                    self.insert_cursor(
                        cursor_filename=value
                    )

    def test_invalid_roots_rejected(self):

        for value in (
            "",
            "relative/path",
            "/archive/",
            "/archive//incoming",
            "/archive/../incoming",
            "/archive/./incoming",
            "/bad\x00root",
        ):

            with self.subTest(value=value):

                with self.assertRaises(
                    sqlite3.IntegrityError
                ):
                    self.insert_cursor(
                        incoming_root=value
                    )

    def test_invalid_identifiers_rejected(self):

        for field in ("source_id", "camera_id"):

            for value in ("", " ", "bad\x00value"):

                with self.subTest(
                    field=field,
                    value=value,
                ):

                    with self.assertRaises(
                        sqlite3.IntegrityError
                    ):
                        self.insert_cursor(
                            **{field: value}
                        )

    def test_referenced_volume_cannot_be_deleted(self):

        self.insert_cursor(
            destination_volume_id="secondary"
        )

        with self.assertRaises(sqlite3.IntegrityError):

            with self.db:

                self.db.execute(
                    """
                    DELETE FROM storage_volumes
                    WHERE volume_id = 'secondary'
                    """
                )

    def test_catalog_integrity(self):

        self.seed_archive()
        self.insert_cursor()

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
