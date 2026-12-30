"""Synchronize physical evidence of an authorized archive cleanup."""

import os

from .archive_assessment import (
    ArchiveAssessmentError,
    _verify_volume_binding,
)

from .archive_durability import (
    ArchiveDurabilityError,
    _verify_descriptor,
)

from .archive_evidence import (
    ArchiveEvidence,
    inspect_archive_evidence,
)

from .archive_cleanup_policy import (
    ArchiveCleanupAction,
    assess_archive_cleanup,
)

from .verified_copy import (
    CopyVerificationError,
    _hash_descriptor,
)

from .volume_access import (
    VerifiedVolumeHandle,
    VolumeAccessError,
)


class ArchiveCleanupDurabilityError(RuntimeError):
    """Raised when durable cleanup evidence cannot be verified."""


def synchronize_removed_archive(
    handle,
    record,
    location,
    authorization,
    filesystem_uuid,
    *,
    expected_evidence,
):
    """Verify and synchronize the remaining final archive file."""

    if not isinstance(handle, VerifiedVolumeHandle):

        raise ValueError("Protected volume handle required")

    if not isinstance(expected_evidence, ArchiveEvidence):

        raise ValueError("Physical cleanup evidence required")

    plan = record.plan

    fd = None

    try:

        initial_report = _verify_volume_binding(
            handle, filesystem_uuid
        )

        def verify_volume():

            current = _verify_volume_binding(
                handle, filesystem_uuid
            )

            if (
                current.mount != initial_report.mount
                or current.identity != initial_report.identity
            ):

                raise ArchiveCleanupDurabilityError(
                    "Archive volume changed during cleanup synchronization"
                )

        current = inspect_archive_evidence(
            handle, plan
        )

        if current != expected_evidence:

            raise ArchiveCleanupDurabilityError(
                "Cleanup evidence changed before synchronization"
            )

        decision = assess_archive_cleanup(
            record,
            current,
            location,
            authorization,
        )

        if decision.action != ArchiveCleanupAction.VERIFY_REMOVED:

            raise ArchiveCleanupDurabilityError(
                "Authorized cleanup removal is not verified"
            )

        directory_fd = handle.fileno()

        fd = os.open(
            plan.destination_filename,
            os.O_RDONLY
            | os.O_NOFOLLOW
            | os.O_NONBLOCK
            | os.O_CLOEXEC,
            dir_fd=directory_fd,
        )

        _verify_descriptor(
            fd,
            directory_fd,
            handle,
            current.final,
        )

        digest = _hash_descriptor(
            fd, plan.expected_size_bytes
        )

        if digest != plan.expected_sha256:

            raise ArchiveCleanupDurabilityError(
                "Final archive content hash differs"
            )

        _verify_descriptor(
            fd,
            directory_fd,
            handle,
            current.final,
        )

        verify_volume()

        os.fsync(fd)
        os.fsync(directory_fd)

        verify_volume()

        verified = inspect_archive_evidence(
            handle, plan
        )

        if verified != current:

            raise ArchiveCleanupDurabilityError(
                "Cleanup evidence changed during synchronization"
            )

        final_decision = assess_archive_cleanup(
            record,
            verified,
            location,
            authorization,
        )

        if final_decision.action != (
            ArchiveCleanupAction.VERIFY_REMOVED
        ):

            raise ArchiveCleanupDurabilityError(
                "Cleanup decision changed during synchronization"
            )

        _verify_descriptor(
            fd,
            directory_fd,
            handle,
            verified.final,
        )

        verify_volume()

        return verified

    except (
        OSError,
        ValueError,
        ArchiveAssessmentError,
        ArchiveDurabilityError,
        CopyVerificationError,
        VolumeAccessError,
    ) as error:

        raise ArchiveCleanupDurabilityError(
            "Archive cleanup durability verification failed"
        ) from error

    finally:

        if fd is not None:

            os.close(fd)
