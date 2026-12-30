"""Transactional persistence of archive discovery continuation."""

from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from uuid import UUID

from .archive_discovery import ArchiveDiscoveryCursor

from .archive_journal import _check_connection

from .archive_preparation import (
    ArchivePreparationError,
    _check_catalog,
    _read_volume_pair,
)


class ArchiveDiscoveryStoreError(RuntimeError):
    """Raised when persisted discovery state is inconsistent."""


class DiscoveryCursorWriteStatus(str, Enum):

    CREATED = "CREATED"
    UPDATED = "UPDATED"
    UNCHANGED = "UNCHANGED"


@dataclass(frozen=True)
class ArchiveDiscoveryScope:

    source_id: str
    source_volume_id: str
    destination_volume_id: str
    camera_id: str
    incoming_root: Path

    def __post_init__(self):

        if (
            not isinstance(self.source_id, str)
            or str(UUID(self.source_id)) != self.source_id
        ):
            raise ValueError("Invalid ingestion source ID")

        for value in (
            self.source_volume_id,
            self.destination_volume_id,
            self.camera_id,
        ):

            if (
                not isinstance(value, str)
                or not value.strip()
                or "\x00" in value
            ):
                raise ValueError(
                    "Invalid discovery scope identifier"
                )

        if self.source_volume_id == self.destination_volume_id:

            raise ValueError(
                "Discovery volumes must be distinct"
            )

        root = self.incoming_root

        if (
            not isinstance(root, Path)
            or not root.is_absolute()
            or ".." in root.parts
            or "\x00" in str(root)
            or str(root).startswith("//")
        ):
            raise ValueError("Invalid incoming root")

    @property
    def key(self):

        return (
            self.source_id,
            self.source_volume_id,
            self.destination_volume_id,
            self.camera_id,
            str(self.incoming_root),
        )


@dataclass(frozen=True)
class DiscoveryCursorWriteResult:

    status: DiscoveryCursorWriteStatus
    cursor: ArchiveDiscoveryCursor


def _validate_scope(scope):

    if not isinstance(scope, ArchiveDiscoveryScope):

        raise ValueError("Discovery scope required")


def _validate_cursor(scope, cursor):

    if (
        not isinstance(cursor, ArchiveDiscoveryCursor)
        or cursor.path.parent != scope.incoming_root
        or "\x00" in cursor.path.name
        or not -(2**63) <= cursor.mtime_ns < 2**63
    ):
        raise ValueError("Invalid scoped discovery cursor")

    cursor.path.name.encode("utf-8")


def _verify_volumes(connection, scope):

    try:

        _read_volume_pair(
            connection,
            scope.source_volume_id,
            scope.destination_volume_id,
        )

    except ArchivePreparationError as error:

        raise ArchiveDiscoveryStoreError(
            "Invalid discovery volume registration"
        ) from error


def _read_cursor(connection, scope):

    row = connection.execute(
        """
        SELECT
            cursor_priority,
            cursor_mtime_ns,
            cursor_filename

        FROM archive_discovery_state

        WHERE source_id = ?
            AND source_volume_id = ?
            AND destination_volume_id = ?
            AND camera_id = ?
            AND incoming_root = ?
        """,
        scope.key,
    ).fetchone()

    if row is None:
        return None

    try:

        filename = row[2]

        if (
            not isinstance(filename, str)
            or filename != Path(filename).name
        ):
            raise ValueError("Invalid stored filename")

        cursor = ArchiveDiscoveryCursor(
            priority=row[0],
            mtime_ns=row[1],
            path=scope.incoming_root / filename,
        )

        _validate_cursor(scope, cursor)

        return cursor

    except (ValueError, TypeError) as error:

        raise ArchiveDiscoveryStoreError(
            "Invalid persistent discovery cursor"
        ) from error


def load_archive_discovery_cursor(connection, scope):
    """Restore a cursor without modifying catalog data."""

    _check_connection(connection)
    _validate_scope(scope)

    connection.execute("BEGIN")

    try:

        _verify_volumes(connection, scope)

        return _read_cursor(connection, scope)

    finally:

        connection.rollback()


def save_archive_discovery_cursor(
    connection,
    scope,
    cursor,
    *,
    expected_cursor,
):
    """Save progress using an idempotent compare-and-set update."""

    _check_catalog(connection)
    _validate_scope(scope)
    _validate_cursor(scope, cursor)

    if expected_cursor is not None:

        _validate_cursor(scope, expected_cursor)

    with connection:

        connection.execute("BEGIN IMMEDIATE")

        _verify_volumes(connection, scope)

        current = _read_cursor(connection, scope)

        if current == cursor:

            return DiscoveryCursorWriteResult(
                status=DiscoveryCursorWriteStatus.UNCHANGED,
                cursor=current,
            )

        if current != expected_cursor:

            raise ArchiveDiscoveryStoreError(
                "Discovery cursor changed since observation"
            )

        if current is None:

            statement = connection.execute(
                """
                INSERT INTO archive_discovery_state (
                    source_id,
                    source_volume_id,
                    destination_volume_id,
                    camera_id,
                    incoming_root,
                    cursor_priority,
                    cursor_mtime_ns,
                    cursor_filename
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                scope.key + (
                    cursor.priority,
                    cursor.mtime_ns,
                    cursor.path.name,
                ),
            )

            status = DiscoveryCursorWriteStatus.CREATED

        else:

            statement = connection.execute(
                """
                UPDATE archive_discovery_state

                SET cursor_priority = ?,
                    cursor_mtime_ns = ?,
                    cursor_filename = ?,
                    updated_at = strftime(
                        '%Y-%m-%dT%H:%M:%fZ', 'now'
                    )

                WHERE source_id = ?
                    AND source_volume_id = ?
                    AND destination_volume_id = ?
                    AND camera_id = ?
                    AND incoming_root = ?
                """,
                (
                    cursor.priority,
                    cursor.mtime_ns,
                    cursor.path.name,
                ) + scope.key,
            )

            status = DiscoveryCursorWriteStatus.UPDATED

        if (
            statement.rowcount != 1
            or _read_cursor(connection, scope) != cursor
        ):
            raise ArchiveDiscoveryStoreError(
                "Discovery cursor persistence could not be verified"
            )

        return DiscoveryCursorWriteResult(
            status=status,
            cursor=cursor,
        )
