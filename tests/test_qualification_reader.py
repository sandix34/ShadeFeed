"""Tests for read-only ingestion qualification assessment."""

import sqlite3
import tempfile
import unittest

from contextlib import closing
from dataclasses import replace
from pathlib import Path

from wildlife_station.ingestion.file_snapshot import FileSnapshot
from wildlife_station.ingestion.sqlite_store import initialize_database
from wildlife_station.ingestion.qualification_store import (
    initialize_qualification_store,
    QUALIFICATION_VERSION,
)

from wildlife_station.storage.qualification_reader import (
    QualificationObservation,
    StorageQualificationState,
    assess_qualification,
    open_ingestion_readonly,
    read_latest_qualification,
)


class QualificationAssessmentTests(unittest.TestCase):

    def setUp(self):
        self.path = Path("/incoming/video.mp4")

        self.snapshot = FileSnapshot(
            device=1,
            inode=10,
            size=100,
            mtime_ns=1000,
            ctime_ns=1000,
        )

        self.observation = QualificationObservation(
            qualification_id=1,
            path=str(self.path),
            snapshot=self.snapshot,
            transfer_evidence="SUCCESS",
            received_bytes=100,
            start_event_id=1,
            outcome_event_id=2,
            action="PROBE",
            status="METADATA_OK",
            qualification_version=QUALIFICATION_VERSION,
            created_at="2026-12-28T15:00:00Z",
            result_json="{}",
        )

    def assess(self, **changes):
        return assess_qualification(
            self.path,
            self.snapshot,
            replace(self.observation, **changes),
        ).state

    def test_successful_metadata_qualification(self):
        self.assertEqual(
            self.assess(),
            StorageQualificationState.QUALIFIED,
        )

    def test_successful_decode_qualification(self):
        self.assertEqual(
            self.assess(
                action="PROBE_AND_DECODE",
                status="DECODE_OK",
            ),
            StorageQualificationState.QUALIFIED,
        )

    def test_uncertain_transfers_remain_uncertain(self):
        for evidence in (
            "FAILED", "UNKNOWN", "NO_LOG", "AMBIGUOUS"
        ):
            with self.subTest(evidence=evidence):
                self.assertEqual(
                    self.assess(
                        transfer_evidence=evidence,
                        action="PROBE_AND_DECODE",
                        status="DECODE_OK",
                    ),
                    StorageQualificationState.UNCERTAIN,
                )

    def test_unconfirmed_byte_count(self):
        for size in (None, 0, 99, 101):
            with self.subTest(size=size):
                self.assertEqual(
                    self.assess(received_bytes=size),
                    StorageQualificationState.UNCERTAIN,
                )

    def test_invalid_transfer_references(self):
        for changes in (
            {"start_event_id": None},
            {"outcome_event_id": None},
            {"start_event_id": 0},
            {"outcome_event_id": 1},
        ):
            with self.subTest(changes=changes):
                self.assertEqual(
                    self.assess(**changes),
                    StorageQualificationState.UNCERTAIN,
                )

    def test_positive_result_during_active_transfer(self):
        self.assertEqual(
            self.assess(transfer_evidence="IN_PROGRESS"),
            StorageQualificationState.CONFLICT,
        )

    def test_wait_and_retry_are_pending(self):
        for status in ("WAIT", "RETRY"):
            with self.subTest(status=status):
                self.assertEqual(
                    self.assess(status=status),
                    StorageQualificationState.PENDING,
                )

    def test_missing_qualification(self):
        result = assess_qualification(
            self.path,
            self.snapshot,
            None,
        )

        self.assertEqual(
            result.state,
            StorageQualificationState.PENDING,
        )

    def test_review_status_preserved(self):
        self.assertEqual(
            self.assess(status="REVIEW"),
            StorageQualificationState.REVIEW,
        )

    def test_changed_file_snapshot(self):
        for changes in (
            {"device": 2},
            {"inode": 11},
            {"size": 101},
            {"mtime_ns": 2000},
            {"ctime_ns": 2000},
        ):
            with self.subTest(changes=changes):
                changed = replace(self.snapshot, **changes)

                self.assertEqual(
                    self.assess(snapshot=changed),
                    StorageQualificationState.CONFLICT,
                )

    def test_different_recording_path(self):
        self.assertEqual(
            self.assess(path="/incoming/other.mp4"),
            StorageQualificationState.CONFLICT,
        )

    def test_unsupported_qualification_version(self):
        self.assertEqual(
            self.assess(qualification_version=999),
            StorageQualificationState.REVIEW,
        )

    def test_unknown_transfer_evidence(self):
        self.assertEqual(
            self.assess(transfer_evidence="INVALID"),
            StorageQualificationState.REVIEW,
        )

    def test_unknown_qualification_status(self):
        self.assertEqual(
            self.assess(status="INVALID"),
            StorageQualificationState.REVIEW,
        )

    def test_inconsistent_qualification_action(self):
        self.assertEqual(
            self.assess(action="PROBE_AND_DECODE"),
            StorageQualificationState.CONFLICT,
        )

    def test_empty_recording_requires_review(self):
        result = assess_qualification(
            self.path,
            replace(self.snapshot, size=0),
            None,
        )

        self.assertEqual(
            result.state,
            StorageQualificationState.REVIEW,
        )

    def test_missing_snapshot_rejected(self):
        with self.assertRaises(ValueError):
            assess_qualification(
                self.path,
                None,
                self.observation,
            )

    def test_invalid_recording_path_rejected(self):
        with self.assertRaises(ValueError):
            assess_qualification(
                "video.mp4",
                self.snapshot,
                self.observation,
            )


