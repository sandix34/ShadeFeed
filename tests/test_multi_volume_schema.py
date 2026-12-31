"""Tests for schema version 4 and multi-volume recording locations."""

import sqlite3
import tempfile
import unittest

from contextlib import closing
from pathlib import Path

from wildlife_station.storage.catalog_store import (
    CATALOG_SCHEMA_VERSION,
    SCHEMA_V1_OBJECTS,
    SCHEMA_V2_OBJECTS,
    SCHEMA_V3_OBJECTS,
    SCHEMA_OBJECTS,
    connect_catalog,
    initialize_catalog,
)


OPERATION_ID = "11111111-1111-4111-8111-111111111111"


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

    tables = [
        row[0]
        for row in db.execute(
            """
            SELECT name
            FROM sqlite_schema
            WHERE type = 'table'
            AND name NOT GLOB 'sqlite_*'
            """
        )
    ]

    return {
        table: db.execute(
            f"SELECT * FROM {table}"
        ).fetchall()
        for table in tables
    }


def make_legacy_version(db, version):
    """Prepare an isolated catalog with a historical schema."""

    db.execute("DROP TABLE archive_cleanup_cursor")
    db.execute("DROP TABLE archive_cleanup_state")
    db.execute("DROP TABLE archive_discovery_state")
    db.execute("DROP TABLE archive_retry_state")
    db.execute("DROP INDEX idx_archive_event_identity")

    db.execute(
        "DROP INDEX idx_current_recording_volume"
    )

    db.execute("""
        CREATE UNIQUE INDEX idx_current_recording
        ON recording_locations (recording_id)
        WHERE ended_at IS NULL
    """)

    if version < 3:
        db.execute("DROP TABLE archive_events")
        db.execute("DROP TABLE archive_operations")

    if version < 2:
        db.execute("DROP TABLE recording_qualifications")

    db.execute(f"PRAGMA user_version = {version}")

    db.commit()


class FailingConnection(sqlite3.Connection):

    fail_migration = False

    def execute(self, sql, parameters=()):

        if (
            self.fail_migration
            and "CREATE UNIQUE INDEX "
            "idx_current_recording_volume" in sql
        ):
            raise sqlite3.OperationalError(
                "Simulated multi-volume migration failure"
            )

        return super().execute(sql, parameters)


