"""Tests for conservative archive reconciliation decisions."""

import unittest

from dataclasses import replace
from uuid import uuid4

from wildlife_station.ingestion.file_snapshot import FileSnapshot

from wildlife_station.storage.archive_journal import (
    ArchivePlan,
    ArchiveEvent,
    ArchiveJournalRecord,
    ArchiveState,
)

from wildlife_station.storage.archive_evidence import (
    ArchiveEvidence,
    FileEvidence,
    EvidenceState,
)

from wildlife_station.storage.archive_reconciliation import (
    ReconciliationAction,
    assess_archive_reconciliation,
)


class ArchiveReconciliationTests(unittest.TestCase):

    def setUp(self):

        self.digest = "a" * 64

        self.source_snapshot = FileSnapshot(
            1, 10, 100, 1000, 1000
        )

        self.staged_snapshot = FileSnapshot(
            2, 20, 100, 2000, 2000
        )

        self.published_snapshot = FileSnapshot(
            2, 20, 100, 2000, 3000
        )

        self.plan = ArchivePlan(
            operation_id=str(uuid4()),
            source_location_id=1,
            recording_id="recording-1",
            source_volume_id="incoming",
            source_relative_path="original.mp4",
            source_snapshot=self.source_snapshot,
            destination_volume_id="archive",
            destination_filename="video.mp4",
            expected_sha256=self.digest,
            expected_size_bytes=100,
        )

        self.planned = ArchiveJournalRecord(
            plan=self.plan,
            event=ArchiveEvent(
                event_id=1,
                state=ArchiveState.PLANNED,
                reason="Operation planned",
                verified_sha256=None,
                snapshot=None,
            ),
        )

        self.staged = ArchiveJournalRecord(
            plan=self.plan,
            event=ArchiveEvent(
                event_id=2,
                state=ArchiveState.STAGED,
                reason="Staging verified",
                verified_sha256=self.digest,
                snapshot=self.staged_snapshot,
            ),
        )

        self.published = ArchiveJournalRecord(
            plan=self.plan,
            event=ArchiveEvent(
                event_id=3,
                state=ArchiveState.PUBLISHED,
                reason="Publication verified",
                verified_sha256=self.digest,
                snapshot=self.published_snapshot,
            ),
        )

        self.review = ArchiveJournalRecord(
            plan=self.plan,
            event=ArchiveEvent(
                event_id=4,
                state=ArchiveState.REVIEW,
                reason="Operator review required",
                verified_sha256=None,
                snapshot=None,
            ),
        )

    def observation(
        self,
        *,
        final=False,
        state=EvidenceState.MISSING,
        snapshot=None,
        links=1,
    ):

        name = (
            self.plan.destination_filename
            if final
            else self.plan.temporary_name
        )

        if state == EvidenceState.VERIFIED:
            return FileEvidence(
                name=name,
                state=state,
                reason="Test verified evidence",
                snapshot=snapshot or self.staged_snapshot,
                sha256=self.digest,
                link_count=links,
            )

        return FileEvidence(
            name=name,
            state=state,
            reason="Test observation",
        )

    def files(self, temporary=None, final=None):

        return ArchiveEvidence(
            temporary=temporary or self.observation(),
            final=final or self.observation(final=True),
        )

    def verified_temporary(
        self, snapshot=None, links=1
    ):
        return self.observation(
            state=EvidenceState.VERIFIED,
            snapshot=snapshot,
            links=links,
        )

    def pair(self, snapshot=None, links=2):

        snapshot = snapshot or self.published_snapshot

        return self.files(
            temporary=self.verified_temporary(
                snapshot, links
            ),
            final=self.observation(
                final=True,
                state=EvidenceState.VERIFIED,
                snapshot=snapshot,
                links=links,
            ),
        )

    def assert_action(self, record, evidence, expected):

        result = assess_archive_reconciliation(
            record, evidence
        )

        self.assertEqual(result.action, expected)
        self.assertEqual(
            result.operation_id,
            record.plan.operation_id,
        )
        self.assertEqual(
            result.event_id,
            record.event.event_id,
        )
        self.assertTrue(result.reason)

    def test_planned_empty(self):
        self.assert_action(
            self.planned,
            self.files(),
            ReconciliationAction.START_STAGING,
        )

    def test_planned_verified_staging(self):
        self.assert_action(
            self.planned,
            self.files(
                temporary=self.verified_temporary()
            ),
            ReconciliationAction.VERIFY_STAGED,
        )

    def test_planned_unexpected_final(self):
        self.assert_action(
            self.planned,
            self.files(
                final=self.observation(
                    final=True,
                    state=EvidenceState.VERIFIED,
                )
            ),
            ReconciliationAction.REVIEW,
        )

    def test_planned_unexpected_pair(self):
        self.assert_action(
            self.planned,
            self.pair(),
            ReconciliationAction.REVIEW,
        )

    def test_planned_extra_links(self):
        self.assert_action(
            self.planned,
            self.files(
                temporary=self.verified_temporary(
                    links=2
                )
            ),
            ReconciliationAction.REVIEW,
        )

    def test_staged_expected_temporary(self):
        self.assert_action(
            self.staged,
            self.files(
                temporary=self.verified_temporary()
            ),
            ReconciliationAction.RESUME_PUBLICATION,
        )

    def test_staged_missing_temporary(self):

        for evidence in (
            self.files(),
            self.files(
                final=self.observation(
                    final=True,
                    state=EvidenceState.VERIFIED,
                )
            ),
        ):
            with self.subTest(evidence=evidence):
                self.assert_action(
                    self.staged,
                    evidence,
                    ReconciliationAction.REVIEW,
                )

    def test_staged_changed_snapshot(self):

        for snapshot in (
            FileSnapshot(2, 21, 100, 2000, 2000),
            FileSnapshot(2, 20, 100, 2000, 3000),
            FileSnapshot(2, 20, 100, 2100, 2000),
        ):
            with self.subTest(snapshot=snapshot):
                self.assert_action(
                    self.staged,
                    self.files(
                        temporary=self.verified_temporary(
                            snapshot
                        )
                    ),
                    ReconciliationAction.REVIEW,
                )

    def test_staged_extra_links(self):
        self.assert_action(
            self.staged,
            self.files(
                temporary=self.verified_temporary(
                    links=2
                )
            ),
            ReconciliationAction.REVIEW,
        )

    def test_staged_published_pair(self):
        self.assert_action(
            self.staged,
            self.pair(),
            ReconciliationAction.VERIFY_PUBLISHED,
        )

    def test_staged_different_published_inode(self):
        snapshot = FileSnapshot(
            2, 99, 100, 2000, 3000
        )

        self.assert_action(
            self.staged,
            self.pair(snapshot),
            ReconciliationAction.REVIEW,
        )

    def test_staged_independent_copies(self):
        evidence = self.files(
            temporary=self.verified_temporary(),
            final=self.observation(
                final=True,
                state=EvidenceState.VERIFIED,
                snapshot=FileSnapshot(
                    2, 99, 100, 2000, 2000
                ),
            ),
        )

        self.assert_action(
            self.staged,
            evidence,
            ReconciliationAction.REVIEW,
        )

    def test_staged_extra_publication_links(self):
        self.assert_action(
            self.staged,
            self.pair(links=3),
            ReconciliationAction.REVIEW,
        )

    def test_published_expected_pair(self):
        self.assert_action(
            self.published,
            self.pair(),
            ReconciliationAction.CONFIRM_PUBLISHED,
        )

    def test_published_changed_snapshot(self):
        changed = FileSnapshot(
            2, 20, 100, 2000, 4000
        )

        self.assert_action(
            self.published,
            self.pair(changed),
            ReconciliationAction.REVIEW,
        )

    def test_published_missing_files(self):

        for evidence in (
            self.files(),
            self.files(
                temporary=self.verified_temporary()
            ),
            self.files(
                final=self.observation(
                    final=True,
                    state=EvidenceState.VERIFIED,
                )
            ),
        ):
            with self.subTest(evidence=evidence):
                self.assert_action(
                    self.published,
                    evidence,
                    ReconciliationAction.REVIEW,
                )

    def test_published_independent_copies(self):
        evidence = self.files(
            temporary=self.verified_temporary(),
            final=self.observation(
                final=True,
                state=EvidenceState.VERIFIED,
                snapshot=FileSnapshot(
                    2, 99, 100, 2000, 3000
                ),
            ),
        )

        self.assert_action(
            self.published,
            evidence,
            ReconciliationAction.REVIEW,
        )

    def test_published_extra_links(self):
        self.assert_action(
            self.published,
            self.pair(links=3),
            ReconciliationAction.REVIEW,
        )

    def test_review_holds_all_operations(self):

        for evidence in (
            self.files(),
            self.pair(),
            self.files(
                temporary=self.observation(
                    state=EvidenceState.HASH_MISMATCH
                )
            ),
        ):
            with self.subTest(evidence=evidence):
                self.assert_action(
                    self.review,
                    evidence,
                    ReconciliationAction.HOLD_REVIEW,
                )

    def test_unsafe_file_requires_review(self):

        for record in (
            self.planned,
            self.staged,
            self.published,
        ):
            with self.subTest(record=record):
                self.assert_action(
                    record,
                    self.files(
                        temporary=self.observation(
                            state=EvidenceState.UNSAFE
                        )
                    ),
                    ReconciliationAction.REVIEW,
                )

    def test_size_mismatch_requires_review(self):

        for record in (
            self.planned,
            self.staged,
            self.published,
        ):
            with self.subTest(record=record):
                self.assert_action(
                    record,
                    self.files(
                        temporary=self.observation(
                            state=EvidenceState.SIZE_MISMATCH
                        )
                    ),
                    ReconciliationAction.REVIEW,
                )

    def test_planned_partial_requires_prefix_verification(self):

        partial = replace(
            self.observation(state=EvidenceState.SIZE_MISMATCH),
            snapshot=replace(self.staged_snapshot, size=50),
            link_count=1,
        )

        self.assert_action(
            self.planned,
            self.files(temporary=partial),
            ReconciliationAction.VERIFY_PARTIAL_STAGING,
        )

    def test_unsafe_partial_metadata_requires_review(self):

        partial = replace(
            self.observation(state=EvidenceState.SIZE_MISMATCH),
            snapshot=replace(self.staged_snapshot, size=50),
            link_count=1,
        )

        for item in (
            replace(partial, link_count=2),
            replace(partial, sha256=self.digest),
            replace(partial, snapshot=replace(partial.snapshot, size=101)),
            replace(partial, snapshot=replace(partial.snapshot, inode=0)),
        ):
            with self.subTest(evidence=item):
                self.assert_action(
                    self.planned,
                    self.files(temporary=item),
                    ReconciliationAction.REVIEW,
                )

    def test_partial_with_recorded_staging_requires_review(self):

        partial = replace(
            self.observation(state=EvidenceState.SIZE_MISMATCH),
            snapshot=replace(self.staged_snapshot, size=50),
            link_count=1,
        )

        for record in (self.staged, self.published):
            with self.subTest(record=record):
                self.assert_action(
                    record,
                    self.files(temporary=partial),
                    ReconciliationAction.REVIEW,
                )

    def test_hash_mismatch_requires_review(self):

        for record in (
            self.planned,
            self.staged,
            self.published,
        ):
            with self.subTest(record=record):
                self.assert_action(
                    record,
                    self.files(
                        final=self.observation(
                            final=True,
                            state=EvidenceState.HASH_MISMATCH,
                        )
                    ),
                    ReconciliationAction.REVIEW,
                )

    def test_unavailable_evidence_waits(self):

        for record in (
            self.planned,
            self.staged,
            self.published,
        ):
            with self.subTest(record=record):
                self.assert_action(
                    record,
                    self.files(
                        temporary=self.observation(
                            state=EvidenceState.UNAVAILABLE
                        )
                    ),
                    ReconciliationAction.WAIT,
                )

    def test_changed_evidence_waits(self):
        self.assert_action(
            self.staged,
            self.files(
                temporary=self.observation(
                    state=EvidenceState.CHANGED
                )
            ),
            ReconciliationAction.WAIT,
        )

    def test_confirmed_fault_has_priority(self):

        for state in (
            EvidenceState.UNSAFE,
            EvidenceState.SIZE_MISMATCH,
            EvidenceState.HASH_MISMATCH,
        ):
            with self.subTest(state=state):
                evidence = self.files(
                    temporary=self.observation(
                        state=state
                    ),
                    final=self.observation(
                        final=True,
                        state=EvidenceState.UNAVAILABLE,
                    ),
                )

                self.assert_action(
                    self.staged,
                    evidence,
                    ReconciliationAction.REVIEW,
                )

    def test_wrong_evidence_names(self):
        evidence = self.files(
            temporary=replace(
                self.observation(),
                name="wrong.part",
            ),
        )

        self.assert_action(
            self.planned,
            evidence,
            ReconciliationAction.REVIEW,
        )

    def test_invalid_persistent_proof(self):

        for record in (self.staged, self.published):

            for event in (
                replace(
                    record.event,
                    verified_sha256="b" * 64,
                ),
                replace(
                    record.event,
                    snapshot=None,
                ),
                replace(
                    record.event,
                    snapshot=FileSnapshot(
                        2, 20, 99, 2000, 2000
                    ),
                ),
            ):
                with self.subTest(event=event):

                    invalid = replace(
                        record, event=event
                    )

                    self.assert_action(
                        invalid,
                        self.pair(),
                        ReconciliationAction.REVIEW,
                    )

    def test_unexpected_planned_proof(self):
        invalid = replace(
            self.planned,
            event=replace(
                self.planned.event,
                verified_sha256=self.digest,
                snapshot=self.staged_snapshot,
            ),
        )

        self.assert_action(
            invalid,
            self.files(),
            ReconciliationAction.REVIEW,
        )

    def test_inconsistent_verified_evidence(self):
        verified = self.verified_temporary()

        for observation in (
            replace(verified, sha256="b" * 64),
            replace(verified, snapshot=None),
            replace(verified, link_count=0),
            replace(verified, link_count=True),
            replace(
                verified,
                snapshot=FileSnapshot(
                    2, 20, 99, 2000, 2000
                ),
            ),
        ):
            with self.subTest(observation=observation):
                self.assert_action(
                    self.planned,
                    self.files(temporary=observation),
                    ReconciliationAction.REVIEW,
                )

    def test_missing_evidence_with_unexpected_proof(self):
        invalid = replace(
            self.observation(),
            snapshot=self.staged_snapshot,
        )

        self.assert_action(
            self.planned,
            self.files(temporary=invalid),
            ReconciliationAction.REVIEW,
        )

    def test_invalid_input_types(self):

        with self.assertRaises(ValueError):
            assess_archive_reconciliation(
                None, self.files()
            )

        with self.assertRaises(ValueError):
            assess_archive_reconciliation(
                self.planned, None
            )

    def test_invalid_plan_identity(self):

        for plan in (
            replace(
                self.plan,
                operation_id="invalid",
            ),
            replace(
                self.plan,
                expected_sha256="invalid",
            ),
            replace(
                self.plan,
                expected_size_bytes=0,
            ),
            replace(
                self.plan,
                destination_filename="../video.mp4",
            ),
        ):
            with self.subTest(plan=plan):

                invalid = replace(
                    self.planned, plan=plan
                )

                with self.assertRaises(ValueError):
                    assess_archive_reconciliation(
                        invalid, self.files()
                    )

    def test_invalid_journal_event(self):

        for event in (
            replace(
                self.planned.event,
                event_id=0,
            ),
            replace(
                self.planned.event,
                state="INVALID",
            ),
        ):
            with self.subTest(event=event):

                invalid = replace(
                    self.planned, event=event
                )

                with self.assertRaises(ValueError):
                    assess_archive_reconciliation(
                        invalid, self.files()
                    )

    def test_invalid_file_observation(self):
        evidence = ArchiveEvidence(
            temporary=None,
            final=self.observation(final=True),
        )

        with self.assertRaises(ValueError):
            assess_archive_reconciliation(
                self.planned, evidence
            )

    def test_decision_identifies_original_event(self):

        result = assess_archive_reconciliation(
            self.staged,
            self.pair(),
        )

        self.assertEqual(
            result.operation_id,
            self.plan.operation_id,
        )

        self.assertEqual(
            result.event_id,
            self.staged.event.event_id,
        )

        self.assertEqual(
            result.action,
            ReconciliationAction.VERIFY_PUBLISHED,
        )

        self.assertEqual(
            self.staged.event.state,
            ArchiveState.STAGED,
        )


if __name__ == "__main__":
    unittest.main()