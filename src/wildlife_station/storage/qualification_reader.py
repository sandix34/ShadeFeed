"""Read-only interpretation of ingestion qualification records."""

import sqlite3

from dataclasses import dataclass
from enum import Enum
from pathlib import Path

from ..ingestion.file_snapshot import FileSnapshot
from ..ingestion.qualification_store import QUALIFICATION_VERSION


class StorageQualificationState(str, Enum):
    QUALIFIED = "QUALIFIED"
    UNCERTAIN = "UNCERTAIN"
    PENDING = "PENDING"
    REVIEW = "REVIEW"
    CONFLICT = "CONFLICT"


@dataclass(frozen=True)
class QualificationObservation:
    qualification_id: int
    path: str
    snapshot: FileSnapshot
    transfer_evidence: str
    received_bytes: int | None
    start_event_id: int | None
    outcome_event_id: int | None
    action: str
    status: str
    qualification_version: int
    created_at: str
    result_json: str


@dataclass(frozen=True)
class QualificationAssessment:
    state: StorageQualificationState
    reason: str
    observation: QualificationObservation | None


def open_ingestion_readonly(database_path):
    """Open an existing ingestion database without write access."""

    path = Path(database_path)

    if not path.is_absolute() or ".." in path.parts:
        raise ValueError("Invalid ingestion database path")

    connection = sqlite3.connect(
        path.as_uri() + "?mode=ro",
        uri=True,
    )

    try:
        connection.execute("PRAGMA query_only = ON")
        connection.execute("PRAGMA busy_timeout = 5000")

    except Exception:
        connection.close()
        raise

    return connection


def read_latest_qualification(connection, path):
    """Read the latest qualification, never an older positive result."""

    path = Path(path)

    if not path.is_absolute() or ".." in path.parts:
        raise ValueError("Invalid recording path")

    if connection.execute(
        "PRAGMA query_only"
    ).fetchone()[0] != 1:
        raise ValueError("Read-only connection required")

    row = connection.execute(
        """
        SELECT
            id,
            path,
            device,
            inode,
            size,
            mtime_ns,
            ctime_ns,
            transfer_evidence,
            received_bytes,
            start_event_id,
            outcome_event_id,
            action,
            status,
            qualification_version,
            created_at,
            result_json
        FROM qualification_results
        WHERE path = ?
        ORDER BY id DESC
        LIMIT 1
        """,
        (str(path),),
    ).fetchone()

    if row is None:
        return None

    return QualificationObservation(
        qualification_id=row[0],
        path=row[1],
        snapshot=FileSnapshot(
            device=row[2],
            inode=row[3],
            size=row[4],
            mtime_ns=row[5],
            ctime_ns=row[6],
        ),
        transfer_evidence=row[7],
        received_bytes=row[8],
        start_event_id=row[9],
        outcome_event_id=row[10],
        action=row[11],
        status=row[12],
        qualification_version=row[13],
        created_at=row[14],
        result_json=row[15],
    )


def assess_qualification(path, snapshot, observation):
    """Interpret qualification evidence conservatively."""

    path = Path(path)

    if not path.is_absolute() or ".." in path.parts:
        raise ValueError("Invalid recording path")

    if not isinstance(snapshot, FileSnapshot):
        raise ValueError("Missing physical file identity")

    def result(state, reason):
        return QualificationAssessment(
            state=state,
            reason=reason,
            observation=observation,
        )

    if snapshot.size <= 0:
        return result(
            StorageQualificationState.REVIEW,
            "Empty or invalid recording",
        )

    if observation is None:
        return result(
            StorageQualificationState.PENDING,
            "No qualification available",
        )

    if (
        observation.path != str(path)
        or observation.snapshot != snapshot
    ):
        return result(
            StorageQualificationState.CONFLICT,
            "Qualification does not match the current file",
        )

    if observation.qualification_version != QUALIFICATION_VERSION:
        return result(
            StorageQualificationState.REVIEW,
            "Unsupported qualification version",
        )

    status = observation.status
    evidence = observation.transfer_evidence

    valid_evidence = (
        "SUCCESS",
        "FAILED",
        "UNKNOWN",
        "IN_PROGRESS",
        "NO_LOG",
        "AMBIGUOUS",
    )

    if evidence not in valid_evidence:
        return result(
            StorageQualificationState.REVIEW,
            "Unrecognized transfer evidence",
        )

    if status in ("WAIT", "RETRY"):
        return result(
            StorageQualificationState.PENDING,
            "Qualification not completed",
        )

    if status == "REVIEW":
        return result(
            StorageQualificationState.REVIEW,
            "Ingestion review required",
        )

    expected_actions = {
        "METADATA_OK": "PROBE",
        "DECODE_OK": "PROBE_AND_DECODE",
    }

    if status not in expected_actions:
        return result(
            StorageQualificationState.REVIEW,
            "Unrecognized qualification status",
        )

    if observation.action != expected_actions[status]:
        return result(
            StorageQualificationState.CONFLICT,
            "Qualification action and status disagree",
        )

    if evidence == "IN_PROGRESS":
        return result(
            StorageQualificationState.CONFLICT,
            "Positive qualification with active transfer evidence",
        )

    if evidence == "SUCCESS":

        event_ids = (
            observation.start_event_id,
            observation.outcome_event_id,
        )

        valid_event_ids = (
            all(
                type(value) is int and value > 0
                for value in event_ids
            )
            and event_ids[0] != event_ids[1]
        )

        valid_size = (
            type(observation.received_bytes) is int
            and observation.received_bytes == snapshot.size
        )

        if valid_event_ids and valid_size:
            return result(
                StorageQualificationState.QUALIFIED,
                "Successful transfer and positive qualification",
            )

        return result(
            StorageQualificationState.UNCERTAIN,
            "Transfer references or byte count not confirmed",
        )

    return result(
        StorageQualificationState.UNCERTAIN,
        "Transfer success not established",
    )
