"""Conservative decision policy for archive temporary-link cleanup."""

import re

from dataclasses import dataclass
from enum import Enum

from ..ingestion.file_snapshot import FileSnapshot

from .archive_journal import (
    ArchiveJournalRecord,
    ArchivePlan,
    ArchiveEvent,
    ArchiveState,
    _validate_operation_id,
)

from .archive_evidence import (
    ArchiveEvidence,
    EvidenceState,
    FileEvidence,
)

from .archive_publication import (
    _same_content_snapshot,
    _validate_final_name,
)

from .archive_reconciliation import (
    _valid_file_evidence,
    _valid_proof,
)


class ArchiveCleanupState(str, Enum):

    AUTHORIZED = "AUTHORIZED"
    COMPLETE = "COMPLETE"


class ArchiveCleanupAction(str, Enum):

    AUTHORIZE = "AUTHORIZE"
    REMOVE_TEMPORARY = "REMOVE_TEMPORARY"
    VERIFY_REMOVED = "VERIFY_REMOVED"
    CONFIRM_COMPLETE = "CONFIRM_COMPLETE"
    WAIT = "WAIT"
    REVIEW = "REVIEW"


@dataclass(frozen=True)
class ArchiveCleanupLocation:

    location_id: int
    recording_id: str
    volume_id: str
    relative_path: str
    snapshot: FileSnapshot
    active: bool


@dataclass(frozen=True)
class ArchiveCleanupAuthorization:

    operation_id: str
    publication_event_id: int
    location_id: int
    state: ArchiveCleanupState
    final_snapshot: FileSnapshot | None = None


@dataclass(frozen=True)
class ArchiveCleanupDecision:

    operation_id: str
    action: ArchiveCleanupAction
    reason: str


def assess_archive_cleanup(
    record,
    evidence,
    location,
    authorization=None,
):
    """Assess cleanup without changing files or database state."""

    if not isinstance(record, ArchiveJournalRecord):

        raise ValueError("Archive journal record required")

    if not isinstance(evidence, ArchiveEvidence):

        raise ValueError("Archive evidence required")

    if not isinstance(location, ArchiveCleanupLocation):

        raise ValueError("Archive location required")

    if authorization is not None and not isinstance(
        authorization, ArchiveCleanupAuthorization
    ):

        raise ValueError("Invalid cleanup authorization")

    plan = record.plan
    event = record.event

    if (
        not isinstance(plan, ArchivePlan)
        or not isinstance(event, ArchiveEvent)
    ):

        raise ValueError("Invalid archive journal structure")

    _validate_operation_id(plan.operation_id)
    _validate_final_name(plan.destination_filename)

    def decision(action, reason):

        return ArchiveCleanupDecision(
            operation_id=plan.operation_id,
            action=action,
            reason=reason,
        )

    def review(reason):

        return decision(
            ArchiveCleanupAction.REVIEW,
            reason,
        )

    if event.state != ArchiveState.PUBLISHED:

        return review("Archive publication is not confirmed")

    if (
        not isinstance(plan.expected_sha256, str)
        or re.fullmatch(
            r"[0-9a-f]{64}",
            plan.expected_sha256,
        ) is None
        or type(plan.expected_size_bytes) is not int
        or plan.expected_size_bytes <= 0
        or type(plan.source_location_id) is not int
        or plan.source_location_id <= 0
        or type(event.event_id) is not int
        or event.event_id <= 0
        or not _valid_proof(
            plan,
            event.verified_sha256,
            event.snapshot,
        )
        or not _valid_proof(
            plan,
            plan.expected_sha256,
            plan.source_snapshot,
        )
    ):

        return review("Invalid publication evidence")

    if (
        plan.source_volume_id == plan.destination_volume_id
        or (
            plan.source_snapshot.device,
            plan.source_snapshot.inode,
        ) == (
            event.snapshot.device,
            event.snapshot.inode,
        )
    ):

        return review("Archive is not independent of source")

    if (
        type(location.location_id) is not int
        or location.location_id <= 0
        or location.location_id == plan.source_location_id
        or location.recording_id != plan.recording_id
        or location.volume_id != plan.destination_volume_id
        or location.relative_path != plan.destination_filename
        or location.active is not True
    ):

        return review("Archive location identity is inconsistent")

    temporary = evidence.temporary
    final = evidence.final

    if (
        not isinstance(temporary, FileEvidence)
        or not isinstance(final, FileEvidence)
        or temporary.name != plan.temporary_name
        or final.name != plan.destination_filename
    ):

        return review("Unexpected archive filenames")

    for item in (temporary, final):

        if (
            not isinstance(item, FileEvidence)
            or not isinstance(item.state, EvidenceState)
            or not _valid_file_evidence(plan, item)
        ):

            return review("Invalid physical file evidence")

    states = {temporary.state, final.state}

    if states.intersection({
        EvidenceState.UNSAFE,
        EvidenceState.SIZE_MISMATCH,
        EvidenceState.HASH_MISMATCH,
    }):

        return review("Archive files are unsafe or inconsistent")

    if states.intersection({
        EvidenceState.UNAVAILABLE,
        EvidenceState.CHANGED,
    }):

        return decision(
            ArchiveCleanupAction.WAIT,
            "Stable archive evidence is unavailable",
        )

    linked_pair = (
        evidence.same_inode
        and final.snapshot == event.snapshot
    )

    removed_pair = (
        temporary.state == EvidenceState.MISSING
        and final.state == EvidenceState.VERIFIED
        and final.link_count == 1
        and _same_content_snapshot(
            event.snapshot,
            final.snapshot,
        )
    )

    if authorization is None:

        if (
            location.snapshot == event.snapshot
            and linked_pair
        ):

            return decision(
                ArchiveCleanupAction.AUTHORIZE,
                "Registered archive and temporary link verified",
            )

        return review("Cleanup authorization required")

    if (
        authorization.operation_id != plan.operation_id
        or type(authorization.publication_event_id) is not int
        or type(authorization.location_id) is not int
        or authorization.publication_event_id != event.event_id
        or authorization.location_id != location.location_id
        or not isinstance(
            authorization.state, ArchiveCleanupState
        )
    ):

        return review("Cleanup authorization identity conflicts")

    if authorization.state == ArchiveCleanupState.AUTHORIZED:

        if (
            authorization.final_snapshot is not None
            or location.snapshot != event.snapshot
        ):

            return review("Unexpected cleanup completion evidence")

        if linked_pair:

            return decision(
                ArchiveCleanupAction.REMOVE_TEMPORARY,
                "Authorized temporary link can be removed",
            )

        if removed_pair:

            return decision(
                ArchiveCleanupAction.VERIFY_REMOVED,
                "Authorized removal requires durable verification",
            )

        return review("Authorized cleanup evidence changed")

    if authorization.state == ArchiveCleanupState.COMPLETE:

        completed = authorization.final_snapshot

        if (
            _valid_proof(
                plan,
                plan.expected_sha256,
                completed,
            )
            and removed_pair
            and completed == final.snapshot
            and completed == location.snapshot
        ):

            return decision(
                ArchiveCleanupAction.CONFIRM_COMPLETE,
                "Completed cleanup matches persistent evidence",
            )

        return review("Completed cleanup evidence conflicts")

    return review("Unsupported cleanup state")
