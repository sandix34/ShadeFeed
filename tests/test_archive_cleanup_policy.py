"""Tests for conservative archive cleanup decisions."""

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

from wildlife_station.storage.archive_cleanup_policy import (
    ArchiveCleanupAction,
    ArchiveCleanupState,
    ArchiveCleanupLocation,
    ArchiveCleanupAuthorization,
    assess_archive_cleanup,
)


class ArchiveCleanupPolicyTests(unittest.TestCase):

    def setUp(self):

        self.digest = "a" * 64

        self.source = FileSnapshot(
            1, 10, 100, 1000, 1000
        )

        self.published = FileSnapshot(
            2, 20, 100, 2000, 3000
        )

        self.cleaned = replace(
            self.published, ctime_ns=4000
        )

        self.plan = ArchivePlan(
            operation_id=str(uuid4()),
            source_location_id=1,
            recording_id=str(uuid4()),
            source_volume_id="incoming",
            source_relative_path="recording.mp4",
            source_snapshot=self.source,
            destination_volume_id="archive",
            destination_filename="recording.mp4",
            expected_sha256=self.digest,
            expected_size_bytes=100,
        )

        self.event = ArchiveEvent(
            event_id=3,
            state=ArchiveState.PUBLISHED,
            reason="Verified publication",
            verified_sha256=self.digest,
            snapshot=self.published,
        )

        self.record = ArchiveJournalRecord(
            plan=self.plan,
            event=self.event,
        )

        self.location = ArchiveCleanupLocation(
            location_id=2,
            recording_id=self.plan.recording_id,
            volume_id="archive",
            relative_path="recording.mp4",
            snapshot=self.published,
            active=True,
        )

        self.authorization = ArchiveCleanupAuthorization(
            operation_id=self.plan.operation_id,
            publication_event_id=3,
            location_id=2,
            state=ArchiveCleanupState.AUTHORIZED,
        )

        self.pair = ArchiveEvidence(
            temporary=FileEvidence(
                self.plan.temporary_name,
                EvidenceState.VERIFIED,
                "Verified temporary file",
                self.published,
                self.digest,
                2,
            ),
            final=FileEvidence(
                self.plan.destination_filename,
                EvidenceState.VERIFIED,
                "Verified final file",
                self.published,
                self.digest,
                2,
            ),
        )

        self.removed = ArchiveEvidence(
            temporary=FileEvidence(
                self.plan.temporary_name,
                EvidenceState.MISSING,
                "Temporary link removed",
            ),
            final=replace(
                self.pair.final,
                snapshot=self.cleaned,
                link_count=1,
            ),
        )

    def assess(
        self,
        evidence=None,
        record=None,
        location=None,
        authorization=None,
    ):

        return assess_archive_cleanup(
            self.record if record is None else record,
            self.pair if evidence is None else evidence,
            self.location if location is None else location,
            authorization,
        ).action

    def test_verified_pair_can_be_authorized(self):

        self.assertEqual(
            self.assess(),
            ArchiveCleanupAction.AUTHORIZE,
        )

    def test_authorized_pair_can_be_removed(self):

        self.assertEqual(
            self.assess(authorization=self.authorization),
            ArchiveCleanupAction.REMOVE_TEMPORARY,
        )

    def test_removed_pair_requires_verification(self):

        self.assertEqual(
            self.assess(
                evidence=self.removed,
                authorization=self.authorization,
            ),
            ArchiveCleanupAction.VERIFY_REMOVED,
        )

    def test_completed_cleanup_confirmed(self):

        completed = replace(
            self.authorization,
            state=ArchiveCleanupState.COMPLETE,
            final_snapshot=self.cleaned,
        )

        self.assertEqual(
            self.assess(
                evidence=self.removed,
                location=replace(
                    self.location,
                    snapshot=self.cleaned,
                ),
                authorization=completed,
            ),
            ArchiveCleanupAction.CONFIRM_COMPLETE,
        )

    def test_unchanged_ctime_does_not_prevent_recovery(self):

        evidence = replace(
            self.removed,
            final=replace(
                self.removed.final,
                snapshot=self.published,
            ),
        )

        self.assertEqual(
            self.assess(
                evidence=evidence,
                authorization=self.authorization,
            ),
            ArchiveCleanupAction.VERIFY_REMOVED,
        )

    def test_unauthorized_removal_requires_review(self):

        self.assertEqual(
            self.assess(evidence=self.removed),
            ArchiveCleanupAction.REVIEW,
        )

    def test_missing_final_requires_review(self):

        evidence = replace(
            self.pair,
            final=FileEvidence(
                self.plan.destination_filename,
                EvidenceState.MISSING,
                "Missing final",
            ),
        )

        self.assertEqual(
            self.assess(
                evidence=evidence,
                authorization=self.authorization,
            ),
            ArchiveCleanupAction.REVIEW,
        )

    def test_both_names_missing_require_review(self):

        evidence = replace(
            self.removed,
            final=FileEvidence(
                self.plan.destination_filename,
                EvidenceState.MISSING,
                "Missing final",
            ),
        )

        self.assertEqual(
            self.assess(
                evidence=evidence,
                authorization=self.authorization,
            ),
            ArchiveCleanupAction.REVIEW,
        )

    def test_independent_identical_files_rejected(self):

        evidence = replace(
            self.pair,
            temporary=replace(
                self.pair.temporary,
                snapshot=replace(
                    self.published, inode=99
                ),
                link_count=1,
            ),
            final=replace(
                self.pair.final,
                link_count=1,
            ),
        )

        self.assertEqual(
            self.assess(evidence=evidence),
            ArchiveCleanupAction.REVIEW,
        )

    def test_unexpected_link_count_rejected(self):

        evidence = ArchiveEvidence(
            temporary=replace(
                self.pair.temporary, link_count=3
            ),
            final=replace(
                self.pair.final, link_count=3
            ),
        )

        self.assertEqual(
            self.assess(evidence=evidence),
            ArchiveCleanupAction.REVIEW,
        )

    def test_corrupted_content_rejected(self):

        for state in (
            EvidenceState.HASH_MISMATCH,
            EvidenceState.SIZE_MISMATCH,
        ):

            evidence = replace(
                self.pair,
                final=replace(
                    self.pair.final, state=state
                ),
            )

            self.assertEqual(
                self.assess(evidence=evidence),
                ArchiveCleanupAction.REVIEW,
            )

    def test_unsafe_file_rejected(self):

        evidence = replace(
            self.pair,
            temporary=replace(
                self.pair.temporary,
                state=EvidenceState.UNSAFE,
            ),
        )

        self.assertEqual(
            self.assess(evidence=evidence),
            ArchiveCleanupAction.REVIEW,
        )

    def test_transient_evidence_requires_wait(self):

        for state in (
            EvidenceState.CHANGED,
            EvidenceState.UNAVAILABLE,
        ):

            evidence = replace(
                self.pair,
                final=replace(
                    self.pair.final, state=state
                ),
            )

            self.assertEqual(
                self.assess(evidence=evidence),
                ArchiveCleanupAction.WAIT,
            )

    def test_unexpected_filename_rejected(self):

        evidence = replace(
            self.pair,
            temporary=replace(
                self.pair.temporary,
                name=".unexpected.part",
            ),
        )

        self.assertEqual(
            self.assess(evidence=evidence),
            ArchiveCleanupAction.REVIEW,
        )

    def test_unpublished_operation_rejected(self):

        for state in (
            ArchiveState.PLANNED,
            ArchiveState.STAGED,
            ArchiveState.REVIEW,
        ):

            record = replace(
                self.record,
                event=replace(self.event, state=state),
            )

            self.assertEqual(
                self.assess(record=record),
                ArchiveCleanupAction.REVIEW,
            )

    def test_invalid_publication_digest_rejected(self):

        record = replace(
            self.record,
            event=replace(
                self.event,
                verified_sha256="b" * 64,
            ),
        )

        self.assertEqual(
            self.assess(record=record),
            ArchiveCleanupAction.REVIEW,
        )

    def test_source_inode_must_be_independent(self):

        record = replace(
            self.record,
            plan=replace(
                self.plan,
                source_snapshot=self.published,
            ),
        )

        self.assertEqual(
            self.assess(record=record),
            ArchiveCleanupAction.REVIEW,
        )

    def test_invalid_location_identity_rejected(self):

        for fields in (
            {"active": False},
            {"recording_id": "wrong-recording"},
            {"volume_id": "wrong-volume"},
            {"relative_path": "wrong.mp4"},
            {"location_id": 1},
        ):

            location = replace(
                self.location, **fields
            )

            self.assertEqual(
                self.assess(location=location),
                ArchiveCleanupAction.REVIEW,
            )

    def test_location_snapshot_conflict_rejected(self):

        location = replace(
            self.location,
            snapshot=self.cleaned,
        )

        self.assertEqual(
            self.assess(location=location),
            ArchiveCleanupAction.REVIEW,
        )

    def test_invalid_authorization_identity_rejected(self):

        for fields in (
            {"operation_id": str(uuid4())},
            {"publication_event_id": 999},
            {"location_id": 99},
        ):

            authorization = replace(
                self.authorization, **fields
            )

            self.assertEqual(
                self.assess(authorization=authorization),
                ArchiveCleanupAction.REVIEW,
            )

    def test_premature_completion_proof_rejected(self):

        authorization = replace(
            self.authorization,
            final_snapshot=self.cleaned,
        )

        self.assertEqual(
            self.assess(authorization=authorization),
            ArchiveCleanupAction.REVIEW,
        )

    def test_replaced_final_after_removal_rejected(self):

        evidence = replace(
            self.removed,
            final=replace(
                self.removed.final,
                snapshot=replace(
                    self.cleaned, inode=99
                ),
            ),
        )

        self.assertEqual(
            self.assess(
                evidence=evidence,
                authorization=self.authorization,
            ),
            ArchiveCleanupAction.REVIEW,
        )

    def test_reappearing_temporary_link_rejected(self):

        completed = replace(
            self.authorization,
            state=ArchiveCleanupState.COMPLETE,
            final_snapshot=self.cleaned,
        )

        self.assertEqual(
            self.assess(
                authorization=completed,
                location=replace(
                    self.location,
                    snapshot=self.cleaned,
                ),
            ),
            ArchiveCleanupAction.REVIEW,
        )

    def test_completed_snapshot_conflict_rejected(self):

        completed = replace(
            self.authorization,
            state=ArchiveCleanupState.COMPLETE,
            final_snapshot=self.cleaned,
        )

        self.assertEqual(
            self.assess(
                evidence=self.removed,
                authorization=completed,
            ),
            ArchiveCleanupAction.REVIEW,
        )

    def test_malformed_evidence_rejected(self):

        evidence = replace(
            self.pair,
            temporary=None,
        )

        self.assertEqual(
            self.assess(evidence=evidence),
            ArchiveCleanupAction.REVIEW,
        )

    def test_invalid_expected_size_rejected(self):

        record = replace(
            self.record,
            plan=replace(
                self.plan,
                expected_size_bytes=0,
            ),
        )

        self.assertEqual(
            self.assess(record=record),
            ArchiveCleanupAction.REVIEW,
        )

    def test_identical_source_destination_rejected(self):

        record = replace(
            self.record,
            plan=replace(
                self.plan,
                source_volume_id="archive",
            ),
        )

        self.assertEqual(
            self.assess(record=record),
            ArchiveCleanupAction.REVIEW,
        )


if __name__ == "__main__":
    unittest.main()
