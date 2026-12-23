"""Conservative offline recovery of unconfirmed media."""

from pathlib import Path

from .file_snapshot import FileSnapshot

from .qualification_policy import (
    TransferEvidence,
    QualificationAction,
)

from .qualification_runner import QualificationStatus
from .qualification_store import QUALIFICATION_VERSION
from .qualification_cache import CachedQualification


def is_recovery_candidate(evidence):
    """Allow only explicitly supported uncertain transfer states."""

    return evidence.evidence in (
        TransferEvidence.NO_LOG,
        TransferEvidence.UNKNOWN,
    )


def find_recovered_qualification(
    connection,
    path,
    snapshot,
    evidence,
    plan,
):
    """Reuse a completed deep qualification in offline recovery."""

    path = Path(path)

    if not path.is_absolute() or ".." in path.parts:
        raise ValueError("Invalid qualification path")

    if not isinstance(snapshot, FileSnapshot):
        raise ValueError("Missing physical file identity")

    if snapshot.size <= 0:
        return None

    if not is_recovery_candidate(evidence):
        return None

    if plan.action != QualificationAction.PROBE_AND_DECODE:
        return None

    # An unconfirmed transfer cannot have a terminal outcome.
    if evidence.outcome_event_id is not None:
        return None

    if evidence.evidence == TransferEvidence.NO_LOG:

        if (
            evidence.start_event_id is not None
            or evidence.received_bytes is not None
        ):
            return None

    elif evidence.evidence == TransferEvidence.UNKNOWN:

        if (
            type(evidence.start_event_id) is not int
            or evidence.start_event_id <= 0
        ):
            return None

    row = connection.execute("""
        SELECT id,
               status,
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
               qualification_version
        FROM qualification_results
        WHERE path = ?
        ORDER BY id DESC
        LIMIT 1
    """, (str(path),)).fetchone()

    if row is None:
        return None

    if row[1] != QualificationStatus.DECODE_OK.value:
        return None

    expected = (
        snapshot.device,
        snapshot.inode,
        snapshot.size,
        snapshot.mtime_ns,
        snapshot.ctime_ns,
        evidence.evidence.value,
        evidence.received_bytes,
        evidence.start_event_id,
        evidence.outcome_event_id,
        plan.action.value,
        plan.reason,
        QUALIFICATION_VERSION,
    )

    if tuple(row[2:]) != expected:
        return None

    return CachedQualification(
        record_id=row[0],
        status=QualificationStatus.DECODE_OK,
    )