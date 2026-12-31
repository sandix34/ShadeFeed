"""Transactional recovery of verified archive journal events."""

from dataclasses import dataclass
from pathlib import Path

from ..ingestion.file_snapshot import inspect_file

from .archive_journal import (
    ArchiveJournalRecord,
    ArchiveState,
    _check_connection,
    _require_record,
    _append_event,
    _validate_proof,
)

from .archive_assessment import (
    assess_archive_operation,
    _read_destination_uuid,
    _verify_volume_binding,
)

from .archive_evidence import inspect_archive_evidence

from .archive_reconciliation import (
    ReconciliationAction,
    ReconciliationDecision,
)

from .archive_durability import (
    synchronize_recovered_archive,
)

from .content_identity import calculate_content_identity


class ArchiveRecoveryError(RuntimeError):
    """Raised when an archive event cannot be safely recovered."""


@dataclass(frozen=True)
class ArchiveRecoveryResult:

    record: ArchiveJournalRecord
    decision: ReconciliationDecision
    recovered: bool


def _verify_original_source(plan, source_root):
    """Verify the original recording under an explicit source root."""

    root = Path(source_root)
    relative = Path(plan.source_relative_path)

    if (
        not root.is_absolute()
        or ".." in root.parts
        or relative.is_absolute()
        or ".." in relative.parts
        or not relative.parts
    ):
        raise ValueError("Invalid source recording path")

    source = root / relative

    if (
        root.resolve(strict=True) != root
        or not root.is_dir()
        or source.resolve(strict=True) != source
    ):
        raise ArchiveRecoveryError(
            "Source path contains an unexpected redirection"
        )

    identity = calculate_content_identity(
        source,
        plan.source_snapshot,
    )

    if (
        identity.sha256 != plan.expected_sha256
        or identity.snapshot.size
        != plan.expected_size_bytes
    ):
        raise ArchiveRecoveryError(
            "Original source differs from archive intention"
        )

    return source


def recover_archive_event(
    connection,
    handle,
    operation_id,
    *,
    source_root,
):
    """Recover a missing archive event using verified physical proof."""

    _check_connection(connection)

    assessment = assess_archive_operation(
        connection,
        handle,
        operation_id,
    )

    decision = assessment.decision
    record = assessment.record
    plan = record.plan

    recoverable_actions = (
        ReconciliationAction.VERIFY_STAGED,
        ReconciliationAction.VERIFY_PUBLISHED,
    )

    if decision.action not in recoverable_actions:

        return ArchiveRecoveryResult(
            record=record,
            decision=decision,
            recovered=False,
        )

    source = _verify_original_source(
        plan,
        source_root,
    )

    with connection:

        connection.execute("BEGIN IMMEDIATE")

        current = _require_record(
            connection,
            operation_id,
        )

        if current != record:
            raise ArchiveRecoveryError(
                "Archive journal changed before recovery"
            )

        expected_uuid = _read_destination_uuid(
            connection,
            current,
        )

        if expected_uuid != assessment.filesystem_uuid:
            raise ArchiveRecoveryError(
                "Catalog destination changed before recovery"
            )

        _verify_volume_binding(
            handle,
            expected_uuid,
        )

        proof = synchronize_recovered_archive(
            handle,
            assessment,
        )

        if (
            proof.assessment != assessment
            or proof.evidence != assessment.evidence
        ):
            raise ArchiveRecoveryError(
                "Recovered durability proof is inconsistent"
            )

        if (
            source.resolve(strict=True) != source
            or inspect_file(source) != plan.source_snapshot
        ):
            raise ArchiveRecoveryError(
                "Original source changed during recovery"
            )

        evidence = inspect_archive_evidence(
            handle,
            plan,
        )

        if evidence != proof.evidence:
            raise ArchiveRecoveryError(
                "Physical evidence changed before journal update"
            )

        if _require_record(
            connection,
            operation_id,
        ) != record:
            raise ArchiveRecoveryError(
                "Archive journal changed during recovery"
            )

        if _read_destination_uuid(
            connection,
            record,
        ) != expected_uuid:
            raise ArchiveRecoveryError(
                "Catalog destination changed during recovery"
            )

        _verify_volume_binding(
            handle,
            expected_uuid,
        )

        if decision.action == ReconciliationAction.VERIFY_STAGED:

            if record.event.state != ArchiveState.PLANNED:
                raise ArchiveRecoveryError(
                    "Recovered staging requires a planned operation"
                )

            observation = evidence.temporary

            _validate_proof(
                plan,
                observation.sha256,
                observation.snapshot,
            )

            recovered_record = _append_event(
                connection,
                operation_id,
                ArchiveState.STAGED,
                "Recovered and synchronized temporary recording copy",
                observation.sha256,
                observation.snapshot,
            )

        else:

            if record.event.state != ArchiveState.STAGED:
                raise ArchiveRecoveryError(
                    "Recovered publication requires verified staging"
                )

            observation = evidence.final

            _validate_proof(
                plan,
                observation.sha256,
                observation.snapshot,
            )

            recovered_record = _append_event(
                connection,
                operation_id,
                ArchiveState.PUBLISHED,
                "Recovered and synchronized archive publication",
                observation.sha256,
                observation.snapshot,
            )

    return ArchiveRecoveryResult(
        record=recovered_record,
        decision=decision,
        recovered=True,
    )