"""Tests for the persistent recording catalog."""

import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from wildlife_station.storage.catalog_store import (
    CATALOG_APPLICATION_ID,
    CATALOG_SCHEMA_VERSION,
    SCHEMA_OBJECTS,
    connect_catalog,
    initialize_catalog,
)


class CatalogStoreTests(unittest.TestCase):

    def setUp(self):
        self.db = connect_catalog(":memory:")
        self.addCleanup(self.db.close)
        initialize_catalog(self.db)

    def add_volume(self, volume_id="volume-1", uuid=None):
        self.db.execute(
            """
            INSERT INTO storage_volumes
                (volume_id, label, filesystem_uuid)
            VALUES (?, ?, ?)
            """,
            (volume_id, volume_id, uuid),
        )

    def add_content(self, sha256="a" * 64, size=100):
        self.db.execute(
            """
            INSERT INTO contents (sha256, size_bytes)
            VALUES (?, ?)
            """,
            (sha256, size),
        )

    def add_recording(self, recording_id="recording-1",
                      sha256="a" * 64):
        self.db.execute(
            """
            INSERT INTO recordings
                (recording_id, camera_id, original_filename, sha256)
            VALUES (?, ?, ?, ?)
            """,
            (recording_id, "umbra", "video.mp4", sha256),
        )

    def add_location(self, recording_id="recording-1",
                     volume_id="volume-1",
                     path="incoming/video.mp4",
                     device=1, inode=10, size=100):
        self.db.execute(
            """
            INSERT INTO recording_locations
                (recording_id, volume_id, relative_path,
                 device, inode, size_bytes, mtime_ns, ctime_ns)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (recording_id, volume_id, path,
             device, inode, size, 1000, 1000),
        )

    def seed_catalog(self):
        self.add_volume()
        self.add_content()
        self.add_recording()

    def test_schema_initialization(self):
        objects = {
            row[0] for row in self.db.execute(
                "SELECT name FROM sqlite_schema "
                "WHERE name NOT GLOB 'sqlite_*'"
            )
        }

        self.assertEqual(objects, SCHEMA_OBJECTS)
        self.assertEqual(
            self.db.execute("PRAGMA application_id").fetchone()[0],
            CATALOG_APPLICATION_ID,
        )
        self.assertEqual(
            self.db.execute("PRAGMA user_version").fetchone()[0],
            CATALOG_SCHEMA_VERSION,
        )
        self.assertEqual(
            self.db.execute("PRAGMA foreign_keys").fetchone()[0],
            1,
        )

    def test_initialization_is_idempotent(self):
        self.seed_catalog()
        self.db.commit()

        initialize_catalog(self.db)

        self.assertEqual(
            self.db.execute("SELECT COUNT(*) FROM recordings")
            .fetchone()[0],
            1,
        )

    def test_catalog_persists_after_reopening(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "catalog.db"

            with closing(connect_catalog(path)) as db:
                initialize_catalog(db)
                db.execute(
                    "INSERT INTO storage_volumes "
                    "(volume_id, label) VALUES (?, ?)",
                    ("test-volume", "Test volume"),
                )
                db.commit()

            with closing(connect_catalog(path)) as db:
                initialize_catalog(db)
                row = db.execute(
                    "SELECT label FROM storage_volumes "
                    "WHERE volume_id = ?",
                    ("test-volume",),
                ).fetchone()

                self.assertEqual(row[0], "Test volume")

    def test_reject_unrelated_database(self):
        with closing(connect_catalog(":memory:")) as db:
            db.execute("CREATE TABLE unrelated (id INTEGER)")
            db.commit()

            with self.assertRaises(ValueError):
                initialize_catalog(db)

    def test_reject_unknown_application_id(self):
        with closing(connect_catalog(":memory:")) as db:
            db.execute("PRAGMA application_id = 123")

            with self.assertRaises(ValueError):
                initialize_catalog(db)

    def test_reject_unsupported_version(self):
        self.db.execute("PRAGMA user_version = 999")

        with self.assertRaises(ValueError):
            initialize_catalog(self.db)

    def test_reject_incomplete_schema(self):
        self.db.execute("DROP INDEX idx_current_location")
        self.db.commit()

        with self.assertRaises(ValueError):
            initialize_catalog(self.db)

    def test_foreign_keys_must_be_enabled(self):
        self.db.execute("PRAGMA foreign_keys = OFF")

        with self.assertRaises(ValueError):
            initialize_catalog(self.db)

    def test_reject_active_transaction(self):
        self.db.execute("BEGIN")

        with self.assertRaises(ValueError):
            initialize_catalog(self.db)

        self.assertTrue(self.db.in_transaction)
        self.db.rollback()

    def test_invalid_sha256_rejected(self):
        for value in ("abc", "A" * 64, "z" * 64, ""):
            with self.subTest(value=value):
                with self.assertRaises(sqlite3.IntegrityError):
                    self.add_content(sha256=value)

    def test_invalid_content_size_rejected(self):
        for size in (0, -1, 1.5):
            with self.subTest(size=size):
                with self.assertRaises(sqlite3.IntegrityError):
                    self.add_content(size=size)

    def test_recording_protected_by_default(self):
        self.seed_catalog()

        self.assertEqual(
            self.db.execute("SELECT protected FROM recordings")
            .fetchone()[0],
            1,
        )

    def test_multiple_recordings_can_share_content(self):
        self.seed_catalog()
        self.add_recording(recording_id="recording-2")

        self.assertEqual(
            self.db.execute("SELECT COUNT(*) FROM contents")
            .fetchone()[0],
            1,
        )
        self.assertEqual(
            self.db.execute("SELECT COUNT(*) FROM recordings")
            .fetchone()[0],
            2,
        )

    def test_recording_requires_known_content(self):
        with self.assertRaises(sqlite3.IntegrityError):
            self.add_recording()

    def test_location_requires_known_recording_and_volume(self):
        self.seed_catalog()

        with self.assertRaises(sqlite3.IntegrityError):
            self.add_location(recording_id="unknown")

        with self.assertRaises(sqlite3.IntegrityError):
            self.add_location(volume_id="unknown")

    def test_invalid_relative_paths_rejected(self):
        self.seed_catalog()

        paths = (
            "",
            "/video.mp4",
            "../video.mp4",
            "incoming/../video.mp4",
            "./video.mp4",
            "incoming//video.mp4",
            "incoming/",
            "video\x00.mp4",
        )

        for path in paths:
            with self.subTest(path=path):
                with self.assertRaises(sqlite3.IntegrityError):
                    self.add_location(path=path)

    def test_invalid_file_snapshot_rejected(self):
        self.seed_catalog()

        for values in (
            {"device": -1},
            {"inode": 0},
            {"size": 0},
            {"size": -1},
            {"size": 1.5},
        ):
            with self.subTest(values=values):
                with self.assertRaises(sqlite3.IntegrityError):
                    self.add_location(**values)

    def test_active_location_is_unique(self):
        self.seed_catalog()
        self.add_recording(recording_id="recording-2")
        self.add_location()

        with self.assertRaises(sqlite3.IntegrityError):
            self.add_location(recording_id="recording-2")

    def test_recording_has_one_active_location_per_volume(self):
        self.seed_catalog()
        self.add_location()

        with self.assertRaises(sqlite3.IntegrityError):
            self.add_location(path="archive/video.mp4")

    def test_location_history_is_preserved(self):
        self.seed_catalog()
        self.add_location()

        self.db.execute(
            "UPDATE recording_locations "
            "SET ended_at = '2026-12-27T16:00:00Z'"
        )

        self.add_location(path="archive/video.mp4")

        rows = self.db.execute(
            "SELECT relative_path, ended_at "
            "FROM recording_locations ORDER BY location_id"
        ).fetchall()

        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0][0], "incoming/video.mp4")
        self.assertIsNotNone(rows[0][1])
        self.assertEqual(rows[1][0], "archive/video.mp4")
        self.assertIsNone(rows[1][1])

    def test_same_path_allowed_on_different_volumes(self):
        self.seed_catalog()
        self.add_volume(volume_id="volume-2")
        self.add_recording(recording_id="recording-2")
        self.add_location()

        self.add_location(
            recording_id="recording-2",
            volume_id="volume-2",
        )

        self.assertEqual(
            self.db.execute(
                "SELECT COUNT(*) FROM recording_locations"
            ).fetchone()[0],
            2,
        )

    def test_filesystem_uuid_is_unique(self):
        self.add_volume(uuid="test-uuid")

        with self.assertRaises(sqlite3.IntegrityError):
            self.add_volume(
                volume_id="volume-2", uuid="test-uuid"
            )

    def test_referenced_content_cannot_be_deleted(self):
        self.seed_catalog()

        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute("DELETE FROM contents")


if __name__ == "__main__":
    unittest.main()
