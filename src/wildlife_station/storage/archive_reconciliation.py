"""Conservative decision policy for interrupted archive operations."""

import re

from dataclasses import dataclass
from enum import Enum
from uuid import UUID

from ..ingestion.file_snapshot import FileSnapshot

from .archive_journal import (
    ArchivePlan,
    ArchiveEvent,
    ArchiveJournalRecord,
    ArchiveState,
)

from .archive_evidence import (
    ArchiveEvidence,
    FileEvidence,
    EvidenceState,
)

from .archive_publication import (
    _validate_final_name,
    _same_content_snapshot,
)


class ReconciliationAction(str, Enum):

    START_STAGING = "START_STAGING"
    VERIFY_PARTIAL_STAGING = "VERIFY_PARTIAL_STAGING"
    VERIFY_STAGED = "VERIFY_STAGED"
    RESUME_PUBLICATION = "RESUME_PUBLICATION"
    VERIFY_PUBLISHED = "VERIFY_PUBLISHED"
    CONFIRM_PUBLISHED = "CONFIRM_PUBLISHED"
    CONFIRM_CLEANED = "CONFIRM_CLEANED"
    WAIT = "WAIT"
    REVIEW = "REVIEW"
    HOLD_REVIEW = "HOLD_REVIEW"


@dataclass(frozen=True)
class ReconciliationDecision:

    operation_id: str
    event_id: int
    action: ReconciliationAction
    reason: str


def _valid_proof(plan, digest, snapshot):
    """Check that physical evidence matches expected content."""

    if (
        digest != plan.expected_sha256
        or not isinstance(snapshot, FileSnapshot)
    ):
        return False

    fields = (
        snapshot.device,
        snapshot.inode,
        snapshot.size,
        snapshot.mtime_ns,
        snapshot.ctime_ns,
    )

    return (
        all(type(value) is int for value in fields)
        and snapshot.device >= 0
        and snapshot.inode > 0
        and snapshot.size == plan.expected_size_bytes
    )


def _valid_file_evidence(plan, evidence):
    """Require complete evidence for verified archive files."""

    if evidence.state == EvidenceState.MISSING:
        return (
            evidence.snapshot is None
            and evidence.sha256 is None
            and evidence.link_count is None
        )

    if evidence.state != EvidenceState.VERIFIED:
        return True

    return (
        _valid_proof(
            plan,
            evidence.sha256,
            evidence.snapshot,
        )
        and type(evidence.link_count) is int
        and evidence.link_count > 0
    )


