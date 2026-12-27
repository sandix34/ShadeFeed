"""Tests for transactional recording registration."""

import sqlite3
import tempfile
import unittest

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from threading import Barrier

from wildlife_station.ingestion.file_snapshot import FileSnapshot

from wildlife_station.storage.catalog_store import (
    connect_catalog,
    initialize_catalog,
)
from wildlife_station.storage.content_identity import ContentIdentity
from wildlife_station.storage.catalog_registration import (
    CatalogConflictError,
    register_recording,
    register_volume,
)


class CatalogRegistrationTests(unittest.TestCase):

    def setUp(self):
        self.db = connect_catalog(":memory:")
        self.addCleanup(self.db.close)
        initialize_catalog(self.db)

        register_volume(
            self.db,
            "volume-1",
            "Test volume",
        )

        self.identity = ContentIdentity(
            sha256="a" * 64,
            snapshot=FileSnapshot(
                device=1,
                inode=10,
                size=100,
                mtime_ns=1000,
                ctime_ns=1000,
            ),
        )

    def register(self, **overrides):
        values = {
            "volume_id": "volume-1",
            "camera_id": "umbra",
            "relative_path": "incoming/video.mp4",
            "identity": self.identity,
        }

        values.update(overrides)
        return register_recording(self.db, **values)

    def counts(self):
        return tuple(
            self.db.execute(
                f"SELECT COUNT(*) FROM {table}"
            ).fetchone()[0]
            for table in (
                "contents",
                "recordings",
                "recording_locations",
            )
        )

    def test_volume_registration_is_idempotent(self):
        self.assertFalse(
            register_volume(
                self.db, "volume-1", "Test volume"
            )
        )
        self.assertTrue(
            register_volume(
                self.db, "volume-2", "Second volume"
            )
        )

    def test_volume_label_conflict(self):
        with self.assertRaises(CatalogConflictError):
            register_volume(
                self.db, "volume-1", "Different label"
            )

    def test_volume_uuid_conflict(self):
        with self.assertRaises(CatalogConflictError):
            register_volume(
                self.db,
                "volume-1",
                "Test volume",
                "different-uuid",
            )

    def test_duplicate_filesystem_uuid_rejected(self):
        register_volume(
            self.db, "volume-2", "Second", "test-uuid"
        )

        with self.assertRaises(sqlite3.IntegrityError):
            register_volume(
                self.db, "volume-3", "Third", "test-uuid"
            )

    def test_invalid_volume_identifiers(self):
        for args in (
            ("", "Volume"),
            ("volume-2", ""),
            ("volume\x00", "Volume"),
            ("volume-2", "Volume", ""),
        ):
            with self.subTest(args=args):
                with self.assertRaises(ValueError):
                    register_volume(self.db, *args)

    def test_new_recording_registered(self):
        result = self.register()

        self.assertEqual(result.status, "CREATED")
        self.assertEqual(result.sha256, self.identity.sha256)
        self.assertEqual(self.counts(), (1, 1, 1))

        row = self.db.execute(
            """
            SELECT recording_id, camera_id,
                   original_filename, protected
            FROM recordings
            """
        ).fetchone()

        self.assertEqual(
            row,
            (result.recording_id, "umbra", "video.mp4", 1),
        )

    def test_repeated_registration_is_idempotent(self):
        first = self.register()
        second = self.register()

        self.assertEqual(second.status, "UNCHANGED")
        self.assertEqual(
            first.recording_id,
            second.recording_id,
        )
        self.assertEqual(self.counts(), (1, 1, 1))

    def test_unchanged_registration_preserves_location(self):
        self.register()

        before = self.db.execute(
            "SELECT * FROM recording_locations"
        ).fetchall()

        self.register()

        after = self.db.execute(
            "SELECT * FROM recording_locations"
        ).fetchall()

        self.assertEqual(before, after)

    def test_identical_content_at_different_paths(self):
        first = self.register()

        second = self.register(
            relative_path="incoming/other.mp4"
        )

        self.assertNotEqual(
            first.recording_id,
            second.recording_id,
        )
        self.assertEqual(self.counts(), (1, 2, 2))

    def test_same_path_on_different_volumes(self):
        self.register()

        register_volume(
            self.db, "volume-2", "Second volume"
        )

        self.register(volume_id="volume-2")

        self.assertEqual(self.counts(), (1, 2, 2))

    def test_changed_content_is_a_conflict(self):
        self.register()

        changed = replace(
            self.identity, sha256="b" * 64
        )

        with self.assertRaises(CatalogConflictError):
            self.register(identity=changed)

        self.assertEqual(self.counts(), (1, 1, 1))

    def test_changed_snapshot_is_a_conflict(self):
        self.register()

        changed = replace(
            self.identity,
            snapshot=replace(
                self.identity.snapshot,
                mtime_ns=2000,
            ),
        )

        with self.assertRaises(CatalogConflictError):
            self.register(identity=changed)

        self.assertEqual(self.counts(), (1, 1, 1))

    def test_camera_conflict(self):
        self.register()

        with self.assertRaises(CatalogConflictError):
            self.register(camera_id="other-camera")

        self.assertEqual(self.counts(), (1, 1, 1))

    def test_same_hash_with_different_size_is_rejected(self):
        self.register()

        changed = replace(
            self.identity,
            snapshot=replace(
                self.identity.snapshot,
                size=200,
            ),
        )

        with self.assertRaises(CatalogConflictError):
            self.register(
                identity=changed,
                relative_path="incoming/other.mp4",
            )

        self.assertEqual(self.counts(), (1, 1, 1))

    def test_unknown_volume_rejected(self):
        with self.assertRaises(ValueError):
            self.register(volume_id="unknown")

        self.assertEqual(self.counts(), (0, 0, 0))

    def test_invalid_paths_rejected(self):
        for path in (
            "",
            "/video.mp4",
            "../video.mp4",
            "incoming/../video.mp4",
            "./video.mp4",
            "incoming//video.mp4",
            "incoming/",
            "video\x00.mp4",
        ):
            with self.subTest(path=path):
                with self.assertRaises(ValueError):
                    self.register(relative_path=path)

        self.assertEqual(self.counts(), (0, 0, 0))

    def test_invalid_hash_rejected(self):
        for digest in ("abc", "A" * 64, "z" * 64):
            with self.subTest(digest=digest):
                invalid = replace(
                    self.identity, sha256=digest
                )

                with self.assertRaises(ValueError):
                    self.register(identity=invalid)

    def test_empty_recording_rejected(self):
        invalid = replace(
            self.identity,
            snapshot=replace(
                self.identity.snapshot, size=0
            ),
        )

        with self.assertRaises(ValueError):
            self.register(identity=invalid)

        self.assertEqual(self.counts(), (0, 0, 0))

    def test_missing_identity_rejected(self):
        with self.assertRaises(ValueError):
            self.register(identity=None)

    def test_historical_location_requires_review(self):
        self.register()

        self.db.execute(
            """
            UPDATE recording_locations
            SET ended_at = '2026-12-27T16:00:00Z'
            """
        )
        self.db.commit()

        with self.assertRaises(CatalogConflictError):
            self.register()

        self.assertEqual(self.counts(), (1, 1, 1))

    def test_failed_registration_rolls_back(self):
        self.db.execute(
            """
            CREATE TRIGGER simulate_failure
            BEFORE INSERT ON recording_locations
            BEGIN
                SELECT RAISE(ABORT, 'Simulated failure');
            END
            """
        )
        self.db.commit()

        with self.assertRaises(sqlite3.IntegrityError):
            self.register()

        self.assertEqual(self.counts(), (0, 0, 0))
        self.assertFalse(self.db.in_transaction)

        self.db.execute("DROP TRIGGER simulate_failure")
        self.db.commit()

        result = self.register()

        self.assertEqual(result.status, "CREATED")
        self.assertEqual(self.counts(), (1, 1, 1))

    def test_active_transaction_rejected(self):
        self.db.execute("BEGIN")

        with self.assertRaises(ValueError):
            self.register()

        self.assertTrue(self.db.in_transaction)
        self.db.rollback()

    def test_unrelated_database_rejected(self):
        with closing(connect_catalog(":memory:")) as db:

            with self.assertRaises(ValueError):
                register_volume(db, "volume-1", "Volume")

    def test_foreign_keys_must_be_enabled(self):
        self.db.execute("PRAGMA foreign_keys = OFF")

        with self.assertRaises(ValueError):
            self.register()

    def test_registration_persists_after_reopening(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "catalog.db"

            with closing(connect_catalog(path)) as db:
                initialize_catalog(db)
                register_volume(db, "volume-1", "Volume")

                first = register_recording(
                    db,
                    volume_id="volume-1",
                    camera_id="umbra",
                    relative_path="video.mp4",
                    identity=self.identity,
                )

            with closing(connect_catalog(path)) as db:
                initialize_catalog(db)

                second = register_recording(
                    db,
                    volume_id="volume-1",
                    camera_id="umbra",
                    relative_path="video.mp4",
                    identity=self.identity,
                )

            self.assertEqual(second.status, "UNCHANGED")
            self.assertEqual(
                first.recording_id, second.recording_id
            )

    def test_concurrent_registration_has_no_duplicates(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "catalog.db"

            with closing(connect_catalog(path)) as db:
                initialize_catalog(db)
                register_volume(db, "volume-1", "Volume")

            barrier = Barrier(2)

            def worker():
                with closing(connect_catalog(path)) as db:
                    barrier.wait(timeout=10)

                    return register_recording(
                        db,
                        volume_id="volume-1",
                        camera_id="umbra",
                        relative_path="video.mp4",
                        identity=self.identity,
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

            self.assertEqual(
                {result.status for result in results},
                {"CREATED", "UNCHANGED"},
            )
            self.assertEqual(
                results[0].recording_id,
                results[1].recording_id,
            )

            with closing(connect_catalog(path)) as db:
                count = db.execute(
                    "SELECT COUNT(*) FROM recordings"
                ).fetchone()[0]

                self.assertEqual(count, 1)


if __name__ == "__main__":
    unittest.main()
