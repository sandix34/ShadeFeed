"""Register verified archive locations without duplicating recordings."""

from dataclasses import dataclass

from .archive_journal import (
    _check_connection,
    _require_record,
    _validate_proof,
)

from .archive_assessment import (
    assess_archive_operation,
    assess_catalog_reconciliation,
    _read_destination_uuid,
    _verify_volume_binding,
)

from .archive_evidence import inspect_archive_evidence

from .archive_reconciliation import (
    ReconciliationAction,
)


class ArchiveLocationConflict(RuntimeError):
    """Raised when an archive location cannot be safely registered."""


@dataclass(frozen=True)
class ArchiveLocationResult:

    operation_id: str
    recording_id: str
    location_id: int
    volume_id: str
    relative_path: str
    sha256: str
    status: str


def _snapshot_values(snapshot):

    return (
        snapshot.device,
        snapshot.inode,
        snapshot.size,
        snapshot.mtime_ns,
        snapshot.ctime_ns,
    )


def register_archive_location(
    connection,
    handle,
    operation_id,
):
    """Register a confirmed publication as an active location."""

    _check_connection(connection)

    assessment = assess_archive_operation(
        connection,
        handle,
        operation_id,
    )

    if (
        assessment.decision.action not in (
            ReconciliationAction.CONFIRM_PUBLISHED,
            ReconciliationAction.CONFIRM_CLEANED,
        )
    ):
        raise ArchiveLocationConflict(
            "Archive publication is not confirmed"
        )

    record = assessment.record
    plan = record.plan

    with connection:

        connection.execute("BEGIN IMMEDIATE")

        current = _require_record(
            connection,
            operation_id,
        )

        if current != record:
            raise ArchiveLocationConflict(
                "Archive journal changed before registration"
            )

        expected_uuid = _read_destination_uuid(
            connection,
            current,
        )

        if expected_uuid != assessment.filesystem_uuid:
            raise ArchiveLocationConflict(
                "Archive destination identity changed"
            )

        _verify_volume_binding(
            handle,
            expected_uuid,
        )

        evidence = inspect_archive_evidence(
            handle,
            plan,
        )

        if evidence != assessment.evidence:
            raise ArchiveLocationConflict(
                "Archive evidence changed before registration"
            )

        decision = assess_catalog_reconciliation(
            connection,
            current,
            evidence,
        )

        if (
            decision.action != assessment.decision.action
        ):
            raise ArchiveLocationConflict(
                "Archive publication no longer confirmed"
            )

        final = evidence.final

        _validate_proof(
            plan,
            final.sha256,
            final.snapshot,
        )

        snapshot = _snapshot_values(final.snapshot)

        source = connection.execute(
            """
            SELECT
                l.ended_at,
                r.sha256,
                c.size_bytes
            FROM recording_locations AS l
            JOIN recordings AS r
                ON r.recording_id = l.recording_id
            JOIN contents AS c
                ON c.sha256 = r.sha256
            WHERE l.location_id = ?
            AND r.recording_id = ?
            """,
            (
                plan.source_location_id,
                plan.recording_id,
            ),
        ).fetchone()

        if source is None:
            raise ArchiveLocationConflict(
                "Original recording location is missing"
            )

        if (
            source[1] != plan.expected_sha256
            or source[2] != plan.expected_size_bytes
            or plan.source_snapshot.size
            != plan.expected_size_bytes
        ):
            raise ArchiveLocationConflict(
                "Recording content identity differs from archive plan"
            )

        if _require_record(
            connection,
            operation_id,
        ) != record:
            raise ArchiveLocationConflict(
                "Archive journal changed during registration"
            )

        if _read_destination_uuid(
            connection,
            record,
        ) != expected_uuid:
            raise ArchiveLocationConflict(
                "Catalog volume identity changed"
            )

        _verify_volume_binding(
            handle,
            expected_uuid,
        )

        locations = connection.execute(
            """
            SELECT
                location_id,
                recording_id,
                device,
                inode,
                size_bytes,
                mtime_ns,
                ctime_ns,
                ended_at
            FROM recording_locations
            WHERE volume_id = ?
            AND relative_path = ?
            """,
            (
                plan.destination_volume_id,
                plan.destination_filename,
            ),
        ).fetchall()

        def result(location_id, status):

            return ArchiveLocationResult(
                operation_id=operation_id,
                recording_id=plan.recording_id,
                location_id=location_id,
                volume_id=plan.destination_volume_id,
                relative_path=plan.destination_filename,
                sha256=plan.expected_sha256,
                status=status,
            )

        if locations:

            if len(locations) != 1:
                raise ArchiveLocationConflict(
                    "Historical archive location requires review"
                )

            existing = locations[0]

            if (
                existing[1] != plan.recording_id
                or tuple(existing[2:7]) != snapshot
                or existing[7] is not None
            ):
                raise ArchiveLocationConflict(
                    "Existing archive location conflicts with evidence"
                )

            return result(
                existing[0],
                "UNCHANGED",
            )

        if decision.action == ReconciliationAction.CONFIRM_CLEANED:
            raise ArchiveLocationConflict(
                "Cleaned archive requires an existing location"
            )

        if source[0] is not None:
            raise ArchiveLocationConflict(
                "Original recording location is no longer active"
            )

        duplicate = connection.execute(
            """
            SELECT location_id
            FROM recording_locations
            WHERE recording_id = ?
            AND volume_id = ?
            AND ended_at IS NULL
            """,
            (
                plan.recording_id,
                plan.destination_volume_id,
            ),
        ).fetchone()

        if duplicate is not None:
            raise ArchiveLocationConflict(
                "Recording already has an active archive location"
            )

        cursor = connection.execute(
            """
            INSERT INTO recording_locations (
                recording_id,
                volume_id,
                relative_path,
                device,
                inode,
                size_bytes,
                mtime_ns,
                ctime_ns
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                plan.recording_id,
                plan.destination_volume_id,
                plan.destination_filename,
                *snapshot,
            ),
        )

        return result(
            cursor.lastrowid,
            "CREATED",
        )