import unittest

from pathlib import Path
from tempfile import TemporaryDirectory

from src.wildlife_station.ingestion.sqlite_store import (
    connect_database,
    initialize_database,
)

from src.wildlife_station.ingestion.transfer_store import (
    initialize_transfer_store,
    process_transfer_batch,
)

from src.wildlife_station.ingestion.qualification_policy import (
    TransferEvidence,
)

from src.wildlife_station.ingestion.transfer_evidence import (
    build_transfer_evidence_index,
)


class TestTransferEvidence(unittest.TestCase):

    def setUp(self):
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)

        self.connection = connect_database(
            Path(self.directory.name) / "test.db"
        )
        self.addCleanup(self.connection.close)

        initialize_database(self.connection)

        initialize_transfer_store(
            self.connection,
            "/incoming",
        )

        self.root = Path("/storage/incoming")
        self.path = self.root / "video.mp4"
        self.offset = 0

        with self.connection:
            self.source_id = self.connection.execute("""
                INSERT INTO log_sources (
                    device, inode, generation, path
                )
                VALUES (?, ?, ?, ?)
            """, (
                1, 2, 0, "/var/log/vsftpd.log"
            )).lastrowid

    def event(
        self,
        event_type,
        filename=None,
        path=None,
        username="umbra_ftp",
        received_bytes=None,
        status=None,
    ):
        self.offset += 100

        with self.connection:
            return self.connection.execute("""
                INSERT INTO log_events (
                    source_id, byte_offset,
                    raw_line, event_type,
                    username, filename, path,
                    bytes_received, status,
                    pid, client_ip
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                self.source_id,
                self.offset,
                event_type,
                event_type,
                username,
                filename,
                path,
                received_bytes,
                status,
                1000,
                "192.0.2.1",
            )).lastrowid

    def attempt(
        self,
        state="SUCCESS",
        filename="video.mp4",
        upload_path="/incoming/video.mp4",
        username="umbra_ftp",
        received_bytes=50000000,
    ):
        start_id = self.event(
            "STOR",
            filename=filename,
            username=username,
        )

        outcome_id = None
        reason = None

        if state in ("SUCCESS", "FAILED"):
            outcome_id = self.event(
                "UPLOAD",
                path=upload_path,
                username=username,
                received_bytes=received_bytes,
                status="OK" if state == "SUCCESS" else "FAIL",
            )

        elif state == "UNKNOWN":
            reason = "No upload outcome before timeout"

        with self.connection:
            self.connection.execute("""
                INSERT INTO transfer_attempts (
                    start_event_id,
                    outcome_event_id,
                    state,
                    reason
                )
                VALUES (?, ?, ?, ?)
            """, (
                start_id,
                outcome_id,
                state,
                reason,
            ))

        return start_id, outcome_id

    def catch_up(self):
        with self.connection:
            self.connection.execute("""
                UPDATE transfer_cursor
                SET last_event_id = (
                    SELECT COALESCE(MAX(id), 0)
                    FROM log_events
                )
                WHERE id = 1
            """)

    def index(self, catch_up=True, **overrides):
        if catch_up:
            self.catch_up()

        arguments = {
            "incoming_root": self.root,
            "ftp_directory": "/incoming",
            "ftp_username": "umbra_ftp",
        }

        arguments.update(overrides)

        return build_transfer_evidence_index(
            self.connection,
            **arguments,
        )

    def test_no_log_evidence(self):
        result = self.index().lookup(self.path)

        self.assertEqual(
            result.evidence,
            TransferEvidence.NO_LOG,
        )

        self.assertIsNone(result.received_bytes)

    def test_successful_transfer(self):
        start, outcome = self.attempt()

        result = self.index().lookup(self.path)

        self.assertEqual(
            result.evidence,
            TransferEvidence.SUCCESS,
        )

        self.assertEqual(result.received_bytes, 50000000)
        self.assertEqual(result.start_event_id, start)
        self.assertEqual(result.outcome_event_id, outcome)

    def test_failed_transfer(self):
        self.attempt(state="FAILED")

        result = self.index().lookup(self.path)

        self.assertEqual(
            result.evidence,
            TransferEvidence.FAILED,
        )

        self.assertEqual(result.received_bytes, 50000000)

    def test_in_progress_transfer(self):
        self.attempt(state="IN_PROGRESS")

        result = self.index().lookup(self.path)

        self.assertEqual(
            result.evidence,
            TransferEvidence.IN_PROGRESS,
        )

        self.assertIsNone(result.outcome_event_id)

    def test_unknown_transfer(self):
        self.attempt(state="UNKNOWN")

        result = self.index().lookup(self.path)

        self.assertEqual(
            result.evidence,
            TransferEvidence.UNKNOWN,
        )

    def test_duplicate_attempts_are_ambiguous(self):
        self.attempt()
        self.attempt()

        result = self.index().lookup(self.path)

        self.assertEqual(
            result.evidence,
            TransferEvidence.AMBIGUOUS,
        )

    def test_active_transfer_has_priority(self):
        self.attempt(state="SUCCESS")
        self.attempt(state="IN_PROGRESS")

        result = self.index().lookup(self.path)

        self.assertEqual(
            result.evidence,
            TransferEvidence.IN_PROGRESS,
        )

    def test_absolute_stor_filename(self):
        self.attempt(
            filename="/incoming/video.mp4"
        )

        result = self.index().lookup(self.path)

        self.assertEqual(
            result.evidence,
            TransferEvidence.SUCCESS,
        )

    def test_invalid_stor_filename_is_not_confirmed(self):
        self.attempt(
            filename="../video.mp4"
        )

        result = self.index().lookup(self.path)

        self.assertEqual(
            result.evidence,
            TransferEvidence.AMBIGUOUS,
        )

    def test_mismatched_paths_are_ambiguous(self):
        self.attempt(
            upload_path="/incoming/other.mp4"
        )

        index = self.index()

        for path in (
            self.path,
            self.root / "other.mp4",
        ):
            with self.subTest(path=path):

                self.assertEqual(
                    index.lookup(path).evidence,
                    TransferEvidence.AMBIGUOUS,
                )

    def test_other_ftp_account_is_ignored(self):
        self.attempt(username="other_ftp")

        result = self.index().lookup(self.path)

        self.assertEqual(
            result.evidence,
            TransferEvidence.NO_LOG,
        )

    def test_missing_ftp_account_is_ambiguous(self):
        self.attempt(username=None)

        result = self.index().lookup(self.path)

        self.assertEqual(
            result.evidence,
            TransferEvidence.AMBIGUOUS,
        )

    def test_unmatched_upload_is_ambiguous(self):
        self.event(
            "UPLOAD",
            path="/incoming/video.mp4",
            received_bytes=50000000,
            status="OK",
        )

        result = self.index().lookup(self.path)

        self.assertEqual(
            result.evidence,
            TransferEvidence.AMBIGUOUS,
        )

    def test_unmatched_upload_blocks_confirmation(self):
        self.attempt()

        self.event(
            "UPLOAD",
            path="/incoming/video.mp4",
            received_bytes=50000000,
            status="OK",
        )

        result = self.index().lookup(self.path)

        self.assertEqual(
            result.evidence,
            TransferEvidence.AMBIGUOUS,
        )

    def test_invalid_received_bytes(self):
        self.attempt(received_bytes=-1)

        result = self.index().lookup(self.path)

        self.assertEqual(
            result.evidence,
            TransferEvidence.SUCCESS,
        )

        self.assertIsNone(result.received_bytes)

    def test_backlog_blocks_lookup(self):
        self.attempt()

        index = self.index(catch_up=False)

        self.assertFalse(index.caught_up)

        with self.assertRaises(RuntimeError):
            index.lookup(self.path)

    def test_file_outside_incoming_directory(self):
        index = self.index()

        with self.assertRaises(ValueError):
            index.lookup("/other/video.mp4")

    def test_wrong_ftp_directory(self):
        with self.assertRaises(ValueError):
            self.index(ftp_directory="/other")

    def test_index_performs_no_writes(self):
        self.attempt()
        self.catch_up()

        before = self.connection.total_changes

        index = self.index(catch_up=False)
        index.lookup(self.path)

        self.assertEqual(
            self.connection.total_changes,
            before,
        )

        self.assertFalse(
            self.connection.in_transaction
        )

    def test_real_transfer_correlation_integration(self):
        start = self.event(
            "STOR",
            filename="video.mp4",
        )

        outcome = self.event(
            "UPLOAD",
            path="/incoming/video.mp4",
            received_bytes=50000000,
            status="OK",
        )

        processed = process_transfer_batch(
            self.connection,
            limit=100,
        )

        self.assertEqual(processed, 2)

        index = self.index(catch_up=False)

        self.assertTrue(index.caught_up)

        result = index.lookup(self.path)

        self.assertEqual(
            result.evidence,
            TransferEvidence.SUCCESS,
        )

        self.assertEqual(result.start_event_id, start)
        self.assertEqual(result.outcome_event_id, outcome)


if __name__ == "__main__":
    unittest.main()