class QualificationReaderTests(unittest.TestCase):

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)

        self.database = (
            Path(directory.name) / "ingestion.db"
        )

        self.path = "/incoming/video.mp4"

        with closing(sqlite3.connect(self.database)) as db:
            db.execute("PRAGMA foreign_keys = ON")

            initialize_database(db)
            initialize_qualification_store(db)

            db.execute(
                """
                INSERT INTO log_sources
                    (id, device, inode, generation, path)
                VALUES (1, 1, 20, 1, '/logs/vsftpd.log')
                """
            )

            db.executemany(
                """
                INSERT INTO log_events
                    (id, source_id, byte_offset,
                     raw_line, event_type)
                VALUES (?, 1, ?, ?, ?)
                """,
                (
                    (1, 0, "Test start", "STOR"),
                    (2, 100, "Test success", "UPLOAD"),
                ),
            )

            db.commit()

    def insert_qualification(self, status):

        with closing(sqlite3.connect(self.database)) as db:
            db.execute("PRAGMA foreign_keys = ON")

            db.execute(
                """
                INSERT INTO qualification_results (
                    path,
                    device,
                    inode,
                    size,
                    mtime_ns,
                    ctime_ns,
                    transfer_evidence,
                    received_bytes,
                    start_event_id,
                    outcome_event_id,
                    action,
                    plan_reason,
                    status,
                    result_json,
                    qualification_version
                )
                VALUES (?, 1, 10, 100, 1000, 1000,
                        'SUCCESS', 100, 1, 2, 'PROBE',
                        'Test qualification', ?, '{}', ?)
                """,
                (
                    self.path,
                    status,
                    QUALIFICATION_VERSION,
                ),
            )

            db.commit()

    def test_database_connection_is_read_only(self):

        with closing(
            open_ingestion_readonly(self.database)
        ) as db:

            self.assertEqual(
                db.execute("PRAGMA query_only").fetchone()[0],
                1,
            )

            with self.assertRaises(sqlite3.OperationalError):
                db.execute("CREATE TABLE forbidden (id INTEGER)")

            db.execute("PRAGMA query_only = OFF")

            with self.assertRaises(sqlite3.OperationalError):
                db.execute("CREATE TABLE forbidden (id INTEGER)")

    def test_missing_database_is_not_created(self):
        missing = self.database.parent / "missing.db"

        with self.assertRaises(sqlite3.OperationalError):
            open_ingestion_readonly(missing)

        self.assertFalse(missing.exists())

    def test_latest_qualification_is_selected(self):
        self.insert_qualification("METADATA_OK")
        self.insert_qualification("REVIEW")

        with closing(
            open_ingestion_readonly(self.database)
        ) as db:
            observation = read_latest_qualification(
                db, self.path
            )

        self.assertEqual(observation.qualification_id, 2)
        self.assertEqual(observation.status, "REVIEW")
        self.assertEqual(observation.received_bytes, 100)
        self.assertEqual(observation.start_event_id, 1)
        self.assertEqual(observation.outcome_event_id, 2)
        self.assertEqual(
            observation.snapshot,
            FileSnapshot(1, 10, 100, 1000, 1000),
        )

    def test_missing_qualification_returns_none(self):
        with closing(
            open_ingestion_readonly(self.database)
        ) as db:
            self.assertIsNone(
                read_latest_qualification(
                    db, "/incoming/missing.mp4"
                )
            )

    def test_writable_connection_rejected(self):
        with closing(sqlite3.connect(self.database)) as db:
            with self.assertRaises(ValueError):
                read_latest_qualification(db, self.path)

    def test_relative_recording_path_rejected(self):
        with closing(
            open_ingestion_readonly(self.database)
        ) as db:
            with self.assertRaises(ValueError):
                read_latest_qualification(db, "video.mp4")

    def test_relative_database_path_rejected(self):
        with self.assertRaises(ValueError):
            open_ingestion_readonly("ingestion.db")

    def test_missing_schema_is_not_silently_ignored(self):
        path = self.database.parent / "empty.db"

        with closing(sqlite3.connect(path)):
            pass

        with closing(open_ingestion_readonly(path)) as db:
            with self.assertRaises(sqlite3.OperationalError):
                read_latest_qualification(db, self.path)


if __name__ == "__main__":
    unittest.main()
