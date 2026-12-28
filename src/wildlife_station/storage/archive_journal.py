"""Transactional archive operation planning and event history."""

from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from uuid import UUID

from ..ingestion.file_snapshot import FileSnapshot

from .catalog_store import (
    CATALOG_APPLICATION_ID,
    CATALOG_SCHEMA_VERSION,
)

from .archive_publication import (
    PublishedCopy,
    _validate_final_name,
    _same_content_snapshot,
)

from .verified_copy import StagedCopy


class ArchiveJournalConflict(RuntimeError):
    """Raised when an archive operation conflicts with stored evidence."""


class ArchiveState(str, Enum):
    PLANNED = "PLANNED"
    STAGED = "STAGED"
    PUBLISHED = "PUBLISHED"
    REVIEW = "REVIEW"


@dataclass(frozen=True)
class ArchivePlan:
    operation_id: str
    source_location_id: int
    recording_id: str
    source_volume_id: str
    source_relative_path: str
    source_snapshot: FileSnapshot
    destination_volume_id: str
    destination_filename: str
    expected_sha256: str
    expected_size_bytes: int

    @property
    def temporary_name(self):
        return f".shadefeed-{self.operation_id}.part"


@dataclass(frozen=True)
class ArchiveEvent:
    event_id: int
    state: ArchiveState
    reason: str
    verified_sha256: str | None
    snapshot: FileSnapshot | None


@dataclass(frozen=True)
class ArchiveJournalRecord:
    plan: ArchivePlan
    event: ArchiveEvent


def _check_connection(connection):
    """Require an initialized catalog and independent transaction."""

    if connection.in_transaction:
        raise ValueError("An active transaction already exists")

    if connection.execute(
        "PRAGMA foreign_keys"
    ).fetchone()[0] != 1:
        raise ValueError("Foreign keys must be enabled")

    if connection.execute(
        "PRAGMA application_id"
    ).fetchone()[0] != CATALOG_APPLICATION_ID:
        raise ValueError("Not a ShadeFeed catalog")

    if connection.execute(
        "PRAGMA user_version"
    ).fetchone()[0] != CATALOG_SCHEMA_VERSION:
        raise ValueError("Unsupported catalog schema version")


def _validate_operation_id(operation_id):

    if (
        not isinstance(operation_id, str)
        or str(UUID(operation_id)) != operation_id
    ):
        raise ValueError("Invalid archive operation ID")


def _validate_identifier(value, name):

    if (
        not isinstance(value, str)
        or not value.strip()
        or "\x00" in value
    ):
        raise ValueError(f"Invalid {name}")


def _read_record(connection, operation_id):
    """Read an operation and its most recent durable event."""

    row = connection.execute(
        """
        SELECT
            o.operation_id,
            o.source_location_id,
            l.recording_id,
            l.volume_id,
            l.relative_path,
            l.device,
            l.inode,
            l.size_bytes,
            l.mtime_ns,
            l.ctime_ns,
            o.destination_volume_id,
            o.destination_filename,
            o.expected_sha256,
            o.expected_size_bytes
        FROM archive_operations AS o
        JOIN recording_locations AS l
            ON l.location_id = o.source_location_id
        WHERE o.operation_id = ?
        """,
        (operation_id,),
    ).fetchone()

    if row is None:
        return None

    plan = ArchivePlan(
        operation_id=row[0],
        source_location_id=row[1],
        recording_id=row[2],
        source_volume_id=row[3],
        source_relative_path=row[4],
        source_snapshot=FileSnapshot(*row[5:10]),
        destination_volume_id=row[10],
        destination_filename=row[11],
        expected_sha256=row[12],
        expected_size_bytes=row[13],
    )

    event_row = connection.execute(
        """
        SELECT
            event_id,
            state,
            reason,
            verified_sha256,
            device,
            inode,
            size_bytes,
            mtime_ns,
            ctime_ns
        FROM archive_events
        WHERE operation_id = ?
        ORDER BY event_id DESC
        LIMIT 1
        """,
        (operation_id,),
    ).fetchone()

    if event_row is None:
        raise ArchiveJournalConflict(
            "Archive operation has no journal event"
        )

    snapshot = None

    if event_row[3] is not None:
        snapshot = FileSnapshot(*event_row[4:9])

    event = ArchiveEvent(
        event_id=event_row[0],
        state=ArchiveState(event_row[1]),
        reason=event_row[2],
        verified_sha256=event_row[3],
        snapshot=snapshot,
    )

    return ArchiveJournalRecord(
        plan=plan,
        event=event,
    )


