"""Transactional persistence of archive cleanup authorization."""

from dataclasses import dataclass, replace
from enum import Enum

from ..ingestion.file_snapshot import FileSnapshot

from .archive_journal import (
    ArchiveJournalRecord,
    ArchiveJournalConflict,
    _check_connection,
    _require_record,
    _validate_operation_id,
)

from .archive_preparation import _check_catalog

from .archive_assessment import (
    ArchiveAssessmentError,
    _read_destination_uuid,
    _verify_volume_binding,
)

from .archive_evidence import (
    ArchiveEvidence,
    inspect_archive_evidence,
)

from .archive_cleanup_policy import (
    ArchiveCleanupAction,
    ArchiveCleanupState,
    ArchiveCleanupLocation,
    ArchiveCleanupAuthorization,
    ArchiveCleanupDecision,
    assess_archive_cleanup,
)

from .archive_cleanup_durability import (
    ArchiveCleanupDurabilityError,
    synchronize_removed_archive,
)

from .volume_access import (
    VerifiedVolumeHandle,
    VolumeAccessError,
)


class ArchiveCleanupStoreError(RuntimeError):
    """Raised when cleanup state cannot be safely established."""


class CleanupWriteStatus(str, Enum):

    CREATED = "CREATED"
    COMPLETED = "COMPLETED"
    UNCHANGED = "UNCHANGED"


@dataclass(frozen=True)
class ArchiveCleanupObservation:

    record: ArchiveJournalRecord
    location: ArchiveCleanupLocation
    authorization: ArchiveCleanupAuthorization | None
    evidence: ArchiveEvidence
    decision: ArchiveCleanupDecision
    filesystem_uuid: str


@dataclass(frozen=True)
class ArchiveCleanupWriteResult:

    status: CleanupWriteStatus
    authorization: ArchiveCleanupAuthorization


def _read_location(connection, record):

    plan = record.plan

    rows = connection.execute(
        """
        SELECT
            l.location_id,
            l.recording_id,
            l.volume_id,
            l.relative_path,
            l.device,
            l.inode,
            l.size_bytes,
            l.mtime_ns,
            l.ctime_ns,
            l.ended_at,
            r.sha256,
            c.size_bytes

        FROM recording_locations AS l

        JOIN recordings AS r
            ON r.recording_id = l.recording_id

        JOIN contents AS c
            ON c.sha256 = r.sha256

        WHERE l.volume_id = ?
            AND l.relative_path = ?
        """,
        (
            plan.destination_volume_id,
            plan.destination_filename,
        ),
    ).fetchall()

    if len(rows) != 1:

        raise ArchiveCleanupStoreError(
            "A unique registered archive location is required"
        )

    row = rows[0]

    if (
        row[10] != plan.expected_sha256
        or row[11] != plan.expected_size_bytes
    ):

        raise ArchiveCleanupStoreError(
            "Archive location content identity conflicts"
        )

    return ArchiveCleanupLocation(
        location_id=row[0],
        recording_id=row[1],
        volume_id=row[2],
        relative_path=row[3],
        snapshot=FileSnapshot(*row[4:9]),
        active=row[9] is None,
    )


def _read_authorization(connection, record):

    row = connection.execute(
        """
        SELECT
            operation_id,
            publication_event_id,
            location_id,
            state,
            final_ctime_ns,
            authorized_at,
            completed_at

        FROM archive_cleanup_state

        WHERE operation_id = ?
        """,
        (record.plan.operation_id,),
    ).fetchone()

    if row is None:
        return None

    try:

        state = ArchiveCleanupState(row[3])
        final_snapshot = None

        if (
            not isinstance(row[5], str)
            or not row[5].strip()
        ):

            raise ValueError("Invalid authorization date")

        if state == ArchiveCleanupState.AUTHORIZED:

            if row[4] is not None or row[6] is not None:

                raise ValueError(
                    "Unexpected completion evidence"
                )

        elif state == ArchiveCleanupState.COMPLETE:

            if (
                not isinstance(
                    record.event.snapshot, FileSnapshot
                )
                or type(row[4]) is not int
                or not isinstance(row[6], str)
                or not row[6].strip()
            ):

                raise ValueError(
                    "Invalid cleanup completion evidence"
                )

            final_snapshot = replace(
                record.event.snapshot,
                ctime_ns=row[4],
            )

        return ArchiveCleanupAuthorization(
            operation_id=row[0],
            publication_event_id=row[1],
            location_id=row[2],
            state=state,
            final_snapshot=final_snapshot,
        )

    except (ValueError, TypeError) as error:

        raise ArchiveCleanupStoreError(
            "Invalid persistent cleanup authorization"
        ) from error


