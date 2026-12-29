"""Conservative source verification before archival preparation."""

import sqlite3

from dataclasses import dataclass
from enum import Enum
from pathlib import Path

from ..ingestion.file_snapshot import (
    FileChangedError,
    inspect_file,
)

from ..ingestion.transfer_evidence import (
    DEFAULT_INCOMING_ROOT,
    DEFAULT_FTP_DIRECTORY,
    DEFAULT_FTP_USERNAME,
)

from .archive_eligibility import (
    ArchiveEligibility,
    ArchiveEligibilityState,
    inspect_archive_candidate,
)

from .content_identity import (
    ContentIdentity,
    calculate_content_identity,
)

from .ingestion_readiness import (
    IngestionReadiness,
    ReadinessState,
    assess_ingestion_readiness,
)

from .ingestion_source_identity import (
    IngestionSourceBinding,
    IngestionSourceError,
    open_bound_ingestion,
)


class ArchiveSourceState(str, Enum):

    READY = "READY"
    WAIT = "WAIT"
    REVIEW = "REVIEW"


@dataclass(frozen=True)
class ArchiveSourceAssessment:

    path: Path
    source_id: str
    state: ArchiveSourceState
    reason: str
    readiness: IngestionReadiness | None = None
    eligibility: ArchiveEligibility | None = None
    identity: ContentIdentity | None = None

    @property
    def ready(self):

        return self.state == ArchiveSourceState.READY


def _readiness_state(report):

    if report.state in (
        ReadinessState.INCONSISTENT,
        ReadinessState.UNSUPPORTED,
    ):
        return ArchiveSourceState.REVIEW

    return ArchiveSourceState.WAIT


def _eligibility_state(assessment):

    if assessment.state in (
        ArchiveEligibilityState.UNCERTAIN,
        ArchiveEligibilityState.REVIEW,
        ArchiveEligibilityState.CONFLICT,
    ):
        return ArchiveSourceState.REVIEW

    return ArchiveSourceState.WAIT


def assess_archive_source(
    binding,
    path,
    *,
    incoming_root=DEFAULT_INCOMING_ROOT,
    log_path=Path("/var/log/vsftpd.log"),
    ftp_directory=DEFAULT_FTP_DIRECTORY,
    ftp_username=DEFAULT_FTP_USERNAME,
):
    """Produce verified source evidence without changing stored data."""

    if not isinstance(binding, IngestionSourceBinding):
        raise ValueError("Ingestion source binding required")

    path = Path(path)
    root = Path(incoming_root)

    if (
        not path.is_absolute()
        or not root.is_absolute()
        or ".." in path.parts
        or ".." in root.parts
        or path.parent != root
        or path.name.startswith(".")
        or path.suffix.lower() != ".mp4"
    ):
        raise ValueError("Invalid archive source path")

    readiness = None
    eligibility = None

    def result(state, reason, identity=None):

        return ArchiveSourceAssessment(
            path=path,
            source_id=binding.source_id,
            state=state,
            reason=reason,
            readiness=readiness,
            eligibility=eligibility,
            identity=identity,
        )

    def inspect_candidate(connection):

        return inspect_archive_candidate(
            connection,
            path,
            incoming_root=root,
            ftp_directory=ftp_directory,
            ftp_username=ftp_username,
        )

    try:

        with open_bound_ingestion(binding) as db:

            initial_version = db.execute(
                "PRAGMA data_version"
            ).fetchone()[0]

            readiness = assess_ingestion_readiness(
                db, log_path
            )

            if not readiness.ready:

                return result(
                    _readiness_state(readiness),
                    readiness.reason,
                )

            initial_readiness = readiness

            eligibility = inspect_candidate(db)

            if eligibility.state != (
                ArchiveEligibilityState.CANDIDATE
            ):

                return result(
                    _eligibility_state(eligibility),
                    eligibility.reason,
                )

            if (
                eligibility.snapshot is None
                or eligibility.observation is None
                or eligibility.transfer is None
                or eligibility.snapshot.is_empty
            ):

                return result(
                    ArchiveSourceState.REVIEW,
                    "Incomplete archive candidate evidence",
                )

            initial_eligibility = eligibility

            try:

                identity = calculate_content_identity(
                    path,
                    eligibility.snapshot,
                )

            except ValueError:

                return result(
                    ArchiveSourceState.WAIT,
                    "Recording cannot be safely identified",
                )

            if (
                identity.snapshot
                != initial_eligibility.snapshot
            ):

                return result(
                    ArchiveSourceState.REVIEW,
                    "Content identity does not match candidate",
                )

            eligibility = inspect_candidate(db)

            if eligibility.state != (
                ArchiveEligibilityState.CANDIDATE
            ):

                return result(
                    _eligibility_state(eligibility),
                    eligibility.reason,
                )

            readiness = assess_ingestion_readiness(
                db, log_path
            )

            if not readiness.ready:

                return result(
                    _readiness_state(readiness),
                    readiness.reason,
                )

            final_version = db.execute(
                "PRAGMA data_version"
            ).fetchone()[0]

            if (
                eligibility != initial_eligibility
                or readiness != initial_readiness
                or initial_version != final_version
            ):

                return result(
                    ArchiveSourceState.WAIT,
                    "Ingestion evidence changed during verification",
                )

            if (
                path.resolve(strict=True) != path
                or inspect_file(path) != identity.snapshot
            ):

                return result(
                    ArchiveSourceState.WAIT,
                    "Recording changed after identification",
                )

            return result(
                ArchiveSourceState.READY,
                "Source identity and current evidence verified",
                identity=identity,
            )

    except IngestionSourceError:

        return result(
            ArchiveSourceState.REVIEW,
            "Ingestion source identity cannot be verified",
        )

    except FileChangedError:

        return result(
            ArchiveSourceState.WAIT,
            "Recording changed during identification",
        )

    except (OSError, sqlite3.Error):

        return result(
            ArchiveSourceState.WAIT,
            "Source verification temporarily unavailable",
        )
