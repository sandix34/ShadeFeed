import unittest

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
    initialize_qualification_store,
    record_qualification,
)

from src.wildlife_station.ingestion.qualification_cache import (
    find_reusable_qualification,
)


class TestQualificationCache(unittest.TestCase):

    def setUp(self):
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)

        self.connection = connect_database(
            Path(self.directory.name) / "test.db"
        )
        self.addCleanup(self.connection.close)

        initialize_database(self.connection)
        initialize_qualification_store(self.connection)

        self.path = Path("/storage/video.mp4")

        self.snapshot = FileSnapshot(
            device=1,
            inode=100,
            size=50000000,
            mtime_ns=1000,
            ctime_ns=1000,
        )

        self.plan = QualificationPlan(
            action=QualificationAction.PROBE,
            reason="Successful transfer with matching size",
        )

        self.start_id, self.outcome_id = (
            self.create_log_events()
        )

    def create_log_events(self):
        with self.connection:
            source_id = self.connection.execute("""
                INSERT INTO log_sources (
                    device, inode, generation, path
                )
                VALUES (?, ?, ?, ?)
            """, (
                1, 2, 0, "/var/log/vsftpd.log"
            )).lastrowid

            start_id = self.connection.execute("""
                INSERT INTO log_events (
                    source_id, byte_offset,
                    raw_line, event_type
                )
                VALUES (?, ?, ?, ?)
            """, (
                source_id, 0, "STOR", "STOR"
            )).lastrowid

            outcome_id = self.connection.execute("""
                INSERT INTO log_events (
                    source_id, byte_offset,
                    raw_line, event_type
                )
                VALUES (?, ?, ?, ?)
            """, (
                source_id, 100, "UPLOAD", "UPLOAD"
            )).lastrowid

        return start_id, outcome_id

    def arguments(self):
        return {
            "path": self.path,
            "snapshot": self.snapshot,
            "transfer_evidence": TransferEvidence.SUCCESS,
            "received_bytes": self.snapshot.size,
            "plan": self.plan,
            "start_event_id": self.start_id,
            "outcome_event_id": self.outcome_id,
        }

    def record(self, **overrides):
        arguments = self.arguments()
        arguments.update(overrides)

        if "result" not in arguments:
            arguments["result"] = QualificationResult(
                status=QualificationStatus.METADATA_OK,
                reason="Media metadata inspected",
                snapshot=arguments["snapshot"],
            )

        return record_qualification(
            self.connection,
            **arguments,
        )

    def lookup(self, **overrides):
        arguments = self.arguments()
        arguments.update(overrides)

        return find_reusable_qualification(
            self.connection,
            **arguments,
        )

    def test_no_previous_qualification(self):
        self.assertIsNone(self.lookup())

    def test_exact_match_is_reusable(self):
        record_id = self.record()

        cached = self.lookup()

        self.assertIsNotNone(cached)
        self.assertEqual(cached.record_id, record_id)
        self.assertEqual(
            cached.status,
            QualificationStatus.METADATA_OK,
        )

    def test_failed_transfer_with_successful_decode(self):
        plan = QualificationPlan(
            action=QualificationAction.PROBE_AND_DECODE,
            reason="Failed transfer requires deep decoding",
        )

        result = QualificationResult(
            status=QualificationStatus.DECODE_OK,
            reason="Deep media decoding completed",
            snapshot=self.snapshot,
        )

        record_id = self.record(
            transfer_evidence=TransferEvidence.FAILED,
            plan=plan,
            result=result,
        )

        cached = self.lookup(
            transfer_evidence=TransferEvidence.FAILED,
            plan=plan,
        )

        self.assertIsNotNone(cached)
        self.assertEqual(cached.record_id, record_id)
        self.assertEqual(
            cached.status,
            QualificationStatus.DECODE_OK,
        )

    def test_lookup_performs_no_writes(self):
        self.record()

        before = self.connection.total_changes

        self.lookup()
        self.lookup()
        self.lookup()

        self.assertEqual(
            self.connection.total_changes,
            before,
        )

        self.assertFalse(
            self.connection.in_transaction
        )

    def test_different_path_is_not_reusable(self):
        self.record()

        self.assertIsNone(
            self.lookup(path="/storage/other.mp4")
        )

    def test_changed_physical_identity(self):
        self.record()

        changes = (
            {"device": 2},
            {"inode": 101},
            {"size": 50000001},
            {"mtime_ns": 2000},
            {"ctime_ns": 2000},
        )

        for change in changes:
            with self.subTest(change=change):
                snapshot = replace(
                    self.snapshot,
                    **change,
                )

                self.assertIsNone(
                    self.lookup(snapshot=snapshot)
                )

    def test_changed_transfer_evidence(self):
        self.record()

        self.assertIsNone(
            self.lookup(
                transfer_evidence=TransferEvidence.FAILED
            )
        )

    def test_unconfirmed_evidence_is_not_reused(self):
        evidence_values = (
            TransferEvidence.UNKNOWN,
            TransferEvidence.IN_PROGRESS,
            TransferEvidence.NO_LOG,
            TransferEvidence.AMBIGUOUS,
        )

        for evidence in evidence_values:
            with self.subTest(evidence=evidence):

                self.record(
                    transfer_evidence=evidence
                )

                self.assertIsNone(
                    self.lookup(
                        transfer_evidence=evidence
                    )
                )

    def test_changed_received_bytes(self):
        self.record()

        self.assertIsNone(
            self.lookup(
                received_bytes=self.snapshot.size + 1
            )
        )

    def test_changed_event_references(self):
        self.record()

        self.assertIsNone(
            self.lookup(
                start_event_id=self.start_id + 100
            )
        )

        self.assertIsNone(
            self.lookup(
                outcome_event_id=self.outcome_id + 100
            )
        )

    def test_changed_action(self):
        self.record()

        plan = replace(
            self.plan,
            action=QualificationAction.PROBE_AND_DECODE,
        )

        self.assertIsNone(
            self.lookup(plan=plan)
        )

    def test_changed_plan_reason(self):
        self.record()

        plan = replace(
            self.plan,
            reason="Different qualification reason",
        )

        self.assertIsNone(
            self.lookup(plan=plan)
        )

    def test_changed_qualification_version(self):
        self.record()

        with self.connection:
            self.connection.execute("""
                UPDATE qualification_results
                SET qualification_version =
                    qualification_version + 1
            """)

        self.assertIsNone(self.lookup())

    def test_latest_non_successful_result_blocks_reuse(self):
        self.record()

        statuses = (
            QualificationStatus.WAIT,
            QualificationStatus.RETRY,
            QualificationStatus.REVIEW,
        )

        for status in statuses:
            with self.subTest(status=status):

                result = QualificationResult(
                    status=status,
                    reason="Qualification not confirmed",
                    snapshot=self.snapshot,
                )

                self.record(result=result)

                self.assertIsNone(self.lookup())

    def test_latest_changed_snapshot_blocks_old_result(self):
        self.record()

        changed = replace(
            self.snapshot,
            mtime_ns=2000,
        )

        self.record(snapshot=changed)

        self.assertIsNone(self.lookup())

    def test_invalid_path_or_snapshot(self):
        self.record()

        with self.assertRaises(ValueError):
            self.lookup(path="video.mp4")

        with self.assertRaises(ValueError):
            self.lookup(path="/storage/../video.mp4")

        with self.assertRaises(ValueError):
            self.lookup(snapshot=None)

    def test_invalid_or_missing_event_references(self):
        self.record()

        values = (None, 0, -1, True, "1")

        for value in values:
            with self.subTest(value=value):

                self.assertIsNone(
                    self.lookup(start_event_id=value)
                )

                self.assertIsNone(
                    self.lookup(outcome_event_id=value)
                )

    def test_invalid_or_missing_received_bytes(self):
        self.record()

        values = (None, -1, True, 12.5, "500")

        for value in values:
            with self.subTest(value=value):

                self.assertIsNone(
                    self.lookup(received_bytes=value)
                )

    def test_empty_file_is_not_reusable(self):
        empty = replace(
            self.snapshot,
            size=0,
        )

        self.record(
            snapshot=empty,
            received_bytes=0,
        )

        self.assertIsNone(
            self.lookup(
                snapshot=empty,
                received_bytes=0,
            )
        )


if __name__ == "__main__":
    unittest.main()