def _inspect_cleanup(connection, handle, operation_id):

    try:

        record = _require_record(
            connection, operation_id
        )

        filesystem_uuid = _read_destination_uuid(
            connection, record
        )

        initial_report = _verify_volume_binding(
            handle, filesystem_uuid
        )

        location = _read_location(
            connection, record
        )

        authorization = _read_authorization(
            connection, record
        )

        evidence = inspect_archive_evidence(
            handle, record.plan
        )

        decision = assess_archive_cleanup(
            record,
            evidence,
            location,
            authorization,
        )

        final_report = _verify_volume_binding(
            handle, filesystem_uuid
        )

        if (
            initial_report.mount != final_report.mount
            or initial_report.identity != final_report.identity
        ):

            raise ArchiveCleanupStoreError(
                "Archive volume changed during cleanup inspection"
            )

        return ArchiveCleanupObservation(
            record=record,
            location=location,
            authorization=authorization,
            evidence=evidence,
            decision=decision,
            filesystem_uuid=filesystem_uuid,
        )

    except (
        ArchiveJournalConflict,
        ArchiveAssessmentError,
        VolumeAccessError,
    ) as error:

        raise ArchiveCleanupStoreError(
            "Unable to verify cleanup operation identity"
        ) from error


def _validate_request(handle, operation_id):

    if not isinstance(handle, VerifiedVolumeHandle):

        raise ValueError("Protected volume handle required")

    _validate_operation_id(operation_id)


def inspect_archive_cleanup(
    connection,
    handle,
    operation_id,
):
    """Read cleanup decisions in a consistent catalog snapshot."""

    _check_connection(connection)
    _validate_request(handle, operation_id)

    connection.execute("BEGIN")

    try:

        return _inspect_cleanup(
            connection, handle, operation_id
        )

    finally:

        connection.rollback()


def authorize_archive_cleanup(
    connection,
    handle,
    operation_id,
):
    """Persist cleanup authorization without removing files."""

    _check_catalog(connection)
    _validate_request(handle, operation_id)

    with connection:

        connection.execute("BEGIN IMMEDIATE")

        observation = _inspect_cleanup(
            connection, handle, operation_id
        )

        action = observation.decision.action

        if action in (
            ArchiveCleanupAction.REMOVE_TEMPORARY,
            ArchiveCleanupAction.VERIFY_REMOVED,
            ArchiveCleanupAction.CONFIRM_COMPLETE,
        ):

            if observation.authorization is None:

                raise ArchiveCleanupStoreError(
                    "Missing persistent cleanup authorization"
                )

            return ArchiveCleanupWriteResult(
                status=CleanupWriteStatus.UNCHANGED,
                authorization=observation.authorization,
            )

        if action != ArchiveCleanupAction.AUTHORIZE:

            raise ArchiveCleanupStoreError(
                observation.decision.reason
            )

        expected = ArchiveCleanupAuthorization(
            operation_id=operation_id,
            publication_event_id=observation.record.event.event_id,
            location_id=observation.location.location_id,
            state=ArchiveCleanupState.AUTHORIZED,
        )

        statement = connection.execute(
            """
            INSERT INTO archive_cleanup_state (
                operation_id,
                publication_event_id,
                location_id,
                state
            )
            VALUES (?, ?, ?, 'AUTHORIZED')
            """,
            (
                expected.operation_id,
                expected.publication_event_id,
                expected.location_id,
            ),
        )

        stored = _read_authorization(
            connection, observation.record
        )

        if statement.rowcount != 1 or stored != expected:

            raise ArchiveCleanupStoreError(
                "Cleanup authorization could not be verified"
            )

        return ArchiveCleanupWriteResult(
            status=CleanupWriteStatus.CREATED,
            authorization=stored,
        )