def assess_archive_reconciliation(record, evidence):
    """Return a recommendation without changing files or SQLite."""

    if not isinstance(record, ArchiveJournalRecord):
        raise ValueError("Archive journal record required")

    if not isinstance(evidence, ArchiveEvidence):
        raise ValueError("Physical archive evidence required")

    plan = record.plan
    event = record.event

    if not isinstance(plan, ArchivePlan):
        raise ValueError("Invalid archive plan")

    if not isinstance(event, ArchiveEvent):
        raise ValueError("Invalid archive journal event")

    if (
        not isinstance(plan.operation_id, str)
        or str(UUID(plan.operation_id)) != plan.operation_id
        or type(event.event_id) is not int
        or event.event_id <= 0
        or not isinstance(event.state, ArchiveState)
    ):
        raise ValueError("Invalid archive journal identity")

    _validate_final_name(plan.destination_filename)

    if (
        not isinstance(plan.expected_sha256, str)
        or re.fullmatch(
            r"[0-9a-f]{64}",
            plan.expected_sha256,
        ) is None
        or type(plan.expected_size_bytes) is not int
        or plan.expected_size_bytes <= 0
    ):
        raise ValueError("Invalid expected content identity")

    temporary = evidence.temporary
    final = evidence.final

    def decision(action, reason):
        return ReconciliationDecision(
            operation_id=plan.operation_id,
            event_id=event.event_id,
            action=action,
            reason=reason,
        )

    if event.state == ArchiveState.REVIEW:
        return decision(
            ReconciliationAction.HOLD_REVIEW,
            "Operation already suspended for review",
        )

    for observation in (temporary, final):

        if (
            not isinstance(observation, FileEvidence)
            or not isinstance(
                observation.state,
                EvidenceState,
            )
        ):
            raise ValueError("Invalid physical file evidence")

    if (
        temporary.name != plan.temporary_name
        or final.name != plan.destination_filename
    ):
        return decision(
            ReconciliationAction.REVIEW,
            "Physical evidence names differ from archive plan",
        )

    if event.state == ArchiveState.PLANNED:

        if (
            event.snapshot is not None
            or event.verified_sha256 is not None
        ):
            return decision(
                ReconciliationAction.REVIEW,
                "Unexpected proof in planned operation",
            )

    else:
        if not _valid_proof(
            plan,
            event.verified_sha256,
            event.snapshot,
        ):
            return decision(
                ReconciliationAction.REVIEW,
                "Persistent journal proof is invalid",
            )

    if not all(
        _valid_file_evidence(plan, observation)
        for observation in (temporary, final)
    ):
        return decision(
            ReconciliationAction.REVIEW,
            "Physical evidence is incomplete or inconsistent",
        )

    states = {
        temporary.state,
        final.state,
    }

    if EvidenceState.UNSAFE in states:
        return decision(
            ReconciliationAction.REVIEW,
            "Unsafe archive file detected",
        )

    if (
        event.state == ArchiveState.PLANNED
        and temporary.state == EvidenceState.SIZE_MISMATCH
        and temporary.sha256 is None
        and type(temporary.link_count) is int
        and temporary.link_count == 1
        and isinstance(temporary.snapshot, FileSnapshot)
        and all(
            type(value) is int
            for value in (
                temporary.snapshot.device,
                temporary.snapshot.inode,
                temporary.snapshot.size,
                temporary.snapshot.mtime_ns,
                temporary.snapshot.ctime_ns,
            )
        )
        and temporary.snapshot.device >= 0
        and temporary.snapshot.inode > 0
        and 0 <= temporary.snapshot.size < plan.expected_size_bytes
        and final.state == EvidenceState.MISSING
    ):
        return decision(
            ReconciliationAction.VERIFY_PARTIAL_STAGING,
            "Incomplete staging requires original-prefix verification",
        )

    if states.intersection({
        EvidenceState.SIZE_MISMATCH,
        EvidenceState.HASH_MISMATCH,
    }):
        return decision(
            ReconciliationAction.REVIEW,
            "Archive content differs from expected content",
        )

    if states.intersection({
        EvidenceState.UNAVAILABLE,
        EvidenceState.CHANGED,
    }):
        return decision(
            ReconciliationAction.WAIT,
            "Stable physical evidence is not available",
        )

    if event.state == ArchiveState.PLANNED:

        if (
            temporary.state == EvidenceState.MISSING
            and final.state == EvidenceState.MISSING
        ):
            return decision(
                ReconciliationAction.START_STAGING,
                "No archive files are present",
            )

        if (
            temporary.state == EvidenceState.VERIFIED
            and temporary.link_count == 1
            and final.state == EvidenceState.MISSING
        ):
            return decision(
                ReconciliationAction.VERIFY_STAGED,
                "Verified temporary file has no journal event",
            )

        return decision(
            ReconciliationAction.REVIEW,
            "Unexpected files for planned operation",
        )

    if event.state == ArchiveState.STAGED:

        if (
            temporary.state == EvidenceState.VERIFIED
            and temporary.link_count == 1
            and temporary.snapshot == event.snapshot
            and final.state == EvidenceState.MISSING
        ):
            return decision(
                ReconciliationAction.RESUME_PUBLICATION,
                "Verified staging matches persistent journal",
            )

        if (
            evidence.same_inode
            and _same_content_snapshot(
                event.snapshot,
                final.snapshot,
            )
        ):
            return decision(
                ReconciliationAction.VERIFY_PUBLISHED,
                "Physical publication has no journal event",
            )

        return decision(
            ReconciliationAction.REVIEW,
            "Physical files differ from recorded staging",
        )

    if event.state == ArchiveState.PUBLISHED:

        if (
            evidence.same_inode
            and final.snapshot == event.snapshot
        ):
            return decision(
                ReconciliationAction.CONFIRM_PUBLISHED,
                "Physical publication matches persistent journal",
            )

        return decision(
            ReconciliationAction.REVIEW,
            "Physical files differ from recorded publication",
        )

    raise ValueError("Unsupported archive state")