def read_archive_record(connection, operation_id):

    _check_connection(connection)
    _validate_operation_id(operation_id)

    return _read_record(connection, operation_id)


def plan_archive(
    connection,
    *,
    operation_id,
    recording_id,
    destination_volume_id,
    destination_filename,
    source_location_id=None,
):
    """Reserve an archive destination using an unambiguous source."""

    _check_connection(connection)
    _validate_operation_id(operation_id)
    _validate_identifier(recording_id, "recording ID")
    _validate_identifier(
        destination_volume_id,
        "destination volume ID",
    )

    _validate_final_name(destination_filename)

    if source_location_id is not None and (
        type(source_location_id) is not int
        or source_location_id <= 0
    ):
        raise ValueError("Invalid source location ID")

    with connection:
        connection.execute("BEGIN IMMEDIATE")

        existing = _read_record(
            connection,
            operation_id,
        )

        selected_location_id = source_location_id

        if existing is not None and selected_location_id is None:
            selected_location_id = existing.plan.source_location_id

        sources = connection.execute(
            """
            SELECT
                l.location_id,
                l.volume_id,
                l.relative_path,
                l.device,
                l.inode,
                l.size_bytes,
                l.mtime_ns,
                l.ctime_ns,
                r.sha256,
                c.size_bytes
            FROM recording_locations AS l
            JOIN recordings AS r
                ON r.recording_id = l.recording_id
            JOIN contents AS c
                ON c.sha256 = r.sha256
            WHERE l.recording_id = ?
                AND l.ended_at IS NULL
                AND (? IS NULL OR l.location_id = ?)
            """,
            (
                recording_id,
                selected_location_id,
                selected_location_id,
            ),
        ).fetchall()

        if not sources:
            raise ArchiveJournalConflict(
                "No matching active source recording location"
            )

        if len(sources) != 1:
            raise ArchiveJournalConflict(
                "Explicit source location selection required"
            )

        source = sources[0]

        if source[5] != source[9]:
            raise ArchiveJournalConflict(
                "Source location and content size disagree"
            )

        destination = connection.execute(
            """
            SELECT filesystem_uuid
            FROM storage_volumes
            WHERE volume_id = ?
            """,
            (destination_volume_id,),
        ).fetchone()

        if destination is None:
            raise ValueError("Unknown destination volume")

        if destination[0] is None:
            raise ArchiveJournalConflict(
                "Destination volume has no filesystem UUID"
            )

        if source[1] == destination_volume_id:
            raise ArchiveJournalConflict(
                "Archive destination is the source volume"
            )

        plan = ArchivePlan(
            operation_id=operation_id,
            source_location_id=source[0],
            recording_id=recording_id,
            source_volume_id=source[1],
            source_relative_path=source[2],
            source_snapshot=FileSnapshot(*source[3:8]),
            destination_volume_id=destination_volume_id,
            destination_filename=destination_filename,
            expected_sha256=source[8],
            expected_size_bytes=source[9],
        )

        if existing is not None:

            if existing.plan != plan:
                raise ArchiveJournalConflict(
                    "Existing archive intention differs"
                )

            return existing

        occupied = connection.execute(
            """
            SELECT location_id
            FROM recording_locations
            WHERE volume_id = ?
            AND (
                relative_path = ?
                OR (
                    recording_id = ?
                    AND ended_at IS NULL
                )
            )
            LIMIT 1
            """,
            (
                destination_volume_id,
                destination_filename,
                recording_id,
            ),
        ).fetchone()

        if occupied is not None:
            raise ArchiveJournalConflict(
                "Archive destination location already exists"
            )

        reservation = connection.execute(
            """
            SELECT operation_id
            FROM archive_operations
            WHERE destination_volume_id = ?
                AND (
                    destination_filename = ?
                    OR source_location_id = ?
                )
            """,
            (
                destination_volume_id,
                destination_filename,
                plan.source_location_id,
            ),
        ).fetchone()

        if reservation is not None:
            raise ArchiveJournalConflict(
                "Archive destination or source already reserved"
            )

        connection.execute(
            """
            INSERT INTO archive_operations (
                operation_id,
                source_location_id,
                destination_volume_id,
                destination_filename,
                expected_sha256,
                expected_size_bytes
            )
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                plan.operation_id,
                plan.source_location_id,
                plan.destination_volume_id,
                plan.destination_filename,
                plan.expected_sha256,
                plan.expected_size_bytes,
            ),
        )

        connection.execute(
            """
            INSERT INTO archive_events (
                operation_id,
                state,
                reason
            )
            VALUES (?, 'PLANNED', ?)
            """,
            (
                operation_id,
                "Archive destination reserved",
            ),
        )

        return _read_record(connection, operation_id)


def _require_record(connection, operation_id):

    record = _read_record(connection, operation_id)

    if record is None:
        raise ArchiveJournalConflict(
            "Unknown archive operation"
        )

    return record


def _validate_proof(plan, sha256, snapshot):
    """Require evidence matching the reserved content identity."""

    if sha256 != plan.expected_sha256:
        raise ArchiveJournalConflict(
            "Verified hash does not match archive intention"
        )

    if not isinstance(snapshot, FileSnapshot):
        raise ValueError("Missing physical verification snapshot")

    fields = (
        snapshot.device,
        snapshot.inode,
        snapshot.size,
        snapshot.mtime_ns,
        snapshot.ctime_ns,
    )

    if (
        any(type(value) is not int for value in fields)
        or snapshot.device < 0
        or snapshot.inode <= 0
        or snapshot.size != plan.expected_size_bytes
    ):
        raise ArchiveJournalConflict(
            "Invalid or inconsistent archive snapshot"
        )


def _append_event(
    connection,
    operation_id,
    state,
    reason,
    sha256=None,
    snapshot=None,
):
    """Append one event inside an existing transaction."""

    physical = (
        (None, None, None, None, None)
        if snapshot is None
        else (
            snapshot.device,
            snapshot.inode,
            snapshot.size,
            snapshot.mtime_ns,
            snapshot.ctime_ns,
        )
    )

    connection.execute(
        """
        INSERT INTO archive_events (
            operation_id,
            state,
            reason,
            verified_sha256,
            device,
            inode,
            size_bytes,
            mtime_ns,
            ctime_ns
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            operation_id,
            state.value,
            reason,
            sha256,
            *physical,
        ),
    )

    return _require_record(connection, operation_id)


