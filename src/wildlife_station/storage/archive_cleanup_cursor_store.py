"""Transactional persistence of archive cleanup continuation."""

from dataclasses import dataclass
from datetime import datetime, UTC
from enum import Enum

from .archive_journal import _check_connection
from .archive_preparation import _check_catalog


class CleanupCursorStoreError(RuntimeError):
    """Raised when cleanup continuation evidence conflicts."""


class CleanupCursorWriteStatus(str, Enum):

    CREATED = "CREATED"
    UPDATED = "UPDATED"
    UNCHANGED = "UNCHANGED"


def _validate_volume(volume_id):

    if (
        not isinstance(volume_id, str)
        or not volume_id.strip()
        or "\x00" in volume_id
    ):
        raise ValueError("Invalid destination volume ID")


def _validate_event(event_id):

    if type(event_id) is not int or not 1 <= event_id < 2**63:
        raise ValueError("Invalid cleanup cursor event ID")


@dataclass(frozen=True)
class ArchiveCleanupCursor:

    destination_volume_id: str
    last_event_id: int
    updated_at: str

    def __post_init__(self):

        _validate_volume(self.destination_volume_id)
        _validate_event(self.last_event_id)

        if (
            not isinstance(self.updated_at, str)
            or not self.updated_at.endswith("Z")
        ):
            raise ValueError("Invalid cursor timestamp")

        datetime.fromisoformat(self.updated_at)


@dataclass(frozen=True)
class CleanupCursorWriteResult:

    status: CleanupCursorWriteStatus
    cursor: ArchiveCleanupCursor


def _verify_destination(connection, volume_id):

    row = connection.execute(
        """
        SELECT filesystem_uuid
        FROM storage_volumes
        WHERE volume_id = ?
        """,
        (volume_id,),
    ).fetchone()

    if (
        row is None
        or not isinstance(row[0], str)
        or not row[0].strip()
    ):
        raise CleanupCursorStoreError(
            "Destination volume identity is unavailable"
        )


def _verify_event(connection, volume_id, event_id):

    row = connection.execute(
        """
        SELECT e.state, o.destination_volume_id
        FROM archive_events AS e
        JOIN archive_operations AS o
            ON o.operation_id = e.operation_id
        WHERE e.event_id = ?
        """,
        (event_id,),
    ).fetchone()

    if row is None or tuple(row) != ("PUBLISHED", volume_id):
        raise CleanupCursorStoreError(
            "Cursor event does not match destination publication"
        )


def _read_cursor(connection, volume_id):

    row = connection.execute(
        """
        SELECT last_event_id, updated_at
        FROM archive_cleanup_cursor
        WHERE destination_volume_id = ?
        """,
        (volume_id,),
    ).fetchone()

    if row is None:
        return None

    try:
        cursor = ArchiveCleanupCursor(
            volume_id, row[0], row[1]
        )
    except (ValueError, TypeError) as error:
        raise CleanupCursorStoreError(
            "Invalid persistent cleanup cursor"
        ) from error

    _verify_event(connection, volume_id, cursor.last_event_id)

    return cursor


def load_cleanup_cursor(connection, volume_id):
    """Restore cleanup continuation without changing the catalog."""

    _check_connection(connection)
    _validate_volume(volume_id)

    connection.execute("BEGIN")

    try:
        _verify_destination(connection, volume_id)
        return _read_cursor(connection, volume_id)
    finally:
        connection.rollback()


def save_cleanup_cursor(
    connection, volume_id, event_id, *, expected_cursor
):
    """Persist cleanup progress using compare-and-set semantics."""

    _check_catalog(connection)
    _validate_volume(volume_id)
    _validate_event(event_id)

    if expected_cursor is not None:

        if (
            not isinstance(expected_cursor, ArchiveCleanupCursor)
            or expected_cursor.destination_volume_id != volume_id
        ):
            raise ValueError("Invalid expected cleanup cursor")

    with connection:

        connection.execute("BEGIN IMMEDIATE")

        _verify_destination(connection, volume_id)
        _verify_event(connection, volume_id, event_id)

        current = _read_cursor(connection, volume_id)

        if current is not None and current.last_event_id == event_id:
            return CleanupCursorWriteResult(
                CleanupCursorWriteStatus.UNCHANGED,
                current,
            )

        if current != expected_cursor:
            raise CleanupCursorStoreError(
                "Cleanup cursor changed since observation"
            )

        now = datetime.now(UTC)

        if (
            current is not None
            and now <= datetime.fromisoformat(current.updated_at)
        ):
            raise CleanupCursorStoreError(
                "Clock has not advanced since previous cursor update"
            )

        timestamp = now.isoformat(
            timespec="microseconds"
        ).replace("+00:00", "Z")

        expected = ArchiveCleanupCursor(
            volume_id, event_id, timestamp
        )

        if current is None:

            statement = connection.execute(
                """
                INSERT INTO archive_cleanup_cursor (
                    destination_volume_id,
                    last_event_id,
                    updated_at
                )
                VALUES (?, ?, ?)
                """,
                (volume_id, event_id, timestamp),
            )

            status = CleanupCursorWriteStatus.CREATED

        else:

            statement = connection.execute(
                """
                UPDATE archive_cleanup_cursor
                SET last_event_id = ?, updated_at = ?
                WHERE destination_volume_id = ?
                    AND last_event_id = ?
                    AND updated_at = ?
                """,
                (
                    event_id,
                    timestamp,
                    volume_id,
                    current.last_event_id,
                    current.updated_at,
                ),
            )

            status = CleanupCursorWriteStatus.UPDATED

        stored = _read_cursor(connection, volume_id)

        if statement.rowcount != 1 or stored != expected:
            raise CleanupCursorStoreError(
                "Cleanup cursor persistence could not be verified"
            )

        return CleanupCursorWriteResult(status, stored)
