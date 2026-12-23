"""Unit tests for media qualification decisions."""

import unittest

from src.wildlife_station.ingestion.file_snapshot import (
    FileSnapshot,
)

from src.wildlife_station.ingestion.file_size_check import (
    SizeStatus,
)

from src.wildlife_station.ingestion.qualification_policy import (
    TransferEvidence,
    QualificationAction,
    plan_qualification,
)


class TestQualificationPolicy(unittest.TestCase):

    def setUp(self):
        self.snapshot = FileSnapshot(
            device=1,
            inode=100,
            size=50000000,
            mtime_ns=1000,
            ctime_ns=1000,
        )

    def plan(self, **overrides):
        parameters = {
            "transfer_evidence": TransferEvidence.SUCCESS,
            "snapshot": self.snapshot,
            "size_status": SizeStatus.MATCH,
            "ready_for_inspection": True,
            "sample_selected": False,
        }

        parameters.update(overrides)

        return plan_qualification(**parameters)

    def test_successful_transfer(self):
        result = self.plan()

        self.assertEqual(
            result.action,
            QualificationAction.PROBE,
        )

    def test_selected_sample(self):
        result = self.plan(sample_selected=True)

        self.assertEqual(
            result.action,
            QualificationAction.PROBE_AND_DECODE,
        )

    def test_size_mismatch(self):
        result = self.plan(
            size_status=SizeStatus.MISMATCH,
        )

        self.assertEqual(
            result.action,
            QualificationAction.PROBE_AND_DECODE,
        )

    def test_unknown_size(self):
        for status in (None, SizeStatus.UNKNOWN):
            with self.subTest(status=status):

                result = self.plan(size_status=status)

                self.assertEqual(
                    result.action,
                    QualificationAction.PROBE_AND_DECODE,
                )

    def test_suspect_transfer_evidence(self):
        states = (
            TransferEvidence.FAILED,
            TransferEvidence.UNKNOWN,
            TransferEvidence.NO_LOG,
            TransferEvidence.AMBIGUOUS,
        )

        for state in states:
            with self.subTest(state=state):

                result = self.plan(
                    transfer_evidence=state,
                )

                self.assertEqual(
                    result.action,
                    QualificationAction.PROBE_AND_DECODE,
                )

    def test_transfer_in_progress(self):
        result = self.plan(
            transfer_evidence=TransferEvidence.IN_PROGRESS,
            ready_for_inspection=True,
        )

        self.assertEqual(
            result.action,
            QualificationAction.WAIT,
        )

    def test_default_inspection_not_ready(self):
        result = plan_qualification(
            TransferEvidence.SUCCESS,
            self.snapshot,
            SizeStatus.MATCH,
        )

        self.assertEqual(
            result.action,
            QualificationAction.WAIT,
        )

    def test_sampling_cannot_override_clearance(self):
        result = self.plan(
            ready_for_inspection=False,
            sample_selected=True,
        )

        self.assertEqual(
            result.action,
            QualificationAction.WAIT,
        )

    def test_missing_file(self):
        result = self.plan(snapshot=None)

        self.assertEqual(
            result.action,
            QualificationAction.REVIEW,
        )

    def test_empty_file(self):
        snapshot = FileSnapshot(
            device=1,
            inode=101,
            size=0,
            mtime_ns=1000,
            ctime_ns=1000,
        )

        result = self.plan(snapshot=snapshot)

        self.assertEqual(
            result.action,
            QualificationAction.REVIEW,
        )

    def test_active_transfer_without_file(self):
        result = self.plan(
            transfer_evidence=TransferEvidence.IN_PROGRESS,
            snapshot=None,
        )

        self.assertEqual(
            result.action,
            QualificationAction.WAIT,
        )

    def test_invalid_transfer_evidence(self):
        with self.assertRaises(ValueError):
            self.plan(transfer_evidence="INVALID")

    def test_invalid_size_status(self):
        with self.assertRaises(ValueError):
            self.plan(size_status="INVALID")

    def test_string_statuses(self):
        result = self.plan(
            transfer_evidence="SUCCESS",
            size_status="MATCH",
        )

        self.assertEqual(
            result.action,
            QualificationAction.PROBE,
        )


if __name__ == "__main__":
    unittest.main()