def record_staged(connection, staged):
    """Record successful staging against a planned operation."""

    _check_connection(connection)

    if not isinstance(staged, StagedCopy):
        raise ValueError("Missing staged copy")

    _validate_operation_id(staged.operation_id)

    with connection:
        connection.execute("BEGIN IMMEDIATE")

        record = _require_record(
            connection,
            staged.operation_id,
        )

        plan = record.plan

        source_path = Path(staged.source_path)
        relative_parts = Path(
            plan.source_relative_path
        ).parts

        if (
            not source_path.is_absolute()
            or ".." in source_path.parts
            or source_path.parts[-len(relative_parts):]
            != relative_parts
        ):
            raise ArchiveJournalConflict(
                "Staged source path differs from archive intention"
            )

        if (
            staged.temporary_name != plan.temporary_name
            or staged.source_snapshot != plan.source_snapshot
        ):
            raise ArchiveJournalConflict(
                "Staging evidence differs from archive intention"
            )

        _validate_proof(
            plan,
            staged.sha256,
            staged.staged_snapshot,
        )

        if record.event.state == ArchiveState.STAGED:

            if (
                record.event.verified_sha256 == staged.sha256
                and record.event.snapshot == staged.staged_snapshot
            ):
                return record

            raise ArchiveJournalConflict(
                "Existing staging evidence differs"
            )

        if record.event.state != ArchiveState.PLANNED:
            raise ArchiveJournalConflict(
                "Staging requires a planned operation"
            )

        return _append_event(
            connection,
            staged.operation_id,
            ArchiveState.STAGED,
            "Temporary recording copy verified",
            staged.sha256,
            staged.staged_snapshot,
        )


