"""Tests for transactional qualification linkage."""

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
from wildlife_station.storage.catalog_registration import (
    register_volume,
    register_recording,
)
from wildlife_station.storage.content_identity import ContentIdentity
from wildlife_station.storage.qualification_reader import (
    QualificationObservation,
    StorageQualificationState,
)
from wildlife_station.storage.qualification_link_store import (
    QualificationLinkConflict,
    link_qualification,
)


class QualificationLinkStoreTests(unittest.TestCase):

    def setUp(self):
        self.db = connect_catalog(":memory:")
        self.addCleanup(self.db.close)

        self.snapshot = FileSnapshot(
            device=1,
            inode=10,
            size=100,
            mtime_ns=1000,
            ctime_ns=1000,
        )

        self.identity = ContentIdentity(
            sha256="a" * 64,
            snapshot=self.snapshot,
        )

        self.recording_id = self.prepare_catalog(self.db)

        self.observation = QualificationObservation(
            qualification_id=1,
            path="/incoming/video.mp4",
            snapshot=self.snapshot,
            transfer_evidence="SUCCESS",
            received_bytes=100,
            start_event_id=1,
            outcome_event_id=2,
            action="PROBE",
            status="METADATA_OK",
            qualification_version=1,
            created_at="2026-12-28T15:00:00Z",
            result_json="{}",
        )

    def prepare_catalog(self, db):
        initialize_catalog(db)
        register_volume(db, "volume-1", "Test volume")

        result = register_recording(
            db,
            volume_id="volume-1",
            camera_id="umbra",
            relative_path="video.mp4",
            identity=self.identity,
        )

        return result.recording_id

    def link(self, **overrides):
        values = {
            "source_id": "test-ingestion",
            "recording_id": self.recording_id,
            "volume_id": "volume-1",
            "volume_root": "/incoming",
            "observation": self.observation,
        }

        values.update(overrides)

        return link_qualification(self.db, **values)

    def count_links(self):
        return self.db.execute(
            "SELECT COUNT(*) FROM recording_qualifications"
        ).fetchone()[0]

    def test_create_qualification_link(self):
        result = self.link()

        self.assertEqual(result.status, "CREATED")
        self.assertEqual(
            result.storage_state,
            StorageQualificationState.QUALIFIED,
        )
        self.assertEqual(self.count_links(), 1)

        row = self.db.execute(
            """
            SELECT source_id, source_qualification_id,
                   source_path, storage_state
            FROM recording_qualifications
            """
        ).fetchone()

        self.assertEqual(
            row,
            (
                "test-ingestion",
                1,
                "/incoming/video.mp4",
                "QUALIFIED",
            ),
        )

    def test_repeated_link_is_idempotent(self):
        first = self.link()

        before = self.db.execute(
            "SELECT * FROM recording_qualifications"
        ).fetchall()

        second = self.link()

        after = self.db.execute(
            "SELECT * FROM recording_qualifications"
        ).fetchall()

        self.assertEqual(second.status, "UNCHANGED")
        self.assertEqual(first.link_id, second.link_id)
        self.assertEqual(before, after)
        self.assertEqual(self.count_links(), 1)

    def test_source_identifiers_are_independent(self):
        self.link()
        self.link(source_id="another-ingestion")

        self.assertEqual(self.count_links(), 2)

    def test_new_qualification_preserves_history(self):
        self.link()

        newer = replace(
            self.observation,
            qualification_id=2,
            status="REVIEW",
        )

        self.link(observation=newer)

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

    def test_uncertain_qualification_preserved(self):
        uncertain = replace(
            self.observation,
            transfer_evidence="FAILED",
            status="DECODE_OK",
            action="PROBE_AND_DECODE",
        )

        result = self.link(observation=uncertain)

        self.assertEqual(
            result.storage_state,
            StorageQualificationState.UNCERTAIN,
        )

    def test_pending_qualification_preserved(self):
        pending = replace(
            self.observation,
            status="WAIT",
        )

        result = self.link(observation=pending)

        self.assertEqual(
            result.storage_state,
            StorageQualificationState.PENDING,
        )

    def test_unsupported_version_requires_review(self):
        unsupported = replace(
            self.observation,
            qualification_version=999,
        )

        result = self.link(observation=unsupported)

        self.assertEqual(
            result.storage_state,
            StorageQualificationState.REVIEW,
        )

    def test_different_path_rejected(self):
        wrong = replace(
            self.observation,
            path="/incoming/other.mp4",
        )

        with self.assertRaises(QualificationLinkConflict):
            self.link(observation=wrong)

        self.assertEqual(self.count_links(), 0)

    def test_snapshot_mismatch_rejected(self):
        for changes in (
            {"device": 2},
            {"inode": 11},
            {"size": 101},
            {"mtime_ns": 2000},
            {"ctime_ns": 2000},
        ):
            with self.subTest(changes=changes):
                wrong = replace(
                    self.observation,
                    snapshot=replace(self.snapshot, **changes),
                )

                with self.assertRaises(QualificationLinkConflict):
                    self.link(observation=wrong)

        self.assertEqual(self.count_links(), 0)

    def test_unknown_recording_or_volume_rejected(self):
        for changes in (
            {"recording_id": "unknown"},
            {"volume_id": "unknown"},
        ):
            with self.subTest(changes=changes):
                with self.assertRaises(QualificationLinkConflict):
                    self.link(**changes)

    def test_wrong_volume_root_rejected(self):
        with self.assertRaises(QualificationLinkConflict):
            self.link(volume_root="/different")

    def test_ended_location_rejected(self):
        self.db.execute(
            """
            UPDATE recording_locations
            SET ended_at = '2026-12-28T15:00:00Z'
            """
        )
        self.db.commit()

        with self.assertRaises(QualificationLinkConflict):
            self.link()

    def test_inconsistent_catalog_size_rejected(self):
        self.db.execute(
            "UPDATE contents SET size_bytes = 101"
        )
        self.db.commit()

        with self.assertRaises(QualificationLinkConflict):
            self.link()

    def test_existing_link_cannot_be_overwritten(self):
        self.link()

        changed = replace(
            self.observation,
            result_json='{"changed": true}',
        )

        with self.assertRaises(QualificationLinkConflict):
            self.link(observation=changed)

        self.assertEqual(self.count_links(), 1)

    def test_source_qualification_cannot_link_twice(self):
        self.link()

        register_volume(
            self.db, "volume-2", "Second volume"
        )

        other = register_recording(
            self.db,
            volume_id="volume-2",
            camera_id="umbra",
            relative_path="video.mp4",
            identity=self.identity,
        )

        with self.assertRaises(QualificationLinkConflict):
            self.link(
                recording_id=other.recording_id,
                volume_id="volume-2",
            )

        self.assertEqual(self.count_links(), 1)

    def test_invalid_identifiers_rejected(self):
        for changes in (
            {"source_id": ""},
            {"source_id": None},
            {"source_id": "source\x00"},
            {"recording_id": ""},
            {"volume_id": ""},
        ):
            with self.subTest(changes=changes):
                with self.assertRaises(ValueError):
                    self.link(**changes)

    def test_invalid_volume_root_rejected(self):
        for root in ("incoming", "/data/../incoming"):
            with self.subTest(root=root):
                with self.assertRaises(ValueError):
                    self.link(volume_root=root)

    def test_missing_observation_rejected(self):
        with self.assertRaises(ValueError):
            self.link(observation=None)

    def test_invalid_qualification_identifier_rejected(self):
        for identifier in (0, -1, None, "1"):
            with self.subTest(identifier=identifier):
                invalid = replace(
                    self.observation,
                    qualification_id=identifier,
                )

                with self.assertRaises(ValueError):
                    self.link(observation=invalid)

    def test_invalid_result_json_rejected(self):
        for payload in ("invalid", "[]", "null", ""):
            with self.subTest(payload=payload):
                invalid = replace(
                    self.observation,
                    result_json=payload,
                )

                with self.assertRaises(ValueError):
                    self.link(observation=invalid)

    def test_active_transaction_rejected(self):
        self.db.execute("BEGIN")

        with self.assertRaises(ValueError):
            self.link()

        self.assertTrue(self.db.in_transaction)
        self.db.rollback()

    def test_foreign_keys_required(self):
        self.db.execute("PRAGMA foreign_keys = OFF")

        with self.assertRaises(ValueError):
            self.link()

    def test_unrelated_database_rejected(self):
        with closing(connect_catalog(":memory:")) as db:

            with self.assertRaises(ValueError):
                link_qualification(
                    db,
                    source_id="test-ingestion",
                    recording_id=self.recording_id,
                    volume_id="volume-1",
                    volume_root="/incoming",
                    observation=self.observation,
                )

    def test_failed_link_rolls_back(self):
        self.db.execute(
            """
            CREATE TRIGGER simulate_link_failure
            BEFORE INSERT ON recording_qualifications
            BEGIN
                SELECT RAISE(ABORT, 'Simulated failure');
            END
            """
        )
        self.db.commit()

        with self.assertRaises(sqlite3.IntegrityError):
            self.link()

        self.assertEqual(self.count_links(), 0)
        self.assertFalse(self.db.in_transaction)

        self.db.execute("DROP TRIGGER simulate_link_failure")
        self.db.commit()

        self.assertEqual(self.link().status, "CREATED")

    def test_link_preserved_after_location_change(self):
        self.link()

        self.db.execute(
            """
            UPDATE recording_locations
            SET ended_at = '2026-12-28T15:00:00Z'
            """
        )

        self.db.execute(
            """
            INSERT INTO recording_locations (
                recording_id, volume_id, relative_path,
                device, inode, size_bytes, mtime_ns, ctime_ns
            )
            VALUES (?, 'volume-1', 'archive/video.mp4',
                    1, 20, 100, 2000, 2000)
            """,
            (self.recording_id,),
        )
        self.db.commit()

        row = self.db.execute(
            """
            SELECT l.relative_path, l.ended_at
            FROM recording_qualifications AS q
            JOIN recording_locations AS l
                ON l.location_id = q.location_id
            """
        ).fetchone()

        self.assertEqual(row[0], "video.mp4")
        self.assertIsNotNone(row[1])

    def test_concurrent_linkage_has_no_duplicates(self):

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "catalog.db"

            with closing(connect_catalog(path)) as db:
                recording_id = self.prepare_catalog(db)

            barrier = Barrier(2)

            def worker():
                with closing(connect_catalog(path)) as db:
                    barrier.wait(timeout=10)

                    return link_qualification(
                        db,
                        source_id="test-ingestion",
                        recording_id=recording_id,
                        volume_id="volume-1",
                        volume_root="/incoming",
                        observation=self.observation,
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
                results[0].link_id,
                results[1].link_id,
            )


if __name__ == "__main__":
    unittest.main()
