"""Transactional registration of identified recordings."""

from dataclasses import dataclass
from uuid import uuid4

from .catalog_store import (
    CATALOG_APPLICATION_ID,
    CATALOG_SCHEMA_VERSION,
)
from .content_identity import ContentIdentity


class CatalogConflictError(RuntimeError):
    """Raised when an existing catalog entry conflicts with new evidence."""


@dataclass(frozen=True)
class RegistrationResult:
    recording_id: str
    status: str
    sha256: str


def _check_connection(connection):
    """Require an initialized catalog and an independent transaction."""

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


def _validate_text(value, name):
    """Reject missing or invalid text identifiers."""

    if (
        not isinstance(value, str)
        or not value.strip()
        or "\x00" in value
    ):
        raise ValueError(f"Invalid {name}")


def _validate_relative_path(path):
    """Reject unsafe or noncanonical relative paths."""

    _validate_text(path, "relative path")

    if any(
        part in ("", ".", "..")
        for part in path.split("/")
    ):
        raise ValueError("Invalid relative path")


def register_volume(
    connection,
    volume_id,
    label,
    filesystem_uuid=None,
):
    """Register a logical volume without silently changing its identity."""

    _check_connection(connection)
    _validate_text(volume_id, "volume ID")
    _validate_text(label, "volume label")

    if filesystem_uuid is not None:
        _validate_text(filesystem_uuid, "filesystem UUID")

    with connection:
        connection.execute("BEGIN IMMEDIATE")

        existing = connection.execute(
            """
            SELECT label, filesystem_uuid
            FROM storage_volumes
            WHERE volume_id = ?
            """,
            (volume_id,),
        ).fetchone()

        if existing is not None:
            if tuple(existing) != (label, filesystem_uuid):
                raise CatalogConflictError(
                    "Existing volume identity differs"
                )

            return False

        connection.execute(
            """
            INSERT INTO storage_volumes
                (volume_id, label, filesystem_uuid)
            VALUES (?, ?, ?)
            """,
            (volume_id, label, filesystem_uuid),
        )

        return True


def register_recording(
    connection,
    *,
    volume_id,
    camera_id,
    relative_path,
    identity,
):
    """Register previously verified content and its observed location."""

    _check_connection(connection)
    _validate_text(volume_id, "volume ID")
    _validate_text(camera_id, "camera ID")
    _validate_relative_path(relative_path)

    if not isinstance(identity, ContentIdentity):
        raise ValueError("Missing content identity")

    sha256 = identity.sha256
    snapshot = identity.snapshot

    if (
        not isinstance(sha256, str)
        or len(sha256) != 64
        or any(c not in "0123456789abcdef" for c in sha256)
    ):
        raise ValueError("Invalid SHA-256 identity")

    if snapshot.size <= 0:
        raise ValueError("Cannot register an empty recording")

    original_filename = relative_path.split("/")[-1]

    observed_snapshot = (
        snapshot.device,
        snapshot.inode,
        snapshot.size,
        snapshot.mtime_ns,
        snapshot.ctime_ns,
    )

    with connection:
        connection.execute("BEGIN IMMEDIATE")

        volume = connection.execute(
            """
            SELECT volume_id
            FROM storage_volumes
            WHERE volume_id = ?
            """,
            (volume_id,),
        ).fetchone()

        if volume is None:
            raise ValueError("Unknown storage volume")

        content = connection.execute(
            """
            SELECT size_bytes
            FROM contents
            WHERE sha256 = ?
            """,
            (sha256,),
        ).fetchone()

        if content is not None and content[0] != snapshot.size:
            raise CatalogConflictError(
                "Content identity has a different size"
            )

        existing = connection.execute(
            """
            SELECT
                r.recording_id,
                r.camera_id,
                r.sha256,
                l.device,
                l.inode,
                l.size_bytes,
                l.mtime_ns,
                l.ctime_ns
            FROM recording_locations AS l
            JOIN recordings AS r
                ON r.recording_id = l.recording_id
            WHERE l.volume_id = ?
                AND l.relative_path = ?
                AND l.ended_at IS NULL
            """,
            (volume_id, relative_path),
        ).fetchone()

        if existing is not None:

            if (
                existing[1] != camera_id
                or existing[2] != sha256
                or tuple(existing[3:]) != observed_snapshot
            ):
                raise CatalogConflictError(
                    "Existing recording location has changed"
                )

            return RegistrationResult(
                recording_id=existing[0],
                status="UNCHANGED",
                sha256=sha256,
            )

        historical_location = connection.execute(
            """
            SELECT location_id
            FROM recording_locations
            WHERE volume_id = ?
                AND relative_path = ?
                AND ended_at IS NOT NULL
            LIMIT 1
            """,
            (volume_id, relative_path),
        ).fetchone()

        if historical_location is not None:
            raise CatalogConflictError(
                "Historical recording location requires review"
            )

        if content is None:
            connection.execute(
                """
                INSERT INTO contents (sha256, size_bytes)
                VALUES (?, ?)
                """,
                (sha256, snapshot.size),
            )

        recording_id = str(uuid4())

        connection.execute(
            """
            INSERT INTO recordings (
                recording_id,
                camera_id,
                original_filename,
                sha256
            )
            VALUES (?, ?, ?, ?)
            """,
            (
                recording_id,
                camera_id,
                original_filename,
                sha256,
            ),
        )

        connection.execute(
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
                recording_id,
                volume_id,
                relative_path,
                *observed_snapshot,
            ),
        )

        return RegistrationResult(
            recording_id=recording_id,
            status="CREATED",
            sha256=sha256,
        )
