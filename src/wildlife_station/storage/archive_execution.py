"""Execute one recoverable archive operation step."""

import fcntl
import os
import sqlite3

from contextlib import contextmanager
from dataclasses import dataclass
from enum import Enum
from pathlib import Path

from ..ingestion.file_snapshot import FileChangedError

from ..ingestion.transfer_evidence import (
    DEFAULT_INCOMING_ROOT,
    DEFAULT_FTP_DIRECTORY,
    DEFAULT_FTP_USERNAME,
)

from .archive_preparation import (
    ArchivePreparationError,
    _check_catalog,
    _read_volume_pair,
    _verify_source_location,
)

from .archive_source_gate import (
    ArchiveSourceState,
    assess_archive_source,
)

from .archive_eligibility import ArchiveEligibilityState

from .archive_assessment import (
    ArchiveAssessmentError,
    assess_archive_operation,
)

from .archive_journal import (
    ArchiveJournalConflict,
    ArchiveJournalRecord,
    ArchiveState,
    read_archive_record,
    record_staged,
    record_published,
)

from .archive_reconciliation import (
    ReconciliationAction,
)

from .archive_recovery import (
    ArchiveRecoveryError,
    recover_archive_event,
)

from .archive_durability import ArchiveDurabilityError

from .archive_location_store import (
    ArchiveLocationConflict,
    ArchiveLocationResult,
    register_archive_location,
)

from .verified_copy import (
    CopyVerificationError,
    StagedCopy,
    stage_recording_copy,
)

from .archive_publication import publish_staged_copy
from .archive_partial_copy import resume_partial_copy

from .qualification_reader import (
    StorageQualificationState,
    assess_qualification,
)

from .volume_access import (
    VerifiedVolumeHandle,
    VolumeAccessError,
    read_descriptor_mount_id,
)


class ArchiveExecutionError(RuntimeError):
    """Raised when execution evidence is inconsistent."""


class ArchiveExecutionWait(RuntimeError):
    """Raised when execution must be delayed."""


class ArchiveExecutionState(str, Enum):

    ADVANCED = "ADVANCED"
    COMPLETE = "COMPLETE"
    WAIT = "WAIT"
    REVIEW = "REVIEW"


@dataclass(frozen=True)
class ArchiveExecutionResult:

    operation_id: str
    state: ArchiveExecutionState
    reason: str
    action: ReconciliationAction | None = None
    record: ArchiveJournalRecord | None = None
    location: ArchiveLocationResult | None = None

    @property
    def complete(self):

        return self.state == ArchiveExecutionState.COMPLETE


@contextmanager
def _exclusive_volume(handle):
    """Serialize cooperating executors on the verified directory."""

    report = handle.revalidate()

    original_fd = handle.fileno()

    fd = os.open(
        ".",
        os.O_RDONLY
        | os.O_DIRECTORY
        | os.O_CLOEXEC,
        dir_fd=original_fd,
    )

    try:

        original = os.fstat(original_fd)
        current = os.fstat(fd)

        if (
            current.st_dev != original.st_dev
            or current.st_ino != original.st_ino
            or read_descriptor_mount_id(fd)
            != report.mount.mount_id
        ):
            raise ArchiveExecutionError(
                "Execution lock belongs to an unexpected volume"
            )

        try:

            fcntl.flock(
                fd,
                fcntl.LOCK_EX | fcntl.LOCK_NB,
            )

        except BlockingIOError as error:

            raise ArchiveExecutionWait(
                "Another archive execution is active"
            ) from error

        handle.revalidate()

        yield

    finally:
        os.close(fd)


