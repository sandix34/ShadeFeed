"""Tests for catalog migration and qualification linkage."""

import sqlite3
import tempfile
import unittest

from contextlib import closing
from pathlib import Path

from wildlife_station.storage.catalog_store import (
    CATALOG_APPLICATION_ID,
    CATALOG_SCHEMA_VERSION,
    SCHEMA_V1_OBJECTS,
    SCHEMA_OBJECTS,
    connect_catalog,
    initialize_catalog,
)


def make_version_one(db):
    """Prepare a synthetic version 1 schema for migration tests."""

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
    db.execute("DROP TABLE recording_qualifications")
    db.execute("PRAGMA user_version = 1")
    db.commit()


def schema_objects(db):
    return {
        row[0] for row in db.execute(
            "SELECT name FROM sqlite_schema "
            "WHERE name NOT GLOB 'sqlite_*'"
        )
    }


class FailingConnection(sqlite3.Connection):

    fail_migration = False

    def execute(self, sql, parameters=()):

        if (
            self.fail_migration
            and "CREATE INDEX "
            "idx_recording_qualifications_location" in sql
        ):
            raise sqlite3.OperationalError(
                "Simulated migration failure"
            )

        return super().execute(sql, parameters)


class CatalogMigrationTests(unittest.TestCase):

    def setUp(self):
        self.db = connect_catalog(":memory:")
        self.addCleanup(self.db.close)
        initialize_catalog(self.db)

        self.db.execute(
            "INSERT INTO storage_volumes "
            "(volume_id, label) VALUES ('volume-1', 'Test volume')"
        )

        self.db.execute(
            "INSERT INTO contents (sha256, size_bytes) "
            "VALUES (?, 100)",
            ("a" * 64,),
        )

        self.db.execute(
            """
            INSERT INTO recordings (
                recording_id, camera_id,
                original_filename, sha256
            )
            VALUES ('recording-1', 'umbra', 'video.mp4', ?)
            """,
            ("a" * 64,),
        )

        self.db.execute(
            """
            INSERT INTO recording_locations (
                recording_id, volume_id, relative_path,
                device, inode, size_bytes, mtime_ns, ctime_ns
            )
            VALUES (
                'recording-1', 'volume-1', 'video.mp4',
                1, 10, 100, 1000, 1000
            )
            """
        )

        self.db.commit()

    def insert_link(self, **overrides):
        values = {
            "location_id": 1,
            "source_id": "test-ingestion",
            "source_qualification_id": 1,
            "source_path": "/incoming/video.mp4",
            "transfer_evidence": "SUCCESS",
            "received_bytes": 100,
            "start_event_id": 1,
            "outcome_event_id": 2,
            "action": "PROBE",
            "qualification_status": "METADATA_OK",
            "storage_state": "QUALIFIED",
            "assessment_reason": "Test assessment",
            "qualification_version": 1,
            "source_created_at": "2026-12-28T15:00:00Z",
            "result_json": "{}",
        }

        values.update(overrides)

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
                :location_id,
                :source_id,
                :source_qualification_id,
                :source_path,
                :transfer_evidence,
                :received_bytes,
                :start_event_id,
                :outcome_event_id,
                :action,
                :qualification_status,
                :storage_state,
                :assessment_reason,
                :qualification_version,
                :source_created_at,
                :result_json
            )
            """,
            values,
        )

    def test_new_catalog_uses_current_version(self):
        self.assertEqual(CATALOG_SCHEMA_VERSION, 8)
        self.assertEqual(schema_objects(self.db), SCHEMA_OBJECTS)
        self.assertEqual(
            self.db.execute("PRAGMA user_version").fetchone()[0],
            CATALOG_SCHEMA_VERSION,
        )

    def test_migration_preserves_existing_records(self):

        tables = (
            "storage_volumes",
            "contents",
            "recordings",
            "recording_locations",
        )

        before = {
            table: self.db.execute(
                f"SELECT * FROM {table}"
            ).fetchall()
            for table in tables
        }

        make_version_one(self.db)

        self.assertEqual(
            schema_objects(self.db), SCHEMA_V1_OBJECTS
        )

        initialize_catalog(self.db)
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
        self.assertEqual(
            self.db.execute("PRAGMA application_id").fetchone()[0],
            CATALOG_APPLICATION_ID,
        )

    def test_migrated_catalog_can_be_reopened(self):

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "catalog.db"

            with closing(connect_catalog(path)) as db:
                make_version_one(db)

            with closing(connect_catalog(path)) as db:
                initialize_catalog(db)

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

    def test_incomplete_version_one_rejected(self):
        make_version_one(self.db)

        self.db.execute("DROP INDEX idx_current_recording")
        self.db.commit()

        with self.assertRaises(ValueError):
            initialize_catalog(self.db)

        self.assertEqual(
            self.db.execute("PRAGMA user_version").fetchone()[0],
            1,
        )

    def test_failed_migration_rolls_back(self):

        with closing(sqlite3.connect(
            ":memory:",
            factory=FailingConnection,
        )) as db:

            db.execute("PRAGMA foreign_keys = ON")
            make_version_one(db)

            db.execute(
                "INSERT INTO storage_volumes "
                "(volume_id, label) VALUES ('test', 'Test')"
            )
            db.commit()

            db.fail_migration = True

            with self.assertRaises(sqlite3.OperationalError):
                initialize_catalog(db)

            self.assertFalse(db.in_transaction)
            self.assertEqual(
                db.execute("PRAGMA user_version").fetchone()[0],
                1,
            )
            self.assertEqual(
                schema_objects(db),
                SCHEMA_V1_OBJECTS,
            )
            self.assertEqual(
                db.execute(
                    "SELECT COUNT(*) FROM storage_volumes"
                ).fetchone()[0],
                1,
            )

            db.fail_migration = False
            initialize_catalog(db)

            self.assertEqual(
                schema_objects(db), SCHEMA_OBJECTS
            )

    def test_valid_qualification_link(self):
        self.insert_link()

        row = self.db.execute(
            "SELECT storage_state FROM recording_qualifications"
        ).fetchone()

        self.assertEqual(row[0], "QUALIFIED")

    def test_unknown_location_rejected(self):
        with self.assertRaises(sqlite3.IntegrityError):
            self.insert_link(location_id=999)

    def test_duplicate_source_qualification_rejected(self):
        self.insert_link()

        with self.assertRaises(sqlite3.IntegrityError):
            self.insert_link()

    def test_qualification_ids_scoped_to_source(self):
        self.insert_link()
        self.insert_link(source_id="another-ingestion")

        self.assertEqual(
            self.db.execute(
                "SELECT COUNT(*) FROM recording_qualifications"
            ).fetchone()[0],
            2,
        )

    def test_multiple_qualifications_preserve_history(self):
        self.insert_link()

        self.insert_link(
            source_qualification_id=2,
            qualification_status="REVIEW",
            storage_state="REVIEW",
        )

        rows = self.db.execute(
            """
            SELECT storage_state
            FROM recording_qualifications
            ORDER BY link_id
            """
        ).fetchall()

        self.assertEqual(
            rows,
            [("QUALIFIED",), ("REVIEW",)],
        )

    def test_conflict_cannot_be_linked(self):
        with self.assertRaises(sqlite3.IntegrityError):
            self.insert_link(storage_state="CONFLICT")

    def test_qualified_requires_consistent_evidence(self):
        for changes in (
            {"transfer_evidence": "FAILED"},
            {"received_bytes": None},
            {"received_bytes": 0},
            {"start_event_id": None},
            {"outcome_event_id": 1},
            {"action": "PROBE_AND_DECODE"},
            {"qualification_status": "REVIEW"},
        ):
            with self.subTest(changes=changes):
                with self.assertRaises(sqlite3.IntegrityError):
                    self.insert_link(**changes)

    def test_uncertain_transfer_can_be_preserved(self):

        for qualification_id, evidence in (
            (1, "FAILED"),
            (2, "UNKNOWN"),
        ):
            self.insert_link(
                source_qualification_id=qualification_id,
                transfer_evidence=evidence,
                action="PROBE_AND_DECODE",
                qualification_status="DECODE_OK",
                storage_state="UNCERTAIN",
            )

        self.assertEqual(
            self.db.execute(
                "SELECT COUNT(*) FROM recording_qualifications"
            ).fetchone()[0],
            2,
        )

    def test_invalid_source_identity_rejected(self):
        for changes in (
            {"source_id": ""},
            {"source_id": "source\x00"},
            {"source_qualification_id": 0},
            {"source_path": "video.mp4"},
            {"source_path": "/incoming/../video.mp4"},
        ):
            with self.subTest(changes=changes):
                with self.assertRaises(sqlite3.IntegrityError):
                    self.insert_link(**changes)

    def test_referenced_location_cannot_be_deleted(self):
        self.insert_link()

        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute("DELETE FROM recording_locations")

    def test_invalid_numeric_values_rejected(self):
        for changes in (
            {"received_bytes": -1},
            {"qualification_version": 0},
            {"start_event_id": -1},
            {"outcome_event_id": 1.5},
        ):
            with self.subTest(changes=changes):
                with self.assertRaises(sqlite3.IntegrityError):
                    self.insert_link(**changes)

    def test_pending_and_review_states_are_supported(self):
        self.insert_link(
            qualification_status="WAIT",
            storage_state="PENDING",
        )

        self.insert_link(
            source_qualification_id=2,
            qualification_status="REVIEW",
            storage_state="REVIEW",
        )

        self.assertEqual(
            self.db.execute(
                "SELECT COUNT(*) FROM recording_qualifications"
            ).fetchone()[0],
            2,
        )


if __name__ == "__main__":
    unittest.main()
