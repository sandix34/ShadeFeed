"""Prepare durable archive reservations from verified source evidence."""

import json
import os
import re
import sqlite3

from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

from ..ingestion.file_snapshot import (
    FileSnapshot,
    FileChangedError,
    inspect_file,
)

from ..ingestion.transfer_evidence import (
    DEFAULT_INCOMING_ROOT,
    DEFAULT_FTP_DIRECTORY,
    DEFAULT_FTP_USERNAME,
)

from .archive_source_gate import (
    ArchiveSourceAssessment,
    ArchiveSourceState,
    assess_archive_source,
)

from .archive_eligibility import ArchiveEligibilityState

from .archive_journal import (
    ArchiveJournalConflict,
    ArchiveJournalRecord,
    ArchiveState,
    plan_archive,
)

from .block_device import resolve_filesystem_uuid

from .catalog_registration import (
    CatalogConflictError,
    register_recording,
)

from .catalog_store import (
    CATALOG_APPLICATION_ID,
    CATALOG_SCHEMA_VERSION,
)

from .qualification_link_store import (
    QualificationLinkConflict,
    link_qualification,
)

from .qualification_reader import (
    StorageQualificationState,
    assess_qualification,
)


class ArchivePreparationError(RuntimeError):
    """Raised when preparation evidence is inconsistent."""


class ArchivePreparationState(str, Enum):

    PREPARED = "PREPARED"
    WAIT = "WAIT"
    REVIEW = "REVIEW"


@dataclass(frozen=True)
class ArchivePreparation:

    path: Path
    state: ArchivePreparationState
    reason: str
    source: ArchiveSourceAssessment | None = None
    recording_id: str | None = None
    source_location_id: int | None = None
    qualification_link_id: int | None = None
    record: ArchiveJournalRecord | None = None

    @property
    def prepared(self):

        return self.state == ArchivePreparationState.PREPARED


def _check_catalog(connection):

    if connection.in_transaction:
        raise ValueError("An active transaction already exists")

    requirements = {
        "foreign_keys": 1,
        "application_id": CATALOG_APPLICATION_ID,
        "user_version": CATALOG_SCHEMA_VERSION,
        "query_only": 0,
    }

    for pragma, expected in requirements.items():

        actual = connection.execute(
            f"PRAGMA {pragma}"
        ).fetchone()[0]

        if actual != expected:
            raise ValueError(
                f"Invalid catalog property: {pragma}"
            )


def _read_volume_pair(
    connection,
    source_volume_id,
    destination_volume_id,
):

    if source_volume_id == destination_volume_id:
        raise ArchivePreparationError(
            "Source and destination volumes are identical"
        )

    identities = []

    for volume_id in (
        source_volume_id,
        destination_volume_id,
    ):

        row = connection.execute(
            """
            SELECT filesystem_uuid
            FROM storage_volumes
            WHERE volume_id = ?
            """,
            (volume_id,),
        ).fetchone()

        if row is None:
            raise ArchivePreparationError(
                "Storage volume is not registered"
            )

        filesystem_uuid = row[0]

        if (
            not isinstance(filesystem_uuid, str)
            or re.fullmatch(
                r"[A-Za-z0-9][A-Za-z0-9-]{0,127}",
                filesystem_uuid,
            ) is None
        ):
            raise ArchivePreparationError(
                "Storage volume has no valid filesystem UUID"
            )

        identities.append(filesystem_uuid)

    if identities[0].casefold() == identities[1].casefold():
        raise ArchivePreparationError(
            "Source and destination share a filesystem UUID"
        )

    return tuple(identities)


def _verify_source_location(
    path,
    root,
    identity,
    filesystem_uuid,
):

    if (
        root.resolve(strict=True) != root
        or not root.is_dir()
        or path.resolve(strict=True) != path
    ):
        raise FileChangedError(
            "Source path is no longer canonical"
        )

    try:

        physical = resolve_filesystem_uuid(
            filesystem_uuid
        )

    except ValueError as error:

        raise ArchivePreparationError(
            "Source filesystem identity is invalid"
        ) from error

    device = root.stat().st_dev

    if physical.topology.device != (
        os.major(device),
        os.minor(device),
    ):
        raise ArchivePreparationError(
            "Source filesystem does not match registered volume"
        )

    if identity.snapshot.device != device:
        raise ArchivePreparationError(
            "Recording is outside the expected source filesystem"
        )

    try:

        current = inspect_file(path)

    except ValueError as error:

        raise FileChangedError(
            "Source is no longer a regular recording"
        ) from error

    if current != identity.snapshot:
        raise FileChangedError(
            "Source recording changed during preparation"
        )


