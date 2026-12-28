"""Transactional linkage of ingestion qualifications to recordings."""

import json

from dataclasses import dataclass
from pathlib import Path

from ..ingestion.file_snapshot import FileSnapshot

from .catalog_store import (
    CATALOG_APPLICATION_ID,
    CATALOG_SCHEMA_VERSION,
)

from .qualification_reader import (
    QualificationObservation,
    StorageQualificationState,
    assess_qualification,
)


class QualificationLinkConflict(RuntimeError):
    """Raised when qualification linkage evidence is inconsistent."""


@dataclass(frozen=True)
class QualificationLinkResult:
    link_id: int
    status: str
    storage_state: StorageQualificationState


def _check_connection(connection):
    """Require an initialized catalog with foreign keys enabled."""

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


def _validate_identifier(value, name):
    """Reject missing or invalid identification values."""

    if (
        not isinstance(value, str)
        or not value.strip()
        or "\x00" in value
    ):
        raise ValueError(f"Invalid {name}")


def link_qualification(
    connection,
    *,
    source_id,
    recording_id,
    volume_id,
    volume_root,
    observation,
):
    """Associate a qualification with a matching active location."""

    _check_connection(connection)

    _validate_identifier(source_id, "source ID")
    _validate_identifier(recording_id, "recording ID")
    _validate_identifier(volume_id, "volume ID")

    root = Path(volume_root)

    if not root.is_absolute() or ".." in root.parts:
        raise ValueError("Invalid volume root")

    if not isinstance(observation, QualificationObservation):
        raise ValueError("Missing qualification observation")

    if (
        type(observation.qualification_id) is not int
        or observation.qualification_id <= 0
    ):
        raise ValueError("Invalid qualification ID")

    try:
        payload = json.loads(observation.result_json)

    except (ValueError, TypeError) as error:
        raise ValueError(
            "Invalid qualification result JSON"
        ) from error

    if not isinstance(payload, dict):
        raise ValueError("Invalid qualification result structure")

    with connection:
        connection.execute("BEGIN IMMEDIATE")

        location = connection.execute(
            """
            SELECT
                l.location_id,
                l.relative_path,
                l.device,
                l.inode,
                l.size_bytes,
                l.mtime_ns,
                l.ctime_ns,
                c.size_bytes
            FROM recording_locations AS l
            JOIN recordings AS r
                ON r.recording_id = l.recording_id
            JOIN contents AS c
                ON c.sha256 = r.sha256
            WHERE l.recording_id = ?
                AND l.volume_id = ?
                AND l.ended_at IS NULL
            """,
            (recording_id, volume_id),
        ).fetchone()

        if location is None:
            raise QualificationLinkConflict(
                "No matching active recording location"
            )

        location_id = location[0]
        expected_path = root / location[1]

        snapshot = FileSnapshot(
            device=location[2],
            inode=location[3],
            size=location[4],
            mtime_ns=location[5],
            ctime_ns=location[6],
        )

        if snapshot.size != location[7]:
            raise QualificationLinkConflict(
                "Catalog content and location sizes disagree"
            )

        assessment = assess_qualification(
            expected_path,
            snapshot,
            observation,
        )

        if assessment.state == StorageQualificationState.CONFLICT:
            raise QualificationLinkConflict(
                assessment.reason
            )

        values = (
            location_id,
            observation.path,
            observation.transfer_evidence,
            observation.received_bytes,
            observation.start_event_id,
            observation.outcome_event_id,
            observation.action,
            observation.status,
            assessment.state.value,
            assessment.reason,
            observation.qualification_version,
            observation.created_at,
            observation.result_json,
        )

        existing = connection.execute(
            """
            SELECT
                link_id,
                location_id,
                source_path,
                transfer_evidence,
                received_bytes,
                start_event_id,
                outcome_event_id,
                action,
                qualification_status,
                storage_state,
                assessment_reason,
                qualification_version,
                source_created_at,
                result_json
            FROM recording_qualifications
            WHERE source_id = ?
                AND source_qualification_id = ?
            """,
            (
                source_id,
                observation.qualification_id,
            ),
        ).fetchone()

        if existing is not None:

            if tuple(existing[1:]) != values:
                raise QualificationLinkConflict(
                    "Existing qualification linkage differs"
                )

            return QualificationLinkResult(
                link_id=existing[0],
                status="UNCHANGED",
                storage_state=assessment.state,
            )

        cursor = connection.execute(
            """
            INSERT INTO recording_qualifications (
                source_id,
                source_qualification_id,
                location_id,
                source_path,
                transfer_evidence,
                received_bytes,
                start_event_id,
                outcome_event_id,
                action,
                qualification_status,
                storage_state,
                assessment_reason,
                qualification_version,
                source_created_at,
                result_json
            )
            VALUES (
                ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?
            )
            """,
            (
                source_id,
                observation.qualification_id,
                *values,
            ),
        )

        return QualificationLinkResult(
            link_id=cursor.lastrowid,
            status="CREATED",
            storage_state=assessment.state,
        )
