"""Bind physical archive evidence to persistent catalog identity."""

from dataclasses import dataclass

from .archive_journal import (
    ArchiveJournalRecord,
    read_archive_record,
)

from .archive_evidence import (
    ArchiveEvidence,
    inspect_archive_evidence,
)

from .archive_reconciliation import (
    ReconciliationDecision,
    assess_archive_reconciliation,
)

from .volume_access import VerifiedVolumeHandle


class ArchiveAssessmentError(RuntimeError):
    """Raised when archive assessment cannot be safely established."""


@dataclass(frozen=True)
class ArchiveAssessment:

    record: ArchiveJournalRecord
    evidence: ArchiveEvidence
    decision: ReconciliationDecision
    filesystem_uuid: str
    mount_id: int
    device: tuple[int, int]


def _read_destination_uuid(connection, record):
    """Read the expected persistent destination identity."""

    plan = record.plan

    if plan.source_volume_id == plan.destination_volume_id:
        raise ArchiveAssessmentError(
            "Archive destination is the source volume"
        )

    row = connection.execute(
        """
        SELECT filesystem_uuid
        FROM storage_volumes
        WHERE volume_id = ?
        """,
        (plan.destination_volume_id,),
    ).fetchone()

    if row is None:
        raise ArchiveAssessmentError(
            "Archive destination volume is not registered"
        )

    filesystem_uuid = row[0]

    if (
        not isinstance(filesystem_uuid, str)
        or not filesystem_uuid.strip()
    ):
        raise ArchiveAssessmentError(
            "Archive destination has no filesystem UUID"
        )

    return filesystem_uuid


def _verify_volume_binding(handle, expected_uuid):
    """Verify that the opened volume matches catalog identity."""

    report = handle.revalidate()

    if report.identity is None or report.mount is None:
        raise ArchiveAssessmentError(
            "Missing physical volume identity"
        )

    if report.identity.filesystem_uuid != expected_uuid:
        raise ArchiveAssessmentError(
            "Opened volume differs from catalog destination"
        )

    if report.identity.topology.device != report.mount.device:
        raise ArchiveAssessmentError(
            "Inconsistent physical volume identity"
        )

    return report


def assess_archive_operation(connection, handle, operation_id):
    """Assess one operation against its registered physical volume."""

    if not isinstance(handle, VerifiedVolumeHandle):
        raise ValueError("Protected volume handle required")

    record = read_archive_record(
        connection,
        operation_id,
    )

    if record is None:
        raise ArchiveAssessmentError(
            "Archive operation does not exist"
        )

    expected_uuid = _read_destination_uuid(
        connection,
        record,
    )

    initial_report = _verify_volume_binding(
        handle,
        expected_uuid,
    )

    evidence = inspect_archive_evidence(
        handle,
        record.plan,
    )

    decision = assess_catalog_reconciliation(
        connection,
        record,
        evidence,
    )

    current_record = read_archive_record(
        connection,
        operation_id,
    )

    if current_record != record:
        raise ArchiveAssessmentError(
            "Archive journal changed during assessment"
        )

    current_uuid = _read_destination_uuid(
        connection,
        current_record,
    )

    if current_uuid != expected_uuid:
        raise ArchiveAssessmentError(
            "Catalog destination identity changed"
        )

    if assess_catalog_reconciliation(
        connection, current_record, evidence
    ) != decision:
        raise ArchiveAssessmentError(
            "Cleanup state changed during assessment"
        )

    final_report = _verify_volume_binding(
        handle,
        expected_uuid,
    )

    if (
        final_report.mount != initial_report.mount
        or final_report.identity != initial_report.identity
    ):
        raise ArchiveAssessmentError(
            "Physical destination changed during assessment"
        )

    return ArchiveAssessment(
        record=record,
        evidence=evidence,
        decision=decision,
        filesystem_uuid=expected_uuid,
        mount_id=final_report.mount.mount_id,
        device=final_report.mount.device,
    )

def assess_catalog_reconciliation(connection, record, evidence):
    """Reconcile publication evidence with persistent cleanup state."""

    from dataclasses import replace

    from .archive_cleanup_store import (
        ArchiveCleanupStoreError,
        _read_authorization,
        _read_location,
    )

    from .archive_cleanup_policy import (
        ArchiveCleanupAction,
        assess_archive_cleanup,
    )

    from .archive_reconciliation import ReconciliationAction

    baseline = assess_archive_reconciliation(record, evidence)

    if baseline.action == ReconciliationAction.HOLD_REVIEW:
        return baseline

    try:

        authorization = _read_authorization(connection, record)

        if authorization is None:
            return baseline

        location = _read_location(connection, record)

        cleanup = assess_archive_cleanup(
            record, evidence, location, authorization
        )

    except ArchiveCleanupStoreError as error:

        return replace(
            baseline,
            action=ReconciliationAction.REVIEW,
            reason=str(error),
        )

    if cleanup.action == ArchiveCleanupAction.CONFIRM_COMPLETE:

        return replace(
            baseline,
            action=ReconciliationAction.CONFIRM_CLEANED,
            reason="Durable archive cleanup verified",
        )

    if cleanup.action in (
        ArchiveCleanupAction.VERIFY_REMOVED,
        ArchiveCleanupAction.WAIT,
    ):

        return replace(
            baseline,
            action=ReconciliationAction.WAIT,
            reason=cleanup.reason,
        )

    if (
        cleanup.action == ArchiveCleanupAction.REMOVE_TEMPORARY
        and baseline.action == ReconciliationAction.CONFIRM_PUBLISHED
    ):

        return baseline

    return replace(
        baseline,
        action=ReconciliationAction.REVIEW,
        reason=cleanup.reason,
    )
