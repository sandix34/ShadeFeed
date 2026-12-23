"""Conservative decision policy for media qualification."""

from dataclasses import dataclass
from enum import Enum

from .file_size_check import SizeStatus


class TransferEvidence(str, Enum):
    SUCCESS = "SUCCESS"
    FAILED = "FAILED"
    UNKNOWN = "UNKNOWN"
    IN_PROGRESS = "IN_PROGRESS"
    NO_LOG = "NO_LOG"
    AMBIGUOUS = "AMBIGUOUS"


class QualificationAction(str, Enum):
    WAIT = "WAIT"
    REVIEW = "REVIEW"
    PROBE = "PROBE"
    PROBE_AND_DECODE = "PROBE_AND_DECODE"


@dataclass(frozen=True)
class QualificationPlan:
    action: QualificationAction
    reason: str


def plan_qualification(
    transfer_evidence,
    snapshot,
    size_status=None,
    ready_for_inspection=False,
    sample_selected=False,
):
    """Choose the required qualification depth."""

    evidence = TransferEvidence(transfer_evidence)

    if size_status is not None:
        size_status = SizeStatus(size_status)

    if evidence == TransferEvidence.IN_PROGRESS:
        return QualificationPlan(
            action=QualificationAction.WAIT,
            reason="Transfer still in progress",
        )

    if not ready_for_inspection:
        return QualificationPlan(
            action=QualificationAction.WAIT,
            reason="File not cleared for inspection",
        )

    if snapshot is None:
        return QualificationPlan(
            action=QualificationAction.REVIEW,
            reason="Physical file unavailable",
        )

    if snapshot.is_empty:
        return QualificationPlan(
            action=QualificationAction.REVIEW,
            reason="Empty file",
        )

    if evidence != TransferEvidence.SUCCESS:
        return QualificationPlan(
            action=QualificationAction.PROBE_AND_DECODE,
            reason=f"Transfer evidence: {evidence.value}",
        )

    if size_status != SizeStatus.MATCH:
        return QualificationPlan(
            action=QualificationAction.PROBE_AND_DECODE,
            reason="Transfer byte count not confirmed",
        )

    if sample_selected:
        return QualificationPlan(
            action=QualificationAction.PROBE_AND_DECODE,
            reason="Selected for quality sampling",
        )

    return QualificationPlan(
        action=QualificationAction.PROBE,
        reason="Successful transfer with matching size",
    )