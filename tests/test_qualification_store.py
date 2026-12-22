import json
import sqlite3
import unittest

from contextlib import closing
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory

from src.wildlife_station.ingestion.sqlite_store import (
    connect_database,
    initialize_database,
)

from src.wildlife_station.ingestion.file_snapshot import (
    FileSnapshot,
)

from src.wildlife_station.ingestion.media_probe import (
    MediaMetadata,
    ProbeResult,
    ProbeStatus,
)

from src.wildlife_station.ingestion.media_decode import (
    DecodeResult,
    DecodeStatus,
)

from src.wildlife_station.ingestion.qualification_policy import (
    QualificationAction,
    QualificationPlan,
    TransferEvidence,
)

from src.wildlife_station.ingestion.qualification_runner import (
    QualificationResult,
    QualificationStatus,
)

from src.wildlife_station.ingestion.qualification_store import (
    QUALIFICATION_VERSION,
    initialize_qualification_store,
    record_qualification,
)


class TestQualificationStore(unittest.TestCase):

    def setUp(self):
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)

        self.db_path = (
            Path(self.directory.name) / "test.db"
        )

        self.connection = connect_database(self.db_path)
        self.addCleanup(self.connection.close)

        self.connection.row_factory = sqlite3.Row

        initialize_database(self.connection)
        initialize_qualification_store(self.connection)

        self.snapshot = FileSnapshot(
            device=1,
            inode=100,
            size=50000000,
            mtime_ns=1000,
            ctime_ns=1000,
        )

        self.metadata = MediaMetadata(
            video_codec="hevc",
            width=3840,
            height=2160,
            duration_seconds=60.0,
            frame_rate=25.0,
            audio_codecs=("aac",),
        )

        self.probe = ProbeResult(
            status=ProbeStatus.OK,
            metadata=self.metadata,
            snapshot=self.snapshot,
        )

        self.plan = QualificationPlan(
            action=QualificationAction.PROBE,
            reason="Successful transfer with matching size",
        )

        self.result = QualificationResult(
            status=QualificationStatus.METADATA_OK,
            reason="Media metadata inspected",
            snapshot=self.snapshot,
            probe=self.probe,
        )

    def record(self, **overrides):
        arguments = {
            "path": "/storage/video.mp4",
            "snapshot": self.snapshot,
            "transfer_evidence": TransferEvidence.SUCCESS,
            "received_bytes": self.snapshot.size,
            "plan": self.plan,
            "result": self.result,
        }

        arguments.update(overrides)

        return record_qualification(
            self.connection,
            **arguments,
        )

    def rows(self):
        return self.connection.execute("""
            SELECT *
            FROM qualification_results
            ORDER BY id
        """).fetchall()

    def create_log_events(self):
        with self.connection:
            source = self.connection.execute("""
                INSERT INTO log_sources (
                    device, inode, generation, path
                )
                VALUES (?, ?, ?, ?)
            """, (
                1, 2, 0, "/var/log/vsftpd.log"
            )).lastrowid

            start = self.connection.execute("""
                INSERT INTO log_events (
                    source_id, byte_offset,
                    raw_line, event_type
                )
                VALUES (?, ?, ?, ?)
            """, (
                source, 0, "STOR", "STOR"
            )).lastrowid

            outcome = self.connection.execute("""
                INSERT INTO log_events (
                    source_id, byte_offset,
                    raw_line, event_type
                )
                VALUES (?, ?, ?, ?)
            """, (
                source, 100, "UPLOAD", "UPLOAD"
            )).lastrowid

        return start, outcome

    def test_initialization_is_idempotent(self):
        self.record()

        initialize_qualification_store(
            self.connection
        )

        self.assertEqual(len(self.rows()), 1)

    def test_record_qualification(self):
        record_id = self.record()

        row = self.rows()[0]

        self.assertEqual(row["id"], record_id)
        self.assertEqual(row["path"], "/storage/video.mp4")
        self.assertEqual(row["device"], 1)
        self.assertEqual(row["inode"], 100)
        self.assertEqual(row["size"], 50000000)
        self.assertEqual(row["mtime_ns"], 1000)
        self.assertEqual(row["ctime_ns"], 1000)
        self.assertEqual(row["transfer_evidence"], "SUCCESS")
        self.assertEqual(row["received_bytes"], 50000000)
        self.assertEqual(row["action"], "PROBE")
        self.assertEqual(row["status"], "METADATA_OK")
        self.assertEqual(row["plan_reason"], self.plan.reason)
        self.assertEqual(
            row["qualification_version"],
            QUALIFICATION_VERSION,
        )
        self.assertTrue(row["created_at"])

    def test_metadata_serialization(self):
        self.record()

        payload = json.loads(
            self.rows()[0]["result_json"]
        )

        metadata = payload["probe"]["metadata"]

        self.assertEqual(metadata["video_codec"], "hevc")
        self.assertEqual(metadata["width"], 3840)
        self.assertEqual(metadata["height"], 2160)
        self.assertEqual(metadata["duration_seconds"], 60.0)
        self.assertEqual(metadata["frame_rate"], 25.0)
        self.assertEqual(metadata["audio_codecs"], ["aac"])

    def test_decode_serialization(self):
        plan = QualificationPlan(
            action=QualificationAction.PROBE_AND_DECODE,
            reason="Unconfirmed transfer",
        )

        decode = DecodeResult(
            status=DecodeStatus.OK,
            elapsed_seconds=25.5,
            snapshot=self.snapshot,
        )

        result = QualificationResult(
            status=QualificationStatus.DECODE_OK,
            reason="Deep media decoding completed",
            snapshot=self.snapshot,
            probe=self.probe,
            decode=decode,
        )

        self.record(plan=plan, result=result)

        row = self.rows()[0]
        payload = json.loads(row["result_json"])

        self.assertEqual(row["status"], "DECODE_OK")
        self.assertEqual(
            payload["decode"]["elapsed_seconds"],
            25.5,
        )

    def test_history_is_preserved(self):
        first = self.record()
        second = self.record()

        self.assertNotEqual(first, second)
        self.assertEqual(len(self.rows()), 2)

    def test_persistence_after_reopening(self):
        record_id = self.record()

        with closing(
            connect_database(self.db_path)
        ) as connection:

            row = connection.execute("""
                SELECT status
                FROM qualification_results
                WHERE id = ?
            """, (record_id,)).fetchone()

        self.assertEqual(row[0], "METADATA_OK")

    def test_unknown_received_size(self):
        self.record(
            transfer_evidence=TransferEvidence.NO_LOG,
            received_bytes=None,
        )

        row = self.rows()[0]

        self.assertEqual(row["transfer_evidence"], "NO_LOG")
        self.assertIsNone(row["received_bytes"])
        self.assertIsNone(row["start_event_id"])
        self.assertIsNone(row["outcome_event_id"])

    def test_invalid_paths(self):
        paths = (
            "video.mp4",
            "../video.mp4",
            "/storage/../video.mp4",
        )

        for path in paths:
            with self.subTest(path=path):
                with self.assertRaises(ValueError):
                    self.record(path=path)

        self.assertEqual(len(self.rows()), 0)

    def test_missing_snapshot(self):
        with self.assertRaises(ValueError):
            self.record(snapshot=None)

        self.assertEqual(len(self.rows()), 0)

    def test_invalid_received_bytes(self):
        values = (-1, True, 12.5, "500")

        for value in values:
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    self.record(received_bytes=value)

        self.assertEqual(len(self.rows()), 0)

    def test_successful_snapshot_mismatch(self):
        changed = replace(
            self.snapshot,
            size=self.snapshot.size + 1,
        )

        result = replace(
            self.result,
            snapshot=changed,
        )

        with self.assertRaises(ValueError):
            self.record(result=result)

        self.assertEqual(len(self.rows()), 0)

    def test_retry_preserves_original_snapshot(self):
        changed = replace(
            self.snapshot,
            size=self.snapshot.size + 1,
        )

        result = QualificationResult(
            status=QualificationStatus.RETRY,
            reason="File changed during inspection",
            snapshot=changed,
        )

        self.record(result=result)

        row = self.rows()[0]
        payload = json.loads(row["result_json"])

        self.assertEqual(row["size"], self.snapshot.size)
        self.assertEqual(row["status"], "RETRY")
        self.assertEqual(
            payload["snapshot"]["size"],
            changed.size,
        )

    def test_valid_event_references(self):
        start, outcome = self.create_log_events()

        self.record(
            start_event_id=start,
            outcome_event_id=outcome,
        )

        row = self.rows()[0]

        self.assertEqual(row["start_event_id"], start)
        self.assertEqual(row["outcome_event_id"], outcome)

    def test_invalid_foreign_key_rolls_back(self):
        with self.assertRaises(sqlite3.IntegrityError):
            self.record(start_event_id=999999)

        self.assertEqual(len(self.rows()), 0)
        self.assertFalse(self.connection.in_transaction)

    def test_initialization_rejects_active_transaction(self):
        self.connection.execute("BEGIN")

        try:
            with self.assertRaises(ValueError):
                initialize_qualification_store(
                    self.connection
                )

            self.assertTrue(self.connection.in_transaction)

        finally:
            self.connection.rollback()

    def test_record_rejects_active_transaction(self):
        self.connection.execute("BEGIN")

        try:
            with self.assertRaises(ValueError):
                self.record()

            self.assertTrue(self.connection.in_transaction)

        finally:
            self.connection.rollback()

        self.assertEqual(len(self.rows()), 0)


if __name__ == "__main__":
    unittest.main()