"""Persistent identity verification for an ingestion database."""

import hashlib
import json
import os
import re
import stat

from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID

from .block_device import resolve_filesystem_uuid
from .qualification_reader import open_ingestion_readonly


EXPECTED_INGESTION_TABLES = frozenset({
    "log_checkpoints",
    "log_events",
    "log_sources",
    "qualification_results",
    "transfer_attempts",
    "transfer_cursor",
    "unmatched_candidates",
    "unmatched_outcomes",
})


class IngestionSourceError(RuntimeError):
    """Raised when ingestion source identity cannot be verified."""


@dataclass(frozen=True)
class IngestionSourceBinding:

    source_id: str
    database_path: Path
    filesystem_uuid: str
    inode: int
    anchor_id: int
    anchor_sha256: str


def _validate_source_id(source_id):

    if (
        not isinstance(source_id, str)
        or str(UUID(source_id)) != source_id
    ):
        raise ValueError("Invalid ingestion source ID")


def _validate_path(path):

    path = Path(path)

    if (
        not path.is_absolute()
        or ".." in path.parts
    ):
        raise ValueError("Invalid ingestion database path")

    return path


def _verify_database_file(
    fd,
    path,
    filesystem_uuid,
    expected_inode=None,
):
    """Verify file identity without requiring constant file size."""

    try:
        if path.resolve(strict=True) != path:
            raise IngestionSourceError(
                "Unexpected ingestion database path redirection"
            )

        opened = os.fstat(fd)
        current = path.lstat()

        if (
            not stat.S_ISREG(opened.st_mode)
            or not stat.S_ISREG(current.st_mode)
            or opened.st_dev != current.st_dev
            or opened.st_ino != current.st_ino
        ):
            raise IngestionSourceError(
                "Ingestion database file identity changed"
            )

        if (
            expected_inode is not None
            and opened.st_ino != expected_inode
        ):
            raise IngestionSourceError(
                "Ingestion database inode differs"
            )

        identity = resolve_filesystem_uuid(
            filesystem_uuid
        )

        device = (
            os.major(opened.st_dev),
            os.minor(opened.st_dev),
        )

        if identity.topology.device != device:
            raise IngestionSourceError(
                "Ingestion database filesystem differs"
            )

        return opened.st_ino

    except (OSError, ValueError) as error:

        raise IngestionSourceError(
            "Unable to verify ingestion database file"
        ) from error


def _verify_schema(connection, path):
    """Check that the connection refers to the expected ingestion schema."""

    if connection.execute(
        "PRAGMA query_only"
    ).fetchone()[0] != 1:
        raise IngestionSourceError(
            "Read-only ingestion connection required"
        )

    main = [
        row[2]
        for row in connection.execute(
            "PRAGMA database_list"
        )
        if row[1] == "main"
    ]

    if main != [str(path)]:
        raise IngestionSourceError(
            "SQLite connection refers to an unexpected database"
        )

    tables = {
        row[0]
        for row in connection.execute(
            """
            SELECT name
            FROM sqlite_schema
            WHERE type = 'table'
            AND name NOT GLOB 'sqlite_*'
            """
        )
    }

    if tables != EXPECTED_INGESTION_TABLES:
        raise IngestionSourceError(
            "Unexpected ingestion database schema"
        )

    if (
        connection.execute(
            "PRAGMA application_id"
        ).fetchone()[0] != 0
        or connection.execute(
            "PRAGMA user_version"
        ).fetchone()[0] != 0
    ):
        raise IngestionSourceError(
            "Unexpected ingestion schema version"
        )


def _read_anchor(connection, anchor_id=None):
    """Read immutable qualification history for identity verification."""

    query = """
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
            plan_reason,
            status,
            qualification_version,
            created_at,
            result_json
        FROM qualification_results
    """

    if anchor_id is None:
        row = connection.execute(
            query + " ORDER BY id DESC LIMIT 1"
        ).fetchone()

    else:
        row = connection.execute(
            query + " WHERE id = ?",
            (anchor_id,),
        ).fetchone()

    if row is None:
        raise IngestionSourceError(
            "Ingestion qualification anchor is missing"
        )

    serialized = json.dumps(
        tuple(row),
        ensure_ascii=False,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")

    return (
        row[0],
        hashlib.sha256(serialized).hexdigest(),
    )


@contextmanager
def _open_verified_source(
    path,
    filesystem_uuid,
    expected_inode=None,
):
    """Pin and inspect the database file during read-only access."""

    path = _validate_path(path)

    try:
        fd = os.open(
            path,
            os.O_RDONLY
            | os.O_NOFOLLOW
            | os.O_NONBLOCK
            | os.O_CLOEXEC,
        )

    except OSError as error:
        raise IngestionSourceError(
            "Unable to open ingestion database"
        ) from error

    try:

        inode = _verify_database_file(
            fd,
            path,
            filesystem_uuid,
            expected_inode,
        )

        with closing(open_ingestion_readonly(path)) as db:

            _verify_schema(db, path)

            _verify_database_file(
                fd,
                path,
                filesystem_uuid,
                inode,
            )

            yield db, inode

            _verify_database_file(
                fd,
                path,
                filesystem_uuid,
                inode,
            )

            _verify_schema(db, path)

    finally:
        os.close(fd)


def enroll_ingestion_source(
    database_path,
    filesystem_uuid,
    source_id,
):
    """Capture a persistent source binding without changing the database."""

    _validate_source_id(source_id)

    path = _validate_path(database_path)

    with _open_verified_source(
        path,
        filesystem_uuid,
    ) as (db, inode):

        anchor_id, anchor_sha256 = _read_anchor(db)

        if (
            type(anchor_id) is not int
            or anchor_id <= 0
        ):
            raise IngestionSourceError(
                "Invalid ingestion qualification anchor"
            )

        if _read_anchor(
            db, anchor_id
        ) != (anchor_id, anchor_sha256):
            raise IngestionSourceError(
                "Ingestion anchor changed during enrollment"
            )

    return IngestionSourceBinding(
        source_id=source_id,
        database_path=path,
        filesystem_uuid=filesystem_uuid,
        inode=inode,
        anchor_id=anchor_id,
        anchor_sha256=anchor_sha256,
    )


@contextmanager
def open_bound_ingestion(binding):
    """Open and verify a previously enrolled ingestion source."""

    if not isinstance(binding, IngestionSourceBinding):
        raise ValueError("Ingestion source binding required")

    _validate_source_id(binding.source_id)

    if (
        type(binding.inode) is not int
        or binding.inode <= 0
        or type(binding.anchor_id) is not int
        or binding.anchor_id <= 0
        or not isinstance(binding.anchor_sha256, str)
        or re.fullmatch(
            r"[0-9a-f]{64}",
            binding.anchor_sha256,
        ) is None
    ):
        raise ValueError("Invalid ingestion source binding")

    expected = (
        binding.anchor_id,
        binding.anchor_sha256,
    )

    with _open_verified_source(
        binding.database_path,
        binding.filesystem_uuid,
        binding.inode,
    ) as (db, inode):

        if _read_anchor(
            db, binding.anchor_id
        ) != expected:
            raise IngestionSourceError(
                "Ingestion qualification anchor differs"
            )

        yield db

        if db.in_transaction:
            raise IngestionSourceError(
                "Ingestion read transaction was not closed"
            )

        if _read_anchor(
            db, binding.anchor_id
        ) != expected:
            raise IngestionSourceError(
                "Ingestion anchor changed during access"
            )