def record_published(connection, published):
    """Record publication of a previously verified staged copy."""

    _check_connection(connection)

    if not isinstance(published, PublishedCopy):
        raise ValueError("Missing published copy")

    _validate_operation_id(published.operation_id)

    with connection:
        connection.execute("BEGIN IMMEDIATE")

        record = _require_record(
            connection,
            published.operation_id,
        )

        plan = record.plan

        if (
            published.temporary_name != plan.temporary_name
            or published.final_name != plan.destination_filename
        ):
            raise ArchiveJournalConflict(
                "Published filename differs from archive intention"
            )

        _validate_proof(
            plan,
            published.sha256,
            published.published_snapshot,
        )

        if record.event.state == ArchiveState.PUBLISHED:

            if (
                record.event.verified_sha256 == published.sha256
                and record.event.snapshot
                == published.published_snapshot
            ):
                return record

            raise ArchiveJournalConflict(
                "Existing publication evidence differs"
            )

        if record.event.state != ArchiveState.STAGED:
            raise ArchiveJournalConflict(
                "Publication requires verified staging"
            )

        if (
            record.event.snapshot is None
            or record.event.verified_sha256 != published.sha256
            or not _same_content_snapshot(
                record.event.snapshot,
                published.published_snapshot,
            )
        ):
            raise ArchiveJournalConflict(
                "Published content differs from verified staging"
            )

        return _append_event(
            connection,
            published.operation_id,
            ArchiveState.PUBLISHED,
            "Archive publication verified",
            published.sha256,
            published.published_snapshot,
        )


def record_review(connection, operation_id, reason):
    """Suspend an operation while preserving its prior event history."""

    _check_connection(connection)
    _validate_operation_id(operation_id)
    _validate_identifier(reason, "review reason")

    with connection:
        connection.execute("BEGIN IMMEDIATE")

        record = _require_record(
            connection,
            operation_id,
        )

        if record.event.state == ArchiveState.REVIEW:

            if record.event.reason == reason:
                return record

            raise ArchiveJournalConflict(
                "Operation already requires explicit review"
            )

        return _append_event(
            connection,
            operation_id,
            ArchiveState.REVIEW,
            reason,
        )


def read_archive_history(connection, operation_id):
    """Return all durable archive events in their insertion order."""

    _check_connection(connection)
    _validate_operation_id(operation_id)

    _require_record(connection, operation_id)

    rows = connection.execute(
        """
        SELECT
            event_id,
            state,
            reason,
            verified_sha256,
            device,
            inode,
            size_bytes,
            mtime_ns,
            ctime_ns
        FROM archive_events
        WHERE operation_id = ?
        ORDER BY event_id
        """,
        (operation_id,),
    ).fetchall()

    return tuple(
        ArchiveEvent(
            event_id=row[0],
            state=ArchiveState(row[1]),
            reason=row[2],
            verified_sha256=row[3],
            snapshot=(
                None
                if row[3] is None
                else FileSnapshot(*row[4:9])
            ),
        )
        for row in rows
    )
