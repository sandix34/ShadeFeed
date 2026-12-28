"""Tests for conservative archive candidate eligibility."""

import sqlite3
import tempfile
import unittest

from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from wildlife_station.ingestion.file_snapshot import (
    FileChangedError,
    inspect_file,
)

from wildlife_station.ingestion.qualification_policy import (
    TransferEvidence,
)

from wildlife_station.ingestion.qualification_store import (
    QUALIFICATION_VERSION,
)

from wildlife_station.ingestion.transfer_evidence import (
    FileTransferEvidence,
    TransferEvidenceIndex,
)

from wildlife_station.storage.qualification_reader import (
    QualificationObservation,
)

from wildlife_station.storage.archive_eligibility import (
    ArchiveEligibilityState,
    assess_archive_candidate,
    inspect_archive_candidate,
)


MODULE = "wildlife_station.storage.archive_eligibility"


class ArchiveEligibilityTests(unittest.TestCase):

    def setUp(self):

        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)

        self.root = Path(directory.name)

        self.path = self.root / "video.mp4"
        self.path.write_bytes(
            b"ShadeFeed synthetic eligibility data"
        )

        self.snapshot = inspect_file(self.path)

        self.observation = QualificationObservation(
            qualification_id=1,
            path=str(self.path),
            snapshot=self.snapshot,
            transfer_evidence="SUCCESS",
            received_bytes=self.snapshot.size,
            start_event_id=1,
            outcome_event_id=2,
            action="PROBE",
            status="METADATA_OK",
            qualification_version=QUALIFICATION_VERSION,
            created_at="2026-12-28T15:00:00Z",
            result_json="{}",
        )

        self.transfer = FileTransferEvidence(
            evidence=TransferEvidence.SUCCESS,
            received_bytes=self.snapshot.size,
            start_event_id=1,
            outcome_event_id=2,
        )

        self.index = TransferEvidenceIndex(
            incoming_root=self.root,
            caught_up=True,
            entries={self.path: self.transfer},
        )

        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)

        self.db.execute("PRAGMA query_only = ON")

    def with_transfer(self, transfer):

        return replace(
            self.index,
            entries={self.path: transfer},
        )

    def assess(self, observation=None, index=None):

        return assess_archive_candidate(
            self.path,
            self.snapshot,
            self.observation if observation is None else observation,
            self.index if index is None else index,
        )

    def inspect(self):

        return inspect_archive_candidate(
            self.db,
            self.path,
            incoming_root=self.root,
        )

    def test_confirmed_metadata_candidate(self):

        result = self.assess()

        self.assertEqual(
            result.state,
            ArchiveEligibilityState.CANDIDATE,
        )

    def test_confirmed_decode_candidate(self):

        result = self.assess(
            observation=replace(
                self.observation,
                action="PROBE_AND_DECODE",
                status="DECODE_OK",
            ),
        )

        self.assertEqual(
            result.state,
            ArchiveEligibilityState.CANDIDATE,
        )

    def test_uncertain_qualifications_remain_uncertain(self):

        for evidence in (
            "FAILED",
            "UNKNOWN",
            "NO_LOG",
            "AMBIGUOUS",
        ):
            with self.subTest(evidence=evidence):

                result = self.assess(
                    observation=replace(
                        self.observation,
                        transfer_evidence=evidence,
                        action="PROBE_AND_DECODE",
                        status="DECODE_OK",
                    ),
                )

                self.assertEqual(
                    result.state,
                    ArchiveEligibilityState.UNCERTAIN,
                )

    def test_missing_qualification_pending(self):

        result = assess_archive_candidate(
            self.path,
            self.snapshot,
            None,
            self.index,
        )

        self.assertEqual(
            result.state,
            ArchiveEligibilityState.PENDING,
        )

    def test_active_transfer_blocks_candidate(self):

        index = self.with_transfer(
            replace(
                self.transfer,
                evidence=TransferEvidence.IN_PROGRESS,
            ),
        )

        result = self.assess(index=index)

        self.assertEqual(
            result.state,
            ArchiveEligibilityState.PENDING,
        )

    def test_transfer_correlation_lag(self):

        result = self.assess(
            index=replace(
                self.index,
                caught_up=False,
            ),
        )

        self.assertEqual(
            result.state,
            ArchiveEligibilityState.PENDING,
        )

    def test_current_transfer_conflicts(self):

        for evidence in (
            TransferEvidence.FAILED,
            TransferEvidence.UNKNOWN,
            TransferEvidence.NO_LOG,
            TransferEvidence.AMBIGUOUS,
        ):
            with self.subTest(evidence=evidence):

                result = self.assess(
                    index=self.with_transfer(
                        replace(
                            self.transfer,
                            evidence=evidence,
                        ),
                    ),
                )

                self.assertEqual(
                    result.state,
                    ArchiveEligibilityState.CONFLICT,
                )

    def test_current_transfer_size_mismatch(self):

        for size in (
            None,
            True,
            self.snapshot.size - 1,
            self.snapshot.size + 1,
        ):
            with self.subTest(size=size):

                result = self.assess(
                    index=self.with_transfer(
                        replace(
                            self.transfer,
                            received_bytes=size,
                        ),
                    ),
                )

                self.assertEqual(
                    result.state,
                    ArchiveEligibilityState.CONFLICT,
                )

    def test_current_transfer_reference_mismatch(self):

        for transfer in (
            replace(self.transfer, start_event_id=3),
            replace(self.transfer, outcome_event_id=4),
            replace(self.transfer, start_event_id=True),
            replace(self.transfer, outcome_event_id=None),
        ):
            with self.subTest(transfer=transfer):

                result = self.assess(
                    index=self.with_transfer(transfer),
                )

                self.assertEqual(
                    result.state,
                    ArchiveEligibilityState.CONFLICT,
                )

    def test_outdated_qualification_version(self):

        result = self.assess(
            observation=replace(
                self.observation,
                qualification_version=999,
            ),
        )

        self.assertEqual(
            result.state,
            ArchiveEligibilityState.REVIEW,
        )

    def test_stale_qualification_snapshot(self):

        result = self.assess(
            observation=replace(
                self.observation,
                snapshot=replace(
                    self.snapshot,
                    inode=999,
                ),
            ),
        )

        self.assertEqual(
            result.state,
            ArchiveEligibilityState.CONFLICT,
        )

    def test_invalid_qualification_action(self):

        result = self.assess(
            observation=replace(
                self.observation,
                action="WAIT",
            ),
        )

        self.assertEqual(
            result.state,
            ArchiveEligibilityState.CONFLICT,
        )

    def test_review_qualification_preserved(self):

        result = self.assess(
            observation=replace(
                self.observation,
                status="REVIEW",
            ),
        )

        self.assertEqual(
            result.state,
            ArchiveEligibilityState.REVIEW,
        )

    def test_transfer_entry_missing(self):

        result = self.assess(
            index=replace(
                self.index,
                entries={},
            ),
        )

        self.assertEqual(
            result.state,
            ArchiveEligibilityState.CONFLICT,
        )

    def test_invalid_candidate_paths(self):

        for path in (
            Path("relative.mp4"),
            self.root / ".." / "outside.mp4",
            self.root / "nested" / "video.mp4",
            self.root / ".hidden.mp4",
            self.root / "video.txt",
        ):
            with self.subTest(path=path):

                with self.assertRaises(ValueError):

                    assess_archive_candidate(
                        path,
                        self.snapshot,
                        self.observation,
                        self.index,
                    )

    def test_invalid_assessment_inputs(self):

        for snapshot, observation, index in (
            (None, self.observation, self.index),
            (self.snapshot, "invalid", self.index),
            (self.snapshot, self.observation, None),
        ):
            with self.subTest(index=index):

                with self.assertRaises(ValueError):

                    assess_archive_candidate(
                        self.path,
                        snapshot,
                        observation,
                        index,
                    )

    def test_invalid_current_transfer_evidence(self):

        index = self.with_transfer(
            replace(
                self.transfer,
                evidence="INVALID",
            ),
        )

        with self.assertRaises(ValueError):
            self.assess(index=index)

    def test_read_only_inspection_success(self):

        with patch(
            MODULE + ".build_transfer_evidence_index",
            return_value=self.index,
        ):
            with patch(
                MODULE + ".read_latest_qualification",
                return_value=self.observation,
            ):
                result = self.inspect()

        self.assertEqual(
            result.state,
            ArchiveEligibilityState.CANDIDATE,
        )
        self.assertEqual(self.db.total_changes, 0)
        self.assertFalse(self.db.in_transaction)

        self.assertEqual(
            inspect_file(self.path),
            self.snapshot,
        )

    def test_read_only_connection_required(self):

        self.db.execute("PRAGMA query_only = OFF")

        with self.assertRaises(ValueError):
            self.inspect()

    def test_active_transaction_rejected(self):

        self.db.execute("BEGIN")

        try:
            with self.assertRaises(ValueError):
                self.inspect()
        finally:
            self.db.rollback()

    def test_missing_source_unavailable(self):

        self.path.unlink()

        result = self.inspect()

        self.assertEqual(
            result.state,
            ArchiveEligibilityState.UNAVAILABLE,
        )

    def test_symbolic_link_source_rejected(self):

        held = self.root / "held.mp4"

        self.path.rename(held)
        self.path.symlink_to(held)

        result = self.inspect()

        self.assertEqual(
            result.state,
            ArchiveEligibilityState.REVIEW,
        )

    def test_nonregular_source_rejected(self):

        self.path.unlink()
        self.path.mkdir()

        result = self.inspect()

        self.assertEqual(
            result.state,
            ArchiveEligibilityState.REVIEW,
        )

    def test_file_changes_during_inspection(self):

        calls = 0

        def read_qualification(connection, path):

            nonlocal calls
            calls += 1

            if calls == 2:

                with self.path.open("ab") as file:
                    file.write(b"x")

            return self.observation

        with patch(
            MODULE + ".build_transfer_evidence_index",
            return_value=self.index,
        ):
            with patch(
                MODULE + ".read_latest_qualification",
                side_effect=read_qualification,
            ):
                result = self.inspect()

        self.assertEqual(
            result.state,
            ArchiveEligibilityState.CHANGED,
        )

    def test_qualification_changes_during_inspection(self):

        changed = replace(
            self.observation,
            qualification_id=2,
            status="REVIEW",
        )

        with patch(
            MODULE + ".build_transfer_evidence_index",
            return_value=self.index,
        ):
            with patch(
                MODULE + ".read_latest_qualification",
                side_effect=[
                    self.observation,
                    changed,
                ],
            ):
                result = self.inspect()

        self.assertEqual(
            result.state,
            ArchiveEligibilityState.CHANGED,
        )

    def test_transfer_index_changes_during_inspection(self):

        changed_index = self.with_transfer(
            replace(
                self.transfer,
                evidence=TransferEvidence.IN_PROGRESS,
            ),
        )

        with patch(
            MODULE + ".build_transfer_evidence_index",
            side_effect=[
                self.index,
                changed_index,
            ],
        ):
            with patch(
                MODULE + ".read_latest_qualification",
                return_value=self.observation,
            ):
                result = self.inspect()

        self.assertEqual(
            result.state,
            ArchiveEligibilityState.CHANGED,
        )

    def test_database_read_failure(self):

        with patch(
            MODULE + ".build_transfer_evidence_index",
            side_effect=sqlite3.OperationalError(
                "Simulated database error"
            ),
        ):
            result = self.inspect()

        self.assertEqual(
            result.state,
            ArchiveEligibilityState.UNAVAILABLE,
        )

    def test_snapshot_inspection_detects_change(self):

        with patch(
            MODULE + ".inspect_file",
            side_effect=FileChangedError(
                "Simulated file change"
            ),
        ):
            result = self.inspect()

        self.assertEqual(
            result.state,
            ArchiveEligibilityState.CHANGED,
        )


if __name__ == "__main__":
    unittest.main()