"""Tests for archival journal schema and catalog version 3 migration."""

import sqlite3
import tempfile
import unittest

from contextlib import closing
from pathlib import Path

from wildlife_station.storage.catalog_store import (
    CATALOG_SCHEMA_VERSION,
    SCHEMA_V1_OBJECTS,
    SCHEMA_V2_OBJECTS,
    SCHEMA_OBJECTS,
    connect_catalog,
    initialize_catalog,
)


OPERATION_ID = "11111111-1111-4111-8111-111111111111"
SECOND_ID = "22222222-2222-4222-8222-222222222222"


def schema_objects(db):
    return {
        row[0] for row in db.execute(
            "SELECT name FROM sqlite_schema "
            "WHERE name NOT GLOB 'sqlite_*'"
        )
    }


def make_version_two(db):
    initialize_catalog(db)

    db.execute("DROP TABLE archive_cleanup_cursor")
    db.execute("DROP TABLE archive_cleanup_state")
    db.execute("DROP TABLE archive_discovery_state")
    db.execute("DROP TABLE archive_retry_state")
    db.execute("DROP INDEX idx_archive_event_identity")

    db.execute("DROP INDEX idx_current_recording_volume")

    db.execute("""
        CREATE UNIQUE INDEX idx_current_recording
        ON recording_locations (recording_id)
        WHERE ended_at IS NULL
    """)
    db.execute("DROP TABLE archive_events")
    db.execute("DROP TABLE archive_operations")
    db.execute("PRAGMA user_version = 2")
    db.commit()


class FailingConnection(sqlite3.Connection):

    fail_migration = False

    def execute(self, sql, parameters=()):

        if (
            self.fail_migration
            and "CREATE INDEX idx_archive_events_operation" in sql
        ):
            raise sqlite3.OperationalError(
                "Simulated archive schema failure"
            )

        return super().execute(sql, parameters)