def prepare_archive_operation(
    connection,
    binding,
    path,
    *,
    source_volume_id,
    destination_volume_id,
    camera_id,
    incoming_root=DEFAULT_INCOMING_ROOT,
    log_path=Path("/var/log/vsftpd.log"),
    ftp_directory=DEFAULT_FTP_DIRECTORY,
    ftp_username=DEFAULT_FTP_USERNAME,
    expected_snapshot=None,
    allow_new_reservation=True,
):
    """Reserve an archive operation without writing archive files."""

    _check_catalog(connection)

    if (
        expected_snapshot is not None
        and not isinstance(expected_snapshot, FileSnapshot)
    ):
        raise ValueError("Invalid expected snapshot")

    if type(allow_new_reservation) is not bool:
        raise ValueError("Invalid reservation policy")

    path = Path(path)
    root = Path(incoming_root)

    for value in (
        source_volume_id,
        destination_volume_id,
        camera_id,
    ):

        if (
            not isinstance(value, str)
            or not value.strip()
            or "\x00" in value
        ):
            raise ValueError("Invalid preparation identifier")

    source = None
    recording_id = None
    location_id = None
    link_id = None
    record = None

    def result(state, reason):

        return ArchivePreparation(
            path=path,
            state=state,
            reason=reason,
            source=source,
            recording_id=recording_id,
            source_location_id=location_id,
            qualification_link_id=link_id,
            record=record,
        )

    try:

        volumes = _read_volume_pair(
            connection,
            source_volume_id,
            destination_volume_id,
        )

        source = assess_archive_source(
            binding,
            path,
            incoming_root=root,
            log_path=log_path,
            ftp_directory=ftp_directory,
            ftp_username=ftp_username,
        )

        if source.state == ArchiveSourceState.WAIT:
            return result(
                ArchivePreparationState.WAIT,
                source.reason,
            )

        if not source.ready:
            return result(
                ArchivePreparationState.REVIEW,
                source.reason,
            )

        identity = source.identity
        eligibility = source.eligibility

        if (
            source.path != path
            or source.source_id != binding.source_id
            or identity is None
            or eligibility is None
            or eligibility.path != path
            or eligibility.state
            != ArchiveEligibilityState.CANDIDATE
            or eligibility.snapshot != identity.snapshot
            or eligibility.observation is None
            or identity.snapshot.is_empty
            or source.readiness is None
            or not source.readiness.ready
        ):
            raise ArchivePreparationError(
                "Incomplete verified source evidence"
            )

        if (
            expected_snapshot is not None
            and identity.snapshot != expected_snapshot
        ):
            return result(
                ArchivePreparationState.WAIT,
                "Source recording changed since discovery",
            )

        observation = eligibility.observation

        qualification = assess_qualification(
            path,
            identity.snapshot,
            observation,
        )

        if qualification.state != (
            StorageQualificationState.QUALIFIED
        ):
            raise ArchivePreparationError(
                "Source qualification is not positive"
            )

        def verify_current_source():

            if _read_volume_pair(
                connection,
                source_volume_id,
                destination_volume_id,
            ) != volumes:
                raise ArchivePreparationError(
                    "Registered volume identity changed"
                )

            _verify_source_location(
                path,
                root,
                identity,
                volumes[0],
            )

        verify_current_source()

        registration = register_recording(
            connection,
            volume_id=source_volume_id,
            camera_id=camera_id,
            relative_path=path.name,
            identity=identity,
        )

        recording_id = registration.recording_id

        row = connection.execute(
            """
            SELECT location_id
            FROM recording_locations
            WHERE recording_id = ?
                AND volume_id = ?
                AND relative_path = ?
                AND ended_at IS NULL
            """,
            (
                recording_id,
                source_volume_id,
                path.name,
            ),
        ).fetchone()

        if row is None:
            raise ArchivePreparationError(
                "Registered source location is unavailable"
            )

        location_id = row[0]

        verify_current_source()

        linkage = link_qualification(
            connection,
            source_id=binding.source_id,
            recording_id=recording_id,
            volume_id=source_volume_id,
            volume_root=root,
            observation=observation,
        )

        link_id = linkage.link_id

        if linkage.storage_state != (
            StorageQualificationState.QUALIFIED
        ):
            raise ArchivePreparationError(
                "Stored qualification is not positive"
            )

        verify_current_source()

        existing = connection.execute(
            """
            SELECT operation_id, destination_filename
            FROM archive_operations
            WHERE source_location_id = ?
                AND destination_volume_id = ?
            """,
            (
                location_id,
                destination_volume_id,
            ),
        ).fetchone()

        if existing is None:

            if not allow_new_reservation:

                return result(
                    ArchivePreparationState.WAIT,
                    "Existing archive reservation unavailable",
                )

            stable_name = json.dumps(
                [
                    "shadefeed-archive-v1",
                    recording_id,
                    location_id,
                    destination_volume_id,
                ],
                separators=(",", ":"),
            )

            operation_id = str(
                uuid5(NAMESPACE_URL, stable_name)
            )

            destination_filename = f"{recording_id}.mp4"

        else:

            operation_id, destination_filename = existing

        record = plan_archive(
            connection,
            operation_id=operation_id,
            recording_id=recording_id,
            destination_volume_id=destination_volume_id,
            destination_filename=destination_filename,
            source_location_id=location_id,
        )

        if (
            record.plan.source_snapshot != identity.snapshot
            or record.plan.expected_sha256 != identity.sha256
            or record.plan.expected_size_bytes
            != identity.snapshot.size
            or record.plan.source_volume_id != source_volume_id
            or record.plan.source_relative_path != path.name
        ):
            raise ArchivePreparationError(
                "Archive plan differs from verified source"
            )

        verify_current_source()

        if record.event.state == ArchiveState.REVIEW:

            return result(
                ArchivePreparationState.REVIEW,
                "Existing archive operation requires review",
            )

        return result(
            ArchivePreparationState.PREPARED,
            "Verified source registered and archive reserved",
        )

    except (
        ArchivePreparationError,
        CatalogConflictError,
        QualificationLinkConflict,
        ArchiveJournalConflict,
    ) as error:

        return result(
            ArchivePreparationState.REVIEW,
            str(error),
        )

    except FileChangedError:

        return result(
            ArchivePreparationState.WAIT,
            "Source recording changed during preparation",
        )

    except (OSError, sqlite3.Error):

        return result(
            ArchivePreparationState.WAIT,
            "Preparation temporarily unavailable",
        )
