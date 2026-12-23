"""Conservative reuse of persistent media qualifications."""

from dataclasses import dataclass
from pathlib import Path

from .file_snapshot import FileSnapshot

from .qualification_policy import (
    QualificationAction,
    TransferEvidence,
)

from .qualification_runner import QualificationStatus

from .qualification_store import QUALIFICATION_VERSION


@dataclass(frozen=True)
class CachedQualification:
    """Reference to a reusable qualification record."""

    record_id: int
    status: QualificationStatus


def find_reusable_qualification(
    connection,
    path,
    snapshot,
    transfer_evidence,
    received_bytes,
    plan,
    start_event_id=None,
    outcome_event_id=None,
):
    """Return the latest qualification only if it remains valid."""

    path = Path(path)

    if not path.is_absolute() or ".." in path.parts:
        raise ValueError("Invalid qualification path")

    if not isinstance(snapshot, FileSnapshot):
        raise ValueError("Missing physical file identity")

    evidence = TransferEvidence(transfer_evidence)

    # Reuse requires explicit transfer evidence.
    if evidence not in (
        TransferEvidence.SUCCESS,
        TransferEvidence.FAILED,
    ):
        return None

    # Both transfer event references must be available.
    for event_id in (start_event_id, outcome_event_id):
        if type(event_id) is not int or event_id <= 0:
            return None

    if type(received_bytes) is not int or received_bytes < 0:
        return None

    if snapshot.size <= 0:
        return None

    # Waiting and review decisions are never cached.
    expected_statuses = {
        QualificationAction.PROBE:
            QualificationStatus.METADATA_OK,

        QualificationAction.PROBE_AND_DECODE:
            QualificationStatus.DECODE_OK,
    }

    expected_status = expected_statuses.get(plan.action)

    if expected_status is None:
        return None

    # Inspect the latest record, never an older positive result.
    row = connection.execute("""
        SELECT id,
               device,
               inode,
               size,
               mtime_ns,
               ctime_ns,
               transfer_evidence,
               received_bytes,
               start_event_id,
               outcome_event_id,
               action,
               plan_reason,
               status,
               qualification_version
        FROM qualification_results
        WHERE path = ?
        ORDER BY id DESC
        LIMIT 1
    """, (str(path),)).fetchone()

    if row is None:
        return None

    (
        record_id,
        device,
        inode,
        size,
        mtime_ns,
        ctime_ns,
        stored_evidence,
        stored_received_bytes,
        stored_start_id,
        stored_outcome_id,
        stored_action,
        stored_plan_reason,
        stored_status,
        stored_version,
    ) = row

    stored_snapshot = FileSnapshot(
        device=device,
        inode=inode,
        size=size,
        mtime_ns=mtime_ns,
        ctime_ns=ctime_ns,
    )

    if stored_snapshot != snapshot:
        return None

    if stored_evidence != evidence.value:
        return None

    if stored_received_bytes != received_bytes:
        return None

    if stored_start_id != start_event_id:
        return None

    if stored_outcome_id != outcome_event_id:
        return None

    if stored_action != plan.action.value:
        return None

    if stored_plan_reason != plan.reason:
        return None

    if stored_version != QUALIFICATION_VERSION:
        return None

    if stored_status != expected_status.value:
        return None

    return CachedQualification(
        record_id=record_id,
        status=expected_status,
    )