def _verify_qualification_link(
    connection,
    record,
    source,
):

    plan = record.plan
    observation = source.eligibility.observation

    qualification = assess_qualification(
        source.path,
        source.identity.snapshot,
        observation,
    )

    if qualification.state != (
        StorageQualificationState.QUALIFIED
    ):
        raise ArchiveExecutionError(
            "Current source qualification is not positive"
        )

    row = connection.execute(
        """
        SELECT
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
            source.source_id,
            observation.qualification_id,
        ),
    ).fetchone()

    if row is None:
        raise ArchiveExecutionWait(
            "Current qualification must be linked before execution"
        )

    expected = (
        plan.source_location_id,
        observation.path,
        observation.transfer_evidence,
        observation.received_bytes,
        observation.start_event_id,
        observation.outcome_event_id,
        observation.action,
        observation.status,
        "QUALIFIED",
        qualification.reason,
        observation.qualification_version,
        observation.created_at,
        observation.result_json,
    )

    if tuple(row) != expected:
        raise ArchiveExecutionError(
            "Current qualification conflicts with stored linkage"
        )

    active = connection.execute(
        """
        SELECT r.sha256, c.size_bytes
        FROM recording_locations AS l
        JOIN recordings AS r
            ON r.recording_id = l.recording_id
        JOIN contents AS c
            ON c.sha256 = r.sha256
        WHERE l.location_id = ?
            AND l.recording_id = ?
            AND l.ended_at IS NULL
        """,
        (
            plan.source_location_id,
            plan.recording_id,
        ),
    ).fetchone()

    if active is None or tuple(active) != (
        plan.expected_sha256,
        plan.expected_size_bytes,
    ):
        raise ArchiveExecutionError(
            "Original catalog location is no longer valid"
        )


def execute_archive_step(
    connection,
    handle,
    binding,
    operation_id,
    *,
    incoming_root=DEFAULT_INCOMING_ROOT,
    log_path=Path("/var/log/vsftpd.log"),
    ftp_directory=DEFAULT_FTP_DIRECTORY,
    ftp_username=DEFAULT_FTP_USERNAME,
):
    """Execute at most one archival state transition."""

    _check_catalog(connection)

    if not isinstance(handle, VerifiedVolumeHandle):
        raise ValueError("Protected volume handle required")

    root = Path(incoming_root)

    record = None
    action = None
    location = None

    def result(state, reason):

        return ArchiveExecutionResult(
            operation_id=operation_id,
            state=state,
            reason=reason,
            action=action,
            record=record,
            location=location,
        )

    try:

        with _exclusive_volume(handle):

            assessment = assess_archive_operation(
                connection,
                handle,
                operation_id,
            )

            record = assessment.record
            plan = record.plan
            action = assessment.decision.action

            if action == ReconciliationAction.WAIT:

                return result(
                    ArchiveExecutionState.WAIT,
                    assessment.decision.reason,
                )

            if action in (
                ReconciliationAction.REVIEW,
                ReconciliationAction.HOLD_REVIEW,
            ):

                return result(
                    ArchiveExecutionState.REVIEW,
                    assessment.decision.reason,
                )

            if action == ReconciliationAction.CONFIRM_CLEANED:

                location = register_archive_location(
                    connection, handle, operation_id
                )

                if location.status != "UNCHANGED":
                    raise ArchiveExecutionError(
                        "Cleaned archive location must already exist"
                    )

                return result(
                    ArchiveExecutionState.COMPLETE,
                    "Durably cleaned archive confirmed",
                )

            volumes = _read_volume_pair(
                connection,
                plan.source_volume_id,
                plan.destination_volume_id,
            )

            if volumes[1] != assessment.filesystem_uuid:
                raise ArchiveExecutionError(
                    "Archive volume identity changed"
                )

            relative = Path(plan.source_relative_path)

            if (
                len(relative.parts) != 1
                or relative.is_absolute()
                or relative.name.startswith(".")
                or relative.suffix.lower() != ".mp4"
            ):
                raise ArchiveExecutionError(
                    "Invalid planned source path"
                )

            path = root / relative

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
                    ArchiveExecutionState.WAIT,
                    source.reason,
                )

            if not source.ready:

                return result(
                    ArchiveExecutionState.REVIEW,
                    source.reason,
                )

            identity = source.identity

            if (
                source.path != path
                or source.source_id != binding.source_id
                or identity is None
                or identity.snapshot != plan.source_snapshot
                or identity.sha256 != plan.expected_sha256
                or identity.snapshot.size
                != plan.expected_size_bytes
                or source.eligibility is None
                or source.eligibility.path != path
                or source.eligibility.state
                != ArchiveEligibilityState.CANDIDATE
                or source.eligibility.snapshot
                != identity.snapshot
                or source.eligibility.observation is None
                or source.eligibility.transfer is None
                or source.readiness is None
                or not source.readiness.ready
            ):
                raise ArchiveExecutionError(
                    "Fresh source evidence differs from archive plan"
                )

            def verify_current():

                if read_archive_record(
                    connection,
                    operation_id,
                ) != record:
                    raise ArchiveExecutionWait(
                        "Archive journal changed during execution"
                    )

                if _read_volume_pair(
                    connection,
                    plan.source_volume_id,
                    plan.destination_volume_id,
                ) != volumes:
                    raise ArchiveExecutionError(
                        "Registered volume identity changed"
                    )

                _verify_qualification_link(
                    connection,
                    record,
                    source,
                )

                _verify_source_location(
                    path,
                    root,
                    identity,
                    volumes[0],
                )

                current = handle.revalidate()

                if (
                    current.identity.filesystem_uuid
                    != volumes[1]
                    or current.mount.mount_id
                    != assessment.mount_id
                    or current.mount.device
                    != assessment.device
                ):
                    raise ArchiveExecutionError(
                        "Protected destination identity changed"
                    )

            verify_current()

            if action == ReconciliationAction.START_STAGING:

                staged = stage_recording_copy(
                    handle,
                    path,
                    identity,
                    operation_id,
                )

                verify_current()

                record = record_staged(
                    connection,
                    staged,
                )

                return result(
                    ArchiveExecutionState.ADVANCED,
                    "Verified staging recorded",
                )

            if action == ReconciliationAction.VERIFY_PARTIAL_STAGING:

                staged = resume_partial_copy(
                    handle,
                    path,
                    identity,
                    record,
                    assessment.evidence,
                )

                verify_current()

                record = record_staged(
                    connection,
                    staged,
                )

                return result(
                    ArchiveExecutionState.ADVANCED,
                    "Verified partial staging resumed",
                )

            if action == ReconciliationAction.RESUME_PUBLICATION:

                staged = StagedCopy(
                    operation_id=operation_id,
                    temporary_name=plan.temporary_name,
                    sha256=plan.expected_sha256,
                    source_path=path,
                    source_snapshot=plan.source_snapshot,
                    staged_snapshot=record.event.snapshot,
                )

                published = publish_staged_copy(
                    handle,
                    staged,
                    plan.destination_filename,
                )

                verify_current()

                record = record_published(
                    connection,
                    published,
                )

                return result(
                    ArchiveExecutionState.ADVANCED,
                    "Verified publication recorded",
                )

            if action in (
                ReconciliationAction.VERIFY_STAGED,
                ReconciliationAction.VERIFY_PUBLISHED,
            ):

                recovered = recover_archive_event(
                    connection,
                    handle,
                    operation_id,
                    source_root=root,
                )

                record = recovered.record

                if not recovered.recovered:

                    return result(
                        ArchiveExecutionState.WAIT,
                        "Archive recovery must be reassessed",
                    )

                return result(
                    ArchiveExecutionState.ADVANCED,
                    "Missing journal event recovered",
                )

            if action == ReconciliationAction.CONFIRM_PUBLISHED:

                location = register_archive_location(
                    connection,
                    handle,
                    operation_id,
                )

                return result(
                    ArchiveExecutionState.COMPLETE,
                    "Verified archive location registered",
                )

            raise ArchiveExecutionError(
                "Unsupported archive execution action"
            )

    except ArchiveExecutionWait as error:

        return result(
            ArchiveExecutionState.WAIT,
            str(error),
        )

    except (
        ArchiveExecutionError,
        ArchivePreparationError,
        ArchiveAssessmentError,
        ArchiveJournalConflict,
        ArchiveRecoveryError,
        ArchiveDurabilityError,
        ArchiveLocationConflict,
        CopyVerificationError,
    ) as error:

        return result(
            ArchiveExecutionState.REVIEW,
            str(error),
        )

    except (
        FileChangedError,
        VolumeAccessError,
        OSError,
        sqlite3.Error,
    ):

        return result(
            ArchiveExecutionState.WAIT,
            "Archive execution temporarily unavailable",
        )