class ArchiveSchemaTests(unittest.TestCase):

    def setUp(self):
        self.db = connect_catalog(":memory:")
        self.addCleanup(self.db.close)

        initialize_catalog(self.db)

        self.db.executemany(
            """
            INSERT INTO storage_volumes (volume_id, label)
            VALUES (?, ?)
            """,
            (
                ("incoming", "Incoming"),
                ("archive", "Archive"),
                ("archive-2", "Second archive"),
            ),
        )

        for index, digest in (
            (1, "a" * 64),
            (2, "b" * 64),
        ):

            self.db.execute(
                "INSERT INTO contents "
                "(sha256, size_bytes) VALUES (?, 100)",
                (digest,),
            )

            self.db.execute(
                """
                INSERT INTO recordings (
                    recording_id, camera_id,
                    original_filename, sha256
                )
                VALUES (?, 'umbra', ?, ?)
                """,
                (
                    f"recording-{index}",
                    f"video-{index}.mp4",
                    digest,
                ),
            )

            self.db.execute(
                """
                INSERT INTO recording_locations (
                    recording_id, volume_id, relative_path,
                    device, inode, size_bytes, mtime_ns, ctime_ns
                )
                VALUES (?, 'incoming', ?, 1, ?, 100, 1000, 1000)
                """,
                (
                    f"recording-{index}",
                    f"video-{index}.mp4",
                    index,
                ),
            )

        self.db.commit()

    def insert_operation(self, **overrides):
        values = {
            "operation_id": OPERATION_ID,
            "source_location_id": 1,
            "destination_volume_id": "archive",
            "destination_filename": "video.mp4",
            "expected_sha256": "a" * 64,
            "expected_size_bytes": 100,
        }

        values.update(overrides)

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
                :operation_id,
                :source_location_id,
                :destination_volume_id,
                :destination_filename,
                :expected_sha256,
                :expected_size_bytes
            )
            """,
            values,
        )

    def insert_event(self, **overrides):
        values = {
            "operation_id": OPERATION_ID,
            "state": "PLANNED",
            "reason": "Test archive event",
            "verified_sha256": None,
            "device": None,
            "inode": None,
            "size_bytes": None,
            "mtime_ns": None,
            "ctime_ns": None,
        }

        values.update(overrides)

        self.db.execute(
            """
            INSERT INTO archive_events (
                operation_id, state, reason,
                verified_sha256, device, inode,
                size_bytes, mtime_ns, ctime_ns
            )
            VALUES (
                :operation_id, :state, :reason,
                :verified_sha256, :device, :inode,
                :size_bytes, :mtime_ns, :ctime_ns
            )
            """,
            values,
        )

    def proof(self):
        return {
            "verified_sha256": "a" * 64,
            "device": 2,
            "inode": 20,
            "size_bytes": 100,
            "mtime_ns": 2000,
            "ctime_ns": 2000,
        }

    def test_new_catalog_uses_current_version(self):
        self.assertEqual(CATALOG_SCHEMA_VERSION, 8)

        self.assertEqual(
            self.db.execute("PRAGMA user_version").fetchone()[0],
            CATALOG_SCHEMA_VERSION,
        )

        self.assertEqual(
            schema_objects(self.db), SCHEMA_OBJECTS
        )

    def test_version_two_migration_preserves_data(self):

        tables = (
            "storage_volumes",
            "contents",
            "recordings",
            "recording_locations",
            "recording_qualifications",
        )

        before = {
            table: self.db.execute(
                f"SELECT * FROM {table}"
            ).fetchall()
            for table in tables
        }

        make_version_two(self.db)

        self.assertEqual(
            schema_objects(self.db), SCHEMA_V2_OBJECTS
        )

        initialize_catalog(self.db)

        after = {
            table: self.db.execute(
                f"SELECT * FROM {table}"
            ).fetchall()
            for table in tables
        }

        self.assertEqual(before, after)
        self.assertEqual(
            schema_objects(self.db), SCHEMA_OBJECTS
        )

    def test_migrated_catalog_reopens(self):

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "catalog.db"

            with closing(connect_catalog(path)) as db:
                self.db.backup(db)
                make_version_two(db)

            with closing(connect_catalog(path)) as db:
                initialize_catalog(db)

                self.assertEqual(
                    db.execute("PRAGMA user_version").fetchone()[0],
                    CATALOG_SCHEMA_VERSION,
                )

                self.assertEqual(
                    db.execute("PRAGMA integrity_check").fetchone()[0],
                    "ok",
                )

                self.assertEqual(
                    db.execute(
                        "SELECT COUNT(*) FROM recordings"
                    ).fetchone()[0],
                    2,
                )

    def test_incomplete_version_two_rejected(self):
        make_version_two(self.db)

        self.db.execute(
            "DROP INDEX idx_recording_qualifications_location"
        )
        self.db.commit()

        with self.assertRaises(ValueError):
            initialize_catalog(self.db)

    def test_version_two_migration_rollback(self):

        with closing(sqlite3.connect(
            ":memory:",
            factory=FailingConnection,
        )) as db:

            db.execute("PRAGMA foreign_keys = ON")
            make_version_two(db)

            db.fail_migration = True

            with self.assertRaises(sqlite3.OperationalError):
                initialize_catalog(db)

            self.assertEqual(
                schema_objects(db), SCHEMA_V2_OBJECTS
            )

            self.assertEqual(
                db.execute("PRAGMA user_version").fetchone()[0],
                2,
            )

            db.fail_migration = False
            initialize_catalog(db)

            self.assertEqual(
                schema_objects(db), SCHEMA_OBJECTS
            )

    def test_version_one_to_three_rollback(self):

        with closing(sqlite3.connect(
            ":memory:",
            factory=FailingConnection,
        )) as db:

            db.execute("PRAGMA foreign_keys = ON")
            make_version_two(db)

            db.execute("DROP TABLE recording_qualifications")
            db.execute("PRAGMA user_version = 1")
            db.commit()

            db.fail_migration = True

            with self.assertRaises(sqlite3.OperationalError):
                initialize_catalog(db)

            self.assertEqual(
                schema_objects(db), SCHEMA_V1_OBJECTS
            )

            self.assertEqual(
                db.execute("PRAGMA user_version").fetchone()[0],
                1,
            )

    def test_planned_operation_and_event(self):
        self.insert_operation()
        self.insert_event()

        self.assertEqual(
            self.db.execute(
                "SELECT state FROM archive_events"
            ).fetchone()[0],
            "PLANNED",
        )

    def test_invalid_operation_references(self):
        for changes in (
            {"source_location_id": 999},
            {"destination_volume_id": "unknown"},
            {"expected_sha256": "c" * 64},
        ):
            with self.subTest(changes=changes):
                with self.assertRaises(sqlite3.IntegrityError):
                    self.insert_operation(**changes)

    def test_duplicate_destination_rejected(self):
        self.insert_operation()

        with self.assertRaises(sqlite3.IntegrityError):
            self.insert_operation(
                operation_id=SECOND_ID,
                source_location_id=2,
                expected_sha256="b" * 64,
            )

    def test_duplicate_source_destination_pair_rejected(self):
        self.insert_operation()

        with self.assertRaises(sqlite3.IntegrityError):
            self.insert_operation(
                operation_id=SECOND_ID,
                destination_filename="another.mp4",
            )

    def test_duplicate_operation_id_rejected(self):
        self.insert_operation()

        with self.assertRaises(sqlite3.IntegrityError):
            self.insert_operation(
                destination_volume_id="archive-2",
            )

    def test_same_filename_on_different_volumes(self):
        self.insert_operation()

        self.insert_operation(
            operation_id=SECOND_ID,
            destination_volume_id="archive-2",
        )

        self.assertEqual(
            self.db.execute(
                "SELECT COUNT(*) FROM archive_operations"
            ).fetchone()[0],
            2,
        )

    def test_invalid_destination_filenames(self):
        for name in (
            "",
            ".hidden.mp4",
            "../video.mp4",
            "/video.mp4",
            "folder\\\\video.mp4",
            "video\\x00.mp4",
            "video.txt",
        ):
            with self.subTest(name=name):
                with self.assertRaises(sqlite3.IntegrityError):
                    self.insert_operation(
                        destination_filename=name
                    )

    def test_invalid_operation_identifiers(self):
        for identifier in (
            "",
            "invalid",
            "-" * 36,
            "A" * 36,
        ):
            with self.subTest(identifier=identifier):
                with self.assertRaises(sqlite3.IntegrityError):
                    self.insert_operation(
                        operation_id=identifier
                    )

    def test_invalid_expected_size(self):
        for size in (0, -1, 1.5):
            with self.subTest(size=size):
                with self.assertRaises(sqlite3.IntegrityError):
                    self.insert_operation(
                        expected_size_bytes=size
                    )

    def test_unknown_operation_event_rejected(self):
        with self.assertRaises(sqlite3.IntegrityError):
            self.insert_event()

    def test_invalid_event_state_rejected(self):
        self.insert_operation()

        with self.assertRaises(sqlite3.IntegrityError):
            self.insert_event(state="INVALID")

    def test_planned_event_cannot_claim_verification(self):
        self.insert_operation()

        with self.assertRaises(sqlite3.IntegrityError):
            self.insert_event(**self.proof())

    def test_verified_states_require_evidence(self):
        self.insert_operation()

        for state in ("STAGED", "PUBLISHED"):
            with self.subTest(state=state):
                with self.assertRaises(sqlite3.IntegrityError):
                    self.insert_event(state=state)

    def test_partial_evidence_rejected(self):
        self.insert_operation()

        proof = self.proof()
        proof["inode"] = None

        with self.assertRaises(sqlite3.IntegrityError):
            self.insert_event(state="STAGED", **proof)

    def test_archive_event_history_preserved(self):
        self.insert_operation()
        self.insert_event()

        self.insert_event(
            state="STAGED",
            **self.proof(),
        )

        proof = self.proof()
        proof["ctime_ns"] = 3000

        self.insert_event(
            state="PUBLISHED",
            **proof,
        )

        rows = self.db.execute(
            "SELECT state FROM archive_events "
            "ORDER BY event_id"
        ).fetchall()

        self.assertEqual(
            rows,
            [
                ("PLANNED",),
                ("STAGED",),
                ("PUBLISHED",),
            ],
        )

    def test_review_event_without_verified_evidence(self):
        self.insert_operation()
        self.insert_event(state="REVIEW")

        self.assertEqual(
            self.db.execute(
                "SELECT state FROM archive_events"
            ).fetchone()[0],
            "REVIEW",
        )

    def test_referenced_records_cannot_be_deleted(self):
        self.insert_operation()
        self.insert_event()

        for table in (
            "archive_operations",
            "recording_locations",
        ):
            with self.subTest(table=table):
                with self.assertRaises(sqlite3.IntegrityError):
                    self.db.execute(f"DELETE FROM {table}")

    def test_invalid_physical_snapshot_rejected(self):
        self.insert_operation()

        for changes in (
            {"inode": 0},
            {"device": -1},
            {"size_bytes": 0},
            {"size_bytes": 1.5},
        ):
            proof = self.proof()
            proof.update(changes)

            with self.subTest(changes=changes):
                with self.assertRaises(sqlite3.IntegrityError):
                    self.insert_event(
                        state="STAGED", **proof
                    )

    def test_unknown_verified_content_rejected(self):
        self.insert_operation()

        proof = self.proof()
        proof["verified_sha256"] = "c" * 64

        with self.assertRaises(sqlite3.IntegrityError):
            self.insert_event(state="STAGED", **proof)


if __name__ == "__main__":
    unittest.main()
