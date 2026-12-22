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

from src.wildlife_station.ingestion.qualification_retry import (
    QualificationRetryGate,
    RetryDecision,
)


class TestQualificationRetryGate(unittest.TestCase):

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
            evidence=TransferEvidence.SUCCESS,
            received_bytes=50000000,
        )

        self.plan = QualificationPlan(
            action=QualificationAction.PROBE,
            reason="Successful transfer with matching size",
        )

        self.gate = QualificationRetryGate(
            retry_seconds=60,
            max_retries=3,
        )

    def record(
        self,
        status=QualificationStatus.RETRY,
        snapshot=None,
        plan=None,
    ):
        snapshot = snapshot or self.snapshot
        plan = plan or self.plan

        result = QualificationResult(
            status=status,
            reason="Simulated qualification result",
            snapshot=snapshot,
        )

        return record_qualification(
            self.connection,
            self.path,
            snapshot,
            self.evidence.evidence,
            self.evidence.received_bytes,
            plan,
            result,
        )

    def evaluate(self, now=0, **overrides):
        arguments = {
            "path": self.path,
            "snapshot": self.snapshot,
            "evidence": self.evidence,
            "plan": self.plan,
            "now": now,
        }

        arguments.update(overrides)

        return self.gate.evaluate(
            self.connection,
            **arguments,
        )

    def test_no_history_allows_qualification(self):
        self.assertEqual(
            self.evaluate(),
            RetryDecision.ALLOW,
        )

    def test_retry_starts_cooldown(self):
        self.record()

        self.assertEqual(
            self.evaluate(0),
            RetryDecision.COOLDOWN,
        )

        self.assertEqual(
            self.evaluate(59.999),
            RetryDecision.COOLDOWN,
        )

        self.assertEqual(
            self.evaluate(60),
            RetryDecision.ALLOW,
        )

    def test_new_retry_starts_new_cooldown(self):
        first_id = self.record()

        self.gate.note_retry(
            self.path,
            first_id,
            now=0,
        )

        self.assertEqual(
            self.evaluate(60),
            RetryDecision.ALLOW,
        )

        self.record()

        self.assertEqual(
            self.evaluate(65),
            RetryDecision.COOLDOWN,
        )

    def test_retry_time_can_start_at_recording(self):
        record_id = self.record()

        self.gate.note_retry(
            self.path,
            record_id,
            now=15,
        )

        self.assertEqual(
            self.evaluate(74),
            RetryDecision.COOLDOWN,
        )

        self.assertEqual(
            self.evaluate(75),
            RetryDecision.ALLOW,
        )

    def test_restart_starts_fresh_cooldown(self):
        self.record()

        self.evaluate(0)

        self.assertEqual(
            self.evaluate(60),
            RetryDecision.ALLOW,
        )

        self.gate = QualificationRetryGate()

        self.assertEqual(
            self.evaluate(100),
            RetryDecision.COOLDOWN,
        )

        self.assertEqual(
            self.evaluate(160),
            RetryDecision.ALLOW,
        )

    def test_three_retries_suspend_qualification(self):
        for _ in range(3):
            self.record()

        self.assertEqual(
            self.evaluate(0),
            RetryDecision.RETRY_LIMIT,
        )

        self.assertEqual(
            self.evaluate(10000),
            RetryDecision.RETRY_LIMIT,
        )

    def test_retry_limit_survives_restart(self):
        for _ in range(3):
            self.record()

        self.gate = QualificationRetryGate()

        self.assertEqual(
            self.evaluate(),
            RetryDecision.RETRY_LIMIT,
        )

    def test_review_blocks_qualification(self):
        self.record(
            status=QualificationStatus.REVIEW
        )

        self.assertEqual(
            self.evaluate(),
            RetryDecision.REVIEW,
        )

    def test_review_survives_restart(self):
        self.record(
            status=QualificationStatus.REVIEW
        )

        self.gate = QualificationRetryGate()

        self.assertEqual(
            self.evaluate(10000),
            RetryDecision.REVIEW,
        )

    def test_changed_snapshot_allows_qualification(self):
        for _ in range(3):
            self.record()

        changed = replace(
            self.snapshot,
            size=self.snapshot.size + 1,
        )

        self.assertEqual(
            self.evaluate(snapshot=changed),
            RetryDecision.ALLOW,
        )

    def test_changed_transfer_evidence_allows_qualification(self):
        self.record(
            status=QualificationStatus.REVIEW
        )

        changed = replace(
            self.evidence,
            evidence=TransferEvidence.FAILED,
        )

        self.assertEqual(
            self.evaluate(evidence=changed),
            RetryDecision.ALLOW,
        )

    def test_changed_plan_allows_qualification(self):
        self.record(
            status=QualificationStatus.REVIEW
        )

        changed = replace(
            self.plan,
            action=QualificationAction.PROBE_AND_DECODE,
        )

        self.assertEqual(
            self.evaluate(plan=changed),
            RetryDecision.ALLOW,
        )

    def test_changed_version_allows_qualification(self):
        self.record(
            status=QualificationStatus.REVIEW
        )

        with self.connection:
            self.connection.execute("""
                UPDATE qualification_results
                SET qualification_version =
                    qualification_version + 1
            """)

        self.assertEqual(
            self.evaluate(),
            RetryDecision.ALLOW,
        )

    def test_success_breaks_retry_sequence(self):
        self.record()
        self.record()

        self.record(
            status=QualificationStatus.METADATA_OK
        )

        self.record()

        self.assertEqual(
            self.evaluate(),
            RetryDecision.COOLDOWN,
        )

    def test_changed_context_breaks_retry_sequence(self):
        self.record()
        self.record()

        changed = replace(
            self.snapshot,
            mtime_ns=2000,
        )

        self.record(snapshot=changed)
        self.record()

        self.assertEqual(
            self.evaluate(),
            RetryDecision.COOLDOWN,
        )

    def test_clock_regression_restarts_cooldown(self):
        self.record()
        self.evaluate(100)

        self.assertEqual(
            self.evaluate(90),
            RetryDecision.COOLDOWN,
        )

        self.assertEqual(
            self.evaluate(149),
            RetryDecision.COOLDOWN,
        )

        self.assertEqual(
            self.evaluate(150),
            RetryDecision.ALLOW,
        )

    def test_missing_file_discards_local_cooldown(self):
        self.record()

        self.evaluate(0)

        self.gate.retain_paths([])

        self.assertEqual(
            self.evaluate(100),
            RetryDecision.COOLDOWN,
        )

    def test_evaluation_performs_no_writes(self):
        self.record()

        before = self.connection.total_changes

        self.evaluate(0)
        self.evaluate(30)
        self.evaluate(60)

        self.assertEqual(
            self.connection.total_changes,
            before,
        )

    def test_invalid_configuration(self):
        for value in (0, -1, True, 2.5, None):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    QualificationRetryGate(
                        max_retries=value
                    )

        for value in (
            0, -1, True, None, float("nan")
        ):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    QualificationRetryGate(
                        retry_seconds=value
                    )

    def test_invalid_observation_time(self):
        for value in (
            -1, True, None, float("inf"), float("nan")
        ):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    self.evaluate(now=value)


if __name__ == "__main__":
    unittest.main()