"""Synchronize verified archive evidence before journal recovery."""

import os
import stat

from dataclasses import dataclass

from .archive_assessment import ArchiveAssessment

from .archive_evidence import (
    ArchiveEvidence,
    inspect_archive_evidence,
)

from .archive_reconciliation import (
    ReconciliationAction,
    assess_archive_reconciliation,
)

from .verified_copy import (
    CopyVerificationError,
    _snapshot,
    _hash_descriptor,
)

from .volume_access import (
    VerifiedVolumeHandle,
    read_descriptor_mount_id,
)


class ArchiveDurabilityError(RuntimeError):
    """Raised when recovered archive durability is uncertain."""


@dataclass(frozen=True)
class ArchiveDurabilityProof:

    assessment: ArchiveAssessment
    evidence: ArchiveEvidence


def _verify_binding(handle, assessment):
    """Confirm that the original verified mount is still present."""

    report = handle.revalidate()

    if (
        report.identity is None
        or report.mount is None
        or report.identity.filesystem_uuid
        != assessment.filesystem_uuid
        or report.mount.mount_id != assessment.mount_id
        or report.mount.device != assessment.device
        or report.identity.topology.device
        != assessment.device
    ):
        raise ArchiveDurabilityError(
            "Archive volume differs from assessed volume"
        )

    return report


def _verify_descriptor(fd, directory_fd, handle, evidence):
    """Confirm that the open file still matches physical evidence."""

    info = os.fstat(fd)

    if not stat.S_ISREG(info.st_mode):
        raise ArchiveDurabilityError(
            "Recovered file is not a regular file"
        )

    snapshot = _snapshot(info)

    if (
        snapshot != evidence.snapshot
        or info.st_nlink != evidence.link_count
        or snapshot.device != os.fstat(directory_fd).st_dev
        or read_descriptor_mount_id(fd)
        != handle.report.mount.mount_id
    ):
        raise ArchiveDurabilityError(
            "Recovered file identity changed"
        )

    return snapshot


def synchronize_recovered_archive(handle, assessment):
    """Synchronize recovered evidence without changing the catalog."""

    if not isinstance(handle, VerifiedVolumeHandle):
        raise ValueError("Protected volume handle required")

    if not isinstance(assessment, ArchiveAssessment):
        raise ValueError("Bound archive assessment required")

    allowed_actions = (
        ReconciliationAction.VERIFY_STAGED,
        ReconciliationAction.VERIFY_PUBLISHED,
    )

    if assessment.decision.action not in allowed_actions:
        raise ArchiveDurabilityError(
            "Operation does not require evidence recovery"
        )

    record = assessment.record
    plan = record.plan

    _verify_binding(handle, assessment)

    current = inspect_archive_evidence(
        handle,
        plan,
    )

    if current != assessment.evidence:
        raise ArchiveDurabilityError(
            "Archive evidence changed before synchronization"
        )

    decision = assess_archive_reconciliation(
        record,
        current,
    )

    if decision != assessment.decision:
        raise ArchiveDurabilityError(
            "Recovery decision is inconsistent"
        )

    directory_fd = handle.fileno()

    try:
        fd = os.open(
            plan.temporary_name,
            os.O_RDONLY
            | os.O_NOFOLLOW
            | os.O_NONBLOCK
            | os.O_CLOEXEC,
            dir_fd=directory_fd,
        )

    except OSError as error:
        raise ArchiveDurabilityError(
            "Unable to open recovered archive file"
        ) from error

    try:
        _verify_descriptor(
            fd,
            directory_fd,
            handle,
            current.temporary,
        )

        digest = _hash_descriptor(
            fd,
            plan.expected_size_bytes,
        )

        if digest != plan.expected_sha256:
            raise ArchiveDurabilityError(
                "Recovered content hash mismatch"
            )

        _verify_descriptor(
            fd,
            directory_fd,
            handle,
            current.temporary,
        )

        _verify_binding(handle, assessment)

        os.fsync(fd)
        os.fsync(directory_fd)

        _verify_binding(handle, assessment)

        verified = inspect_archive_evidence(
            handle,
            plan,
        )

        if verified != current:
            raise ArchiveDurabilityError(
                "Archive evidence changed during synchronization"
            )

        _verify_descriptor(
            fd,
            directory_fd,
            handle,
            verified.temporary,
        )

        _verify_binding(handle, assessment)

        return ArchiveDurabilityProof(
            assessment=assessment,
            evidence=verified,
        )

    except (
        OSError,
        ValueError,
        CopyVerificationError,
    ) as error:

        raise ArchiveDurabilityError(
            "Archive durability verification failed"
        ) from error

    finally:
        os.close(fd)