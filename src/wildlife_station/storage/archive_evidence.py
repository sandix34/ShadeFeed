"""Read-only inspection of physical archive evidence."""

import os
import re
import stat

from dataclasses import dataclass
from enum import Enum
from uuid import UUID

from ..ingestion.file_snapshot import FileSnapshot

from .archive_journal import ArchivePlan
from .archive_publication import _validate_final_name
from .verified_copy import (
    CopyVerificationError,
    _snapshot,
    _hash_descriptor,
)
from .volume_access import (
    VerifiedVolumeHandle,
    read_descriptor_mount_id,
)


class EvidenceState(str, Enum):

    MISSING = "MISSING"
    VERIFIED = "VERIFIED"
    SIZE_MISMATCH = "SIZE_MISMATCH"
    HASH_MISMATCH = "HASH_MISMATCH"
    UNSAFE = "UNSAFE"
    CHANGED = "CHANGED"
    UNAVAILABLE = "UNAVAILABLE"


@dataclass(frozen=True)
class FileEvidence:

    name: str
    state: EvidenceState
    reason: str
    snapshot: FileSnapshot | None = None
    sha256: str | None = None
    link_count: int | None = None


@dataclass(frozen=True)
class ArchiveEvidence:

    temporary: FileEvidence
    final: FileEvidence

    @property
    def same_inode(self):
        """Check whether both verified names share one file."""

        first = self.temporary
        second = self.final

        return (
            first.state == EvidenceState.VERIFIED
            and second.state == EvidenceState.VERIFIED
            and first.snapshot is not None
            and first.snapshot == second.snapshot
            and first.link_count == second.link_count == 2
        )


def _inspect_file(
    handle,
    name,
    expected_sha256,
    expected_size,
):
    """Inspect one expected file using the protected directory."""

    directory_fd = handle.fileno()

    def result(
        state,
        reason,
        snapshot=None,
        sha256=None,
        link_count=None,
    ):
        return FileEvidence(
            name=name,
            state=state,
            reason=reason,
            snapshot=snapshot,
            sha256=sha256,
            link_count=link_count,
        )

    try:
        initial = os.stat(
            name,
            dir_fd=directory_fd,
            follow_symlinks=False,
        )

    except FileNotFoundError:
        return result(
            EvidenceState.MISSING,
            "Expected file is absent",
        )

    except OSError:
        return result(
            EvidenceState.UNAVAILABLE,
            "File metadata cannot be inspected",
        )

    if not stat.S_ISREG(initial.st_mode):
        return result(
            EvidenceState.UNSAFE,
            "Expected name is not a regular file",
        )

    try:
        fd = os.open(
            name,
            os.O_RDONLY
            | os.O_NOFOLLOW
            | os.O_NONBLOCK
            | os.O_CLOEXEC,
            dir_fd=directory_fd,
        )

    except FileNotFoundError:
        return result(
            EvidenceState.CHANGED,
            "File disappeared before opening",
        )

    except OSError:
        return result(
            EvidenceState.UNAVAILABLE,
            "File cannot be opened safely",
        )

    try:
        opened = os.fstat(fd)

        if not stat.S_ISREG(opened.st_mode):
            return result(
                EvidenceState.UNSAFE,
                "Opened file is not a regular file",
            )

        before = _snapshot(opened)

        if (
            before != _snapshot(initial)
            or opened.st_nlink != initial.st_nlink
        ):
            return result(
                EvidenceState.CHANGED,
                "File changed before inspection",
            )

        if (
            before.device != os.fstat(directory_fd).st_dev
            or read_descriptor_mount_id(fd)
            != handle.report.mount.mount_id
        ):
            return result(
                EvidenceState.UNSAFE,
                "File belongs to an unexpected mount",
            )

        digest = None

        if before.size != expected_size:
            state = EvidenceState.SIZE_MISMATCH
            reason = "File size differs from expected content"

        else:
            digest = _hash_descriptor(fd, expected_size)

            if digest != expected_sha256:
                state = EvidenceState.HASH_MISMATCH
                reason = "File SHA-256 differs from expected content"

            else:
                state = EvidenceState.VERIFIED
                reason = "File size and SHA-256 verified"

        current = os.stat(
            name,
            dir_fd=directory_fd,
            follow_symlinks=False,
        )

        after = os.fstat(fd)

        if (
            not stat.S_ISREG(current.st_mode)
            or _snapshot(current) != before
            or _snapshot(after) != before
            or current.st_nlink != opened.st_nlink
            or after.st_nlink != opened.st_nlink
        ):
            return result(
                EvidenceState.CHANGED,
                "File changed during inspection",
            )

        return result(
            state,
            reason,
            snapshot=before,
            sha256=digest,
            link_count=opened.st_nlink,
        )

    except (FileNotFoundError, CopyVerificationError):
        return result(
            EvidenceState.CHANGED,
            "File changed during content verification",
        )

    except (OSError, ValueError):
        return result(
            EvidenceState.UNAVAILABLE,
            "Content verification could not be completed",
        )

    finally:
        os.close(fd)


def _recheck_file(handle, evidence):
    """Recheck observed names after inspecting both files."""

    if evidence.state not in (
        EvidenceState.MISSING,
        EvidenceState.VERIFIED,
        EvidenceState.SIZE_MISMATCH,
        EvidenceState.HASH_MISMATCH,
    ):
        return evidence

    try:
        current = os.stat(
            evidence.name,
            dir_fd=handle.fileno(),
            follow_symlinks=False,
        )

    except FileNotFoundError:

        if evidence.state == EvidenceState.MISSING:
            return evidence

        return FileEvidence(
            name=evidence.name,
            state=EvidenceState.CHANGED,
            reason="File disappeared after inspection",
        )

    except OSError:
        return FileEvidence(
            name=evidence.name,
            state=EvidenceState.UNAVAILABLE,
            reason="Final metadata check failed",
        )

    if (
        evidence.state == EvidenceState.MISSING
        or not stat.S_ISREG(current.st_mode)
        or _snapshot(current) != evidence.snapshot
        or current.st_nlink != evidence.link_count
    ):
        return FileEvidence(
            name=evidence.name,
            state=EvidenceState.CHANGED,
            reason="File evidence changed after inspection",
        )

    return evidence


def inspect_archive_evidence(handle, plan):
    """Inspect temporary and final names without changing them."""

    if not isinstance(handle, VerifiedVolumeHandle):
        raise ValueError("Protected volume handle required")

    if not isinstance(plan, ArchivePlan):
        raise ValueError("Archive plan required")

    if str(UUID(plan.operation_id)) != plan.operation_id:
        raise ValueError("Invalid archive operation ID")

    _validate_final_name(plan.destination_filename)

    if (
        not isinstance(plan.expected_sha256, str)
        or re.fullmatch(
            r"[0-9a-f]{64}",
            plan.expected_sha256,
        ) is None
        or type(plan.expected_size_bytes) is not int
        or plan.expected_size_bytes <= 0
    ):
        raise ValueError("Invalid expected content identity")

    handle.revalidate()

    temporary = _inspect_file(
        handle,
        plan.temporary_name,
        plan.expected_sha256,
        plan.expected_size_bytes,
    )

    final = _inspect_file(
        handle,
        plan.destination_filename,
        plan.expected_sha256,
        plan.expected_size_bytes,
    )

    handle.revalidate()

    temporary = _recheck_file(handle, temporary)
    final = _recheck_file(handle, final)

    handle.revalidate()

    return ArchiveEvidence(
        temporary=temporary,
        final=final,
    )