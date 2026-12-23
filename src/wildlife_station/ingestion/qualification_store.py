"""Persistent history of media qualification results."""

import json

from dataclasses import asdict
from pathlib import Path

from .file_snapshot import FileSnapshot
from .qualification_policy import TransferEvidence
from .qualification_runner import QualificationStatus


QUALIFICATION_VERSION = 1


def initialize_qualification_store(connection):
    """Create the qualification history schema."""

    if connection.in_transaction:
        raise ValueError("An active transaction already exists")

    with connection:
        connection.execute("BEGIN")

        connection.execute("""
            CREATE TABLE IF NOT EXISTS qualification_results (
                id INTEGER PRIMARY KEY,

                path TEXT NOT NULL,

                device INTEGER NOT NULL,
                inode INTEGER NOT NULL,
                size INTEGER NOT NULL,
                mtime_ns INTEGER NOT NULL,
                ctime_ns INTEGER NOT NULL,

                transfer_evidence TEXT NOT NULL,
                received_bytes INTEGER,

                start_event_id INTEGER,
                outcome_event_id INTEGER,

                action TEXT NOT NULL,
                plan_reason TEXT NOT NULL,

                status TEXT NOT NULL,
                result_json TEXT NOT NULL,

                qualification_version INTEGER NOT NULL,

                created_at TEXT NOT NULL DEFAULT (
                    strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                ),

                CHECK (size >= 0),
                CHECK (received_bytes >= 0),
                CHECK (qualification_version > 0),

                FOREIGN KEY (start_event_id)
                    REFERENCES log_events(id),

                FOREIGN KEY (outcome_event_id)
                    REFERENCES log_events(id)
            )
        """)

        connection.execute("""
            CREATE INDEX IF NOT EXISTS idx_qualification_file
            ON qualification_results (
                path, device, inode, size, mtime_ns, ctime_ns
            )
        """)


def record_qualification(
    connection,
    path,
    snapshot: FileSnapshot,
    transfer_evidence,
    received_bytes,
    plan,
    result,
    start_event_id=None,
    outcome_event_id=None,
):
    """Append one completed qualification observation."""

    if connection.in_transaction:
        raise ValueError("An active transaction already exists")

    path = Path(path)

    if not path.is_absolute() or ".." in path.parts:
        raise ValueError("Invalid qualification path")

    if not isinstance(snapshot, FileSnapshot):
        raise ValueError("Missing physical file identity")

    evidence = TransferEvidence(transfer_evidence)
    status = QualificationStatus(result.status)

    if received_bytes is not None:
        if type(received_bytes) is not int or received_bytes < 0:
            raise ValueError("Invalid received byte count")

    if status in (
        QualificationStatus.METADATA_OK,
        QualificationStatus.DECODE_OK,
    ):
        if result.snapshot != snapshot:
            raise ValueError("Qualification snapshot mismatch")

    payload = json.dumps(
        asdict(result),
        sort_keys=True,
        allow_nan=False,
    )

    with connection:
        connection.execute("BEGIN IMMEDIATE")

        cursor = connection.execute("""
            INSERT INTO qualification_results (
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
                plan_reason,
                status,
                result_json,
                qualification_version
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            str(path),
            snapshot.device,
            snapshot.inode,
            snapshot.size,
            snapshot.mtime_ns,
            snapshot.ctime_ns,
            evidence.value,
            received_bytes,
            start_event_id,
            outcome_event_id,
            plan.action.value,
            plan.reason,
            status.value,
            payload,
            QUALIFICATION_VERSION,
        ))

        return cursor.lastrowid