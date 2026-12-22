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

from src.wildlife_station.ingestion.transfer_evidence import (
    FileTransferEvidence,
)

from src.wildlife_station.ingestion.qualification_policy import (
    TransferEvidence,
    QualificationAction,
    QualificationPlan,
)

from src.wildlife_station.ingestion.qualification_runner import (
    QualificationStatus,
    QualificationResult,
)

from src.wildlife_station.ingestion.qualification_store import (
    initialize_qualification_store,
    record_qualification,
)

from src.wildlife_station.ingestion.qualification_recovery import (
    is_recovery_candidate,
    find_recovered_qualification,
)


class TestQualificationRecovery(unittest.TestCase):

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

        self.evidence = FileTransferEvidence(
            evidence=TransferEvidence.NO_LOG,
        )

        self.plan = QualificationPlan(
            action=QualificationAction.PROBE_AND_DECODE,
            reason="Transfer evidence: NO_LOG",
        )

    def create_start_event(self):
        with self.connection:
            source_id = self.connection.execute("""
                INSERT INTO log_sources (
                    device, inode, generation, path
                )
                VALUES (?, ?, ?, ?)
            """, (
                1, 2, 0, "/var/log/vsftpd.log"
            )).lastrowid

            return self.connection.execute("""
                INSERT INTO log_events (
                    source_id, byte_offset,
                    raw_line, event_type
                )
                VALUES (?, ?, ?, ?)
            """, (
                source_id, 0, "STOR", "STOR"
            )).lastrowid

    def record(
        self,
        status=QualificationStatus.DECODE_OK,
        snapshot=None,
        evidence=None,
        plan=None,
    ):
        snapshot = snapshot or self.snapshot
        evidence = evidence or self.evidence
        plan = plan or self.plan

        result = QualificationResult(
            status=status,
            reason="Simulated recovery qualification",
            snapshot=snapshot,
        )

        return record_qualification(
            self.connection,
            self.path,
            snapshot,
            evidence.evidence,
            evidence.received_bytes,
            plan,
            result,
            start_event_id=evidence.start_event_id,
            outcome_event_id=evidence.outcome_event_id,
        )

    def lookup(self, **overrides):
        arguments = {
            "path": self.path,
            "snapshot": self.snapshot,
            "evidence": self.evidence,
            "plan": self.plan,
        }

        arguments.update(overrides)

        return find_recovered_qualification(
            self.connection,
            **arguments,
        )

    def test_no_previous_recovery(self):
        self.assertIsNone(self.lookup())

    def test_no_log_recovery_is_reusable(self):
        record_id = self.record()

        cached = self.lookup()

        self.assertIsNotNone(cached)
        self.assertEqual(cached.record_id, record_id)

        self.assertEqual(
            cached.status,
            QualificationStatus.DECODE_OK,
        )

        state = self.connection.execute("""
            SELECT transfer_evidence
            FROM qualification_results
            WHERE id = ?
        """, (record_id,)).fetchone()[0]

        self.assertEqual(state, "NO_LOG")

    def test_unknown_recovery_is_reusable(self):
        start_id = self.create_start_event()

        evidence = FileTransferEvidence(
            evidence=TransferEvidence.UNKNOWN,
            start_event_id=start_id,
        )

        plan = replace(
            self.plan,
            reason="Transfer evidence: UNKNOWN",
        )

        record_id = self.record(
            evidence=evidence,
            plan=plan,
        )

        cached = self.lookup(
            evidence=evidence,
            plan=plan,
        )

        self.assertIsNotNone(cached)
        self.assertEqual(cached.record_id, record_id)

    def test_only_supported_recovery_candidates(self):
        for state in TransferEvidence:
            with self.subTest(state=state):

                evidence = FileTransferEvidence(
                    evidence=state
                )

                self.assertEqual(
                    is_recovery_candidate(evidence),
                    state in (
                        TransferEvidence.NO_LOG,
                        TransferEvidence.UNKNOWN,
                    ),
                )

    def test_active_transfer_is_not_reusable(self):
        evidence = FileTransferEvidence(
            evidence=TransferEvidence.IN_PROGRESS,
        )

        self.record(evidence=evidence)

        self.assertIsNone(
            self.lookup(evidence=evidence)
        )

    def test_metadata_only_is_not_reusable(self):
        self.record(
            status=QualificationStatus.METADATA_OK
        )

        self.assertIsNone(self.lookup())

    def test_latest_review_blocks_old_recovery(self):
        self.record()

        self.record(
            status=QualificationStatus.REVIEW
        )

        self.assertIsNone(self.lookup())

    def test_changed_snapshot_invalidates_recovery(self):
        self.record()

        changed = replace(
            self.snapshot,
            mtime_ns=2000,
        )

        self.assertIsNone(
            self.lookup(snapshot=changed)
        )

    def test_changed_transfer_evidence(self):
        self.record()

        changed = FileTransferEvidence(
            evidence=TransferEvidence.SUCCESS,
            received_bytes=50000000,
        )

        self.assertIsNone(
            self.lookup(evidence=changed)
        )

    def test_changed_plan_reason(self):
        self.record()

        changed = replace(
            self.plan,
            reason="Different recovery policy",
        )

        self.assertIsNone(
            self.lookup(plan=changed)
        )

    def test_probe_action_cannot_reuse_recovery(self):
        self.record()

        changed = replace(
            self.plan,
            action=QualificationAction.PROBE,
        )

        self.assertIsNone(
            self.lookup(plan=changed)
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

    def test_inconsistent_no_log_evidence(self):
        start_id = self.create_start_event()

        evidence = FileTransferEvidence(
            evidence=TransferEvidence.NO_LOG,
            start_event_id=start_id,
        )

        self.record(evidence=evidence)

        self.assertIsNone(
            self.lookup(evidence=evidence)
        )

    def test_unknown_without_start_is_not_reusable(self):
        evidence = FileTransferEvidence(
            evidence=TransferEvidence.UNKNOWN,
        )

        self.record(evidence=evidence)

        self.assertIsNone(
            self.lookup(evidence=evidence)
        )

    def test_empty_file_is_not_reusable(self):
        empty = replace(
            self.snapshot,
            size=0,
        )

        self.record(snapshot=empty)

        self.assertIsNone(
            self.lookup(snapshot=empty)
        )

    def test_lookup_performs_no_writes(self):
        self.record()

        before = self.connection.total_changes

        self.lookup()
        self.lookup()

        self.assertEqual(
            self.connection.total_changes,
            before,
        )

    def test_invalid_path_or_snapshot(self):
        with self.assertRaises(ValueError):
            self.lookup(path="video.mp4")

        with self.assertRaises(ValueError):
            self.lookup(path="/storage/../video.mp4")

        with self.assertRaises(ValueError):
            self.lookup(snapshot=None)


if __name__ == "__main__":
    unittest.main()