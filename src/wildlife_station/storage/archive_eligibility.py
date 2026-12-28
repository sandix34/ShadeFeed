"""Conservative eligibility assessment for archive candidates."""

import sqlite3

from dataclasses import dataclass, replace
from enum import Enum
from pathlib import Path

from ..ingestion.file_snapshot import (
    FileSnapshot,
    FileChangedError,
    inspect_file,
)

from ..ingestion.transfer_evidence import (
    FileTransferEvidence,
    TransferEvidenceIndex,
    build_transfer_evidence_index,
    DEFAULT_INCOMING_ROOT,
    DEFAULT_FTP_DIRECTORY,
    DEFAULT_FTP_USERNAME,
)

from ..ingestion.qualification_policy import TransferEvidence

from .qualification_reader import (
    QualificationObservation,
    StorageQualificationState,
    read_latest_qualification,
    assess_qualification,
)


class ArchiveEligibilityState(str, Enum):

    CANDIDATE = "CANDIDATE"
    PENDING = "PENDING"
    UNCERTAIN = "UNCERTAIN"
    REVIEW = "REVIEW"
    CONFLICT = "CONFLICT"
    CHANGED = "CHANGED"
    UNAVAILABLE = "UNAVAILABLE"


@dataclass(frozen=True)
class ArchiveEligibility:

    path: Path
    state: ArchiveEligibilityState
    reason: str
    snapshot: FileSnapshot | None = None
    observation: QualificationObservation | None = None
    transfer: FileTransferEvidence | None = None


def _validate_candidate_path(path, root):
    """Require a recording directly inside the configured root."""

    path = Path(path)
    root = Path(root)

    if (
        not root.is_absolute()
        or not path.is_absolute()
        or ".." in root.parts
        or ".." in path.parts
        or path.parent != root
        or path.name.startswith(".")
        or path.suffix.lower() != ".mp4"
    ):
        raise ValueError("Invalid archive candidate path")

    return path


def assess_archive_candidate(
    path,
    snapshot,
    observation,
    transfer_index,
):
    """Assess candidate evidence without reading or changing files."""

    if not isinstance(transfer_index, TransferEvidenceIndex):
        raise ValueError("Transfer evidence index required")

    if not isinstance(snapshot, FileSnapshot):
        raise ValueError("File snapshot required")

    if (
        observation is not None
        and not isinstance(
            observation,
            QualificationObservation,
        )
    ):
        raise ValueError("Invalid qualification observation")

    path = _validate_candidate_path(
        path,
        transfer_index.incoming_root,
    )

    def result(state, reason, transfer=None):

        return ArchiveEligibility(
            path=path,
            state=state,
            reason=reason,
            snapshot=snapshot,
            observation=observation,
            transfer=transfer,
        )

    if not transfer_index.caught_up:

        return result(
            ArchiveEligibilityState.PENDING,
            "Transfer correlation has not caught up",
        )

    transfer = transfer_index.lookup(path)

    if (
        not isinstance(transfer, FileTransferEvidence)
        or not isinstance(
            transfer.evidence,
            TransferEvidence,
        )
    ):
        raise ValueError("Invalid current transfer evidence")

    if transfer.evidence == TransferEvidence.IN_PROGRESS:

        return result(
            ArchiveEligibilityState.PENDING,
            "Current transfer is still in progress",
            transfer,
        )

    qualification = assess_qualification(
        path,
        snapshot,
        observation,
    )

    if qualification.state != (
        StorageQualificationState.QUALIFIED
    ):
        return result(
            ArchiveEligibilityState(
                qualification.state.value
            ),
            qualification.reason,
            transfer,
        )

    if transfer.evidence != TransferEvidence.SUCCESS:

        return result(
            ArchiveEligibilityState.CONFLICT,
            "Current transfer evidence is not SUCCESS",
            transfer,
        )

    if (
        type(transfer.received_bytes) is not int
        or type(transfer.start_event_id) is not int
        or type(transfer.outcome_event_id) is not int
        or transfer.received_bytes != snapshot.size
        or transfer.start_event_id
        != observation.start_event_id
        or transfer.outcome_event_id
        != observation.outcome_event_id
    ):
        return result(
            ArchiveEligibilityState.CONFLICT,
            "Current transfer references or size differ",
            transfer,
        )

    return result(
        ArchiveEligibilityState.CANDIDATE,
        "Current qualification and transfer evidence agree",
        transfer,
    )


def inspect_archive_candidate(
    connection,
    path,
    *,
    incoming_root=DEFAULT_INCOMING_ROOT,
    ftp_directory=DEFAULT_FTP_DIRECTORY,
    ftp_username=DEFAULT_FTP_USERNAME,
):
    """Inspect fresh candidate evidence using read-only ingestion data."""

    root = Path(incoming_root)

    path = _validate_candidate_path(
        path,
        root,
    )

    if connection.in_transaction:
        raise ValueError("An active transaction already exists")

    if connection.execute(
        "PRAGMA query_only"
    ).fetchone()[0] != 1:
        raise ValueError("Read-only ingestion connection required")

    def build_index():

        return build_transfer_evidence_index(
            connection,
            incoming_root=root,
            ftp_directory=ftp_directory,
            ftp_username=ftp_username,
        )

    try:

        if (
            root.resolve(strict=True) != root
            or path.resolve(strict=True) != path
        ):
            return ArchiveEligibility(
                path=path,
                state=ArchiveEligibilityState.REVIEW,
                reason="Unexpected source path redirection",
            )

        try:
            snapshot = inspect_file(path)

        except ValueError:
            return ArchiveEligibility(
                path=path,
                state=ArchiveEligibilityState.REVIEW,
                reason="Source is not a regular recording file",
            )

        index = build_index()

        observation = read_latest_qualification(
            connection,
            path,
        )

        candidate = assess_archive_candidate(
            path,
            snapshot,
            observation,
            index,
        )

        if candidate.state != ArchiveEligibilityState.CANDIDATE:
            return candidate

        latest_observation = read_latest_qualification(
            connection,
            path,
        )

        latest_index = build_index()

        try:
            latest_snapshot = inspect_file(path)

        except ValueError:
            return replace(
                candidate,
                state=ArchiveEligibilityState.CHANGED,
                reason="Source file type changed during inspection",
            )

        if (
            latest_observation != observation
            or latest_index != index
            or path.resolve(strict=True) != path
            or latest_snapshot != snapshot
        ):
            return replace(
                candidate,
                state=ArchiveEligibilityState.CHANGED,
                reason="Candidate evidence changed during inspection",
            )

        return candidate

    except FileChangedError:

        return ArchiveEligibility(
            path=path,
            state=ArchiveEligibilityState.CHANGED,
            reason="Recording changed during inspection",
        )

    except (OSError, sqlite3.Error):

        return ArchiveEligibility(
            path=path,
            state=ArchiveEligibilityState.UNAVAILABLE,
            reason="Candidate evidence could not be inspected",
        )