class MultiVolumeSchemaTests(unittest.TestCase):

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
                ("archive", "Archive", "archive-uuid"),
                ("backup", "Backup", "backup-uuid"),
            ),
        )

        for number, digest in (
            (1, "a" * 64),
            (2, "b" * 64),
        ):

            self.db.execute(
                """
                INSERT INTO contents (
                    sha256, size_bytes
                )
                VALUES (?, 100)
                """,
                (digest,),
            )

            self.db.execute(
                """
                INSERT INTO recordings (
                    recording_id,
                    camera_id,
                    original_filename,
                    sha256
                )
                VALUES (?, 'umbra', ?, ?)
                """,
                (
                    f"recording-{number}",
                    f"video-{number}.mp4",
                    digest,
                ),
            )

            self.add_location(
                recording_id=f"recording-{number}",
                volume_id="incoming",
                path=f"video-{number}.mp4",
                inode=10 + number,
            )

        self.db.execute(
            """
            INSERT INTO recording_qualifications (
                location_id,
                source_id,
                source_qualification_id,
                source_path,
                transfer_evidence,
                received_bytes,
                start_event_id,
                outcome_event_id,
                action,
                qualification_status,
                storage_state,
                assessment_reason,
                qualification_version,
                source_created_at,
                result_json
            )
            VALUES (
                1, 'test-ingestion', 1,
                '/incoming/video-1.mp4',
                'SUCCESS', 100, 1, 2,
                'PROBE', 'METADATA_OK',
                'QUALIFIED', 'Test qualification',
                1, '2026-12-28T15:00:00Z', '{}'
            )
            """
        )

        self.db.execute(
            """
            INSERT INTO archive_operations (
                operation_id,
                source_location_id,
                destination_volume_id,
                destination_filename,
                expected_sha256,
                expected_size_bytes
            )
            VALUES (
                ?, 1, 'archive',
                'archived-video.mp4', ?, 100
            )
            """,
            (OPERATION_ID, "a" * 64),
        )

        self.db.execute(
            """
            INSERT INTO archive_events (
                operation_id, state, reason
            )
            VALUES (?, 'PLANNED', 'Test planned operation')
            """,
            (OPERATION_ID,),
        )

        self.db.execute(
            """
            INSERT INTO archive_events (
                operation_id, state, reason,
                verified_sha256, device, inode,
                size_bytes, mtime_ns, ctime_ns
            )
            VALUES (
                ?, 'STAGED', 'Test verified staging',
                ?, 2, 20, 100, 2000, 2000
            )
            """,
            (OPERATION_ID, "a" * 64),
        )

        self.db.execute(
            """
            INSERT INTO archive_events (
                operation_id, state, reason,
                verified_sha256, device, inode,
                size_bytes, mtime_ns, ctime_ns
            )
            VALUES (
                ?, 'PUBLISHED', 'Test verified publication',
                ?, 2, 20, 100, 2000, 3000
            )
            """,
            (OPERATION_ID, "a" * 64),
        )

        self.db.commit()

    def add_location(
        self,
        *,
        recording_id="recording-1",
        volume_id="archive",
        path="copy.mp4",
        inode=20,
    ):

        return self.db.execute(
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
            VALUES (?, ?, ?, 2, ?, 100, 2000, 2000)
            """,
            (
                recording_id,
                volume_id,
                path,
                inode,
            ),
        ).lastrowid

    def active_volumes(self):

        return {
            row[0]
            for row in self.db.execute(
                """
                SELECT volume_id
                FROM recording_locations
                WHERE recording_id = 'recording-1'
                AND ended_at IS NULL
                """
            )
        }

    def assert_current_version(self, db):

        self.assertEqual(
            db.execute(
                "PRAGMA user_version"
            ).fetchone()[0],
            CATALOG_SCHEMA_VERSION,
        )
        self.assertEqual(
            schema_objects(db),
            SCHEMA_OBJECTS,
        )

    def test_new_catalog_uses_current_version(self):

        self.assertEqual(CATALOG_SCHEMA_VERSION, 8)
        self.assert_current_version(self.db)

    def test_multi_volume_index_definition(self):

        columns = [
            row[2]
            for row in self.db.execute(
                "PRAGMA index_info(idx_current_recording_volume)"
            )
        ]

        self.assertEqual(
            columns,
            ["recording_id", "volume_id"],
        )

        indexes = {
            row[1]: row
            for row in self.db.execute(
                "PRAGMA index_list(recording_locations)"
            )
        }

        index = indexes["idx_current_recording_volume"]

        self.assertEqual(index[2], 1)
        self.assertEqual(index[4], 1)

    def test_recording_can_have_two_active_volumes(self):

        self.add_location()

        self.assertEqual(
            self.active_volumes(),
            {"incoming", "archive"},
        )

    def test_recording_can_have_three_active_volumes(self):

        self.add_location()
        self.add_location(
            volume_id="backup",
            inode=30,
        )

        self.assertEqual(
            self.active_volumes(),
            {"incoming", "archive", "backup"},
        )

    def test_duplicate_active_volume_rejected(self):

        self.add_location()

        with self.assertRaises(sqlite3.IntegrityError):

            self.add_location(
                path="another.mp4",
                inode=21,
            )

    def test_destination_path_remains_unique(self):

        self.add_location()

        with self.assertRaises(sqlite3.IntegrityError):

            self.add_location(
                recording_id="recording-2",
                inode=21,
            )

    def test_same_path_allowed_on_different_volumes(self):

        self.add_location(path="video-1.mp4")

        self.assertEqual(
            self.active_volumes(),
            {"incoming", "archive"},
        )

    def test_historical_location_is_preserved(self):

        location_id = self.add_location()

        self.db.execute(
            """
            UPDATE recording_locations
            SET ended_at = '2026-12-28T18:00:00Z'
            WHERE location_id = ?
            """,
            (location_id,),
        )

        new_location_id = self.add_location(
            path="new-copy.mp4",
            inode=21,
        )

        self.assertNotEqual(
            location_id, new_location_id
        )

        count = self.db.execute(
            """
            SELECT COUNT(*)
            FROM recording_locations
            WHERE recording_id = 'recording-1'
            AND volume_id = 'archive'
            """
        ).fetchone()[0]

        self.assertEqual(count, 2)

    def test_legacy_schema_rejects_multiple_volumes(self):

        make_legacy_version(self.db, 3)

        with self.assertRaises(sqlite3.IntegrityError):
            self.add_location()

    def test_version_three_migration_preserves_all_tables(self):

        make_legacy_version(self.db, 3)

        before = table_contents(self.db)

        initialize_catalog(self.db)

        self.assert_current_version(self.db)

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

        self.assertEqual(
            self.db.execute(
                "PRAGMA foreign_key_check"
            ).fetchall(),
            [],
        )

    def test_migrated_catalog_allows_additional_volume(self):

        make_legacy_version(self.db, 3)
        initialize_catalog(self.db)

        self.add_location()

        self.assertEqual(
            self.active_volumes(),
            {"incoming", "archive"},
        )

    def test_migration_persists_after_reopening(self):

        with tempfile.TemporaryDirectory() as directory:

            path = Path(directory) / "catalog.db"

            with closing(connect_catalog(path)) as db:

                self.db.backup(db)
                make_legacy_version(db, 3)
                initialize_catalog(db)

            with closing(connect_catalog(path)) as db:

                initialize_catalog(db)

                self.assert_current_version(db)

                self.assertEqual(
                    db.execute(
                        "PRAGMA integrity_check"
                    ).fetchone()[0],
                    "ok",
                )

                self.assertEqual(
                    db.execute(
                        "SELECT COUNT(*) FROM archive_events"
                    ).fetchone()[0],
                    3,
                )

    def test_missing_legacy_index_rejected(self):

        make_legacy_version(self.db, 3)

        self.db.execute(
            "DROP INDEX idx_current_recording"
        )
        self.db.commit()

        with self.assertRaises(ValueError):
            initialize_catalog(self.db)

    def test_wrong_legacy_index_columns_rejected(self):

        make_legacy_version(self.db, 3)

        self.db.execute(
            "DROP INDEX idx_current_recording"
        )

        self.db.execute("""
            CREATE UNIQUE INDEX idx_current_recording
            ON recording_locations (recording_id, volume_id)
            WHERE ended_at IS NULL
        """)

        self.db.commit()

        with self.assertRaises(ValueError):
            initialize_catalog(self.db)

    def test_nonunique_legacy_index_rejected(self):

        make_legacy_version(self.db, 3)

        self.db.execute(
            "DROP INDEX idx_current_recording"
        )

        self.db.execute("""
            CREATE INDEX idx_current_recording
            ON recording_locations (recording_id)
            WHERE ended_at IS NULL
        """)

        self.db.commit()

        with self.assertRaises(ValueError):
            initialize_catalog(self.db)

    def test_wrong_legacy_index_predicate_rejected(self):

        make_legacy_version(self.db, 3)

        self.db.execute(
            "DROP INDEX idx_current_recording"
        )

        self.db.execute("""
            CREATE UNIQUE INDEX idx_current_recording
            ON recording_locations (recording_id)
            WHERE ended_at IS NOT NULL
        """)

        self.db.commit()

        with self.assertRaises(ValueError):
            initialize_catalog(self.db)

    def test_invalid_current_index_rejected(self):

        definitions = (
            """
            CREATE INDEX idx_current_recording_volume
            ON recording_locations (recording_id, volume_id)
            WHERE ended_at IS NULL
            """,
            """
            CREATE UNIQUE INDEX idx_current_recording_volume
            ON recording_locations (recording_id)
            WHERE ended_at IS NULL
            """,
            """
            CREATE UNIQUE INDEX idx_current_recording_volume
            ON recording_locations (recording_id, volume_id)
            WHERE ended_at IS NOT NULL
            """,
        )

        for definition in definitions:

            with self.subTest(definition=definition):

                with closing(
                    connect_catalog(":memory:")
                ) as db:

                    self.db.backup(db)

                    db.execute(
                        "DROP INDEX idx_current_recording_volume"
                    )

                    db.execute(definition)
                    db.commit()

                    with self.assertRaises(ValueError):
                        initialize_catalog(db)

    def test_migration_failure_restores_legacy_schema(self):

        legacy_objects = {
            1: SCHEMA_V1_OBJECTS,
            2: SCHEMA_V2_OBJECTS,
            3: SCHEMA_V3_OBJECTS,
        }

        for version in (1, 2, 3):

            with self.subTest(version=version):

                with closing(sqlite3.connect(
                    ":memory:",
                    factory=FailingConnection,
                )) as db:

                    db.execute("PRAGMA foreign_keys = ON")

                    self.db.backup(db)

                    make_legacy_version(db, version)

                    before = table_contents(db)

                    db.fail_migration = True

                    with self.assertRaises(
                        sqlite3.OperationalError
                    ):
                        initialize_catalog(db)

                    self.assertFalse(db.in_transaction)

                    self.assertEqual(
                        db.execute(
                            "PRAGMA user_version"
                        ).fetchone()[0],
                        version,
                    )

                    self.assertEqual(
                        schema_objects(db),
                        legacy_objects[version],
                    )

                    self.assertEqual(
                        table_contents(db),
                        before,
                    )

                    db.fail_migration = False

                    initialize_catalog(db)

                    self.assert_current_version(db)

    def test_direct_migration_from_all_legacy_versions(self):

        for version in (1, 2, 3):

            with self.subTest(version=version):

                with closing(
                    connect_catalog(":memory:")
                ) as db:

                    self.db.backup(db)
                    make_legacy_version(db, version)

                    before = table_contents(db)

                    initialize_catalog(db)

                    self.assert_current_version(db)

                    after = table_contents(db)

                    for table, rows in before.items():

                        self.assertEqual(
                            after[table],
                            rows,
                        )

    def test_repeated_initialization_preserves_multiple_locations(self):

        self.add_location()

        self.add_location(
            volume_id="backup",
            inode=30,
        )

        self.db.commit()

        before = table_contents(self.db)

        initialize_catalog(self.db)
        initialize_catalog(self.db)

        self.assertEqual(
            before,
            table_contents(self.db),
        )

        self.assertEqual(
            self.db.execute(
                "PRAGMA foreign_key_check"
            ).fetchall(),
            [],
        )


if __name__ == "__main__":
    unittest.main()