def complete_archive_cleanup(
    connection,
    handle,
    operation_id,
):
    """Durably confirm removal and update archive location evidence."""

    _check_catalog(connection)
    _validate_request(handle, operation_id)

    with connection:

        connection.execute("BEGIN IMMEDIATE")

        observation = _inspect_cleanup(
            connection, handle, operation_id
        )

        action = observation.decision.action

        if action == ArchiveCleanupAction.CONFIRM_COMPLETE:

            return ArchiveCleanupWriteResult(
                status=CleanupWriteStatus.UNCHANGED,
                authorization=observation.authorization,
            )

        if action != ArchiveCleanupAction.VERIFY_REMOVED:

            raise ArchiveCleanupStoreError(
                observation.decision.reason
            )

        authorization = observation.authorization
        location = observation.location

        if (
            authorization is None
            or authorization.state != ArchiveCleanupState.AUTHORIZED
        ):

            raise ArchiveCleanupStoreError(
                "Persistent cleanup authorization required"
            )

        try:

            verified = synchronize_removed_archive(
                handle,
                observation.record,
                location,
                authorization,
                observation.filesystem_uuid,
                expected_evidence=observation.evidence,
            )

        except ArchiveCleanupDurabilityError as error:

            raise ArchiveCleanupStoreError(
                "Cleanup durability could not be established"
            ) from error

        if verified != observation.evidence:

            raise ArchiveCleanupStoreError(
                "Synchronized cleanup evidence changed"
            )

        snapshot = verified.final.snapshot

        updated_location = connection.execute(
            """
            UPDATE recording_locations

            SET ctime_ns = ?

            WHERE location_id = ?
                AND recording_id = ?
                AND volume_id = ?
                AND relative_path = ?
                AND device = ?
                AND inode = ?
                AND size_bytes = ?
                AND mtime_ns = ?
                AND ctime_ns = ?
                AND ended_at IS NULL
            """,
            (
                snapshot.ctime_ns,
                location.location_id,
                location.recording_id,
                location.volume_id,
                location.relative_path,
                location.snapshot.device,
                location.snapshot.inode,
                location.snapshot.size,
                location.snapshot.mtime_ns,
                location.snapshot.ctime_ns,
            ),
        )

        updated_cleanup = connection.execute(
            """
            UPDATE archive_cleanup_state

            SET state = 'COMPLETE',
                final_ctime_ns = ?,
                completed_at = strftime(
                    '%Y-%m-%dT%H:%M:%fZ', 'now'
                )

            WHERE operation_id = ?
                AND publication_event_id = ?
                AND location_id = ?
                AND state = 'AUTHORIZED'
                AND final_ctime_ns IS NULL
                AND completed_at IS NULL
            """,
            (
                snapshot.ctime_ns,
                operation_id,
                authorization.publication_event_id,
                authorization.location_id,
            ),
        )

        if (
            updated_location.rowcount != 1
            or updated_cleanup.rowcount != 1
        ):

            raise ArchiveCleanupStoreError(
                "Cleanup completion update conflicts"
            )

        expected = replace(
            authorization,
            state=ArchiveCleanupState.COMPLETE,
            final_snapshot=snapshot,
        )

        stored = _inspect_cleanup(
            connection, handle, operation_id
        )

        if (
            stored.record != observation.record
            or stored.filesystem_uuid != observation.filesystem_uuid
            or stored.authorization != expected
            or stored.location != replace(
                location, snapshot=snapshot
            )
            or stored.evidence != verified
            or stored.decision.action
            != ArchiveCleanupAction.CONFIRM_COMPLETE
        ):

            raise ArchiveCleanupStoreError(
                "Cleanup completion could not be verified"
            )

        return ArchiveCleanupWriteResult(
            status=CleanupWriteStatus.COMPLETED,
            authorization=stored.authorization,
        )
