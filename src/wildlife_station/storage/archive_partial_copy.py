"""Append-only recovery of a verified partial archive staging file."""

import os
import re
import stat

from pathlib import Path
from uuid import UUID

from ..ingestion.file_snapshot import (
    FileSnapshot,
    FileChangedError,
    inspect_file,
)
from .archive_journal import ArchiveJournalRecord, ArchiveState
from .archive_evidence import ArchiveEvidence, EvidenceState
from .archive_publication import _validate_final_name
from .content_identity import CHUNK_SIZE, ContentIdentity
from .verified_copy import (
    CopyVerificationError,
    StagedCopy,
    _snapshot,
    _write_all,
    _hash_descriptor,
)
from .volume_access import (
    VerifiedVolumeHandle,
    read_descriptor_mount_id,
)


def _verify_directory(fd):
    info = os.fstat(fd)

    if (
        not stat.S_ISDIR(info.st_mode)
        or info.st_uid != os.geteuid()
        or info.st_mode & 0o022
    ):
        raise CopyVerificationError(
            "Archive directory is not exclusively controlled"
        )


def _require_missing(directory_fd, name):
    try:
        os.stat(name, dir_fd=directory_fd, follow_symlinks=False)
    except FileNotFoundError:
        return

    raise CopyVerificationError("Final archive already exists")


def _verify_partial(handle, fd, name, expected):
    directory_fd = handle.fileno()
    opened = os.fstat(fd)
    current = os.stat(
        name, dir_fd=directory_fd, follow_symlinks=False
    )

    if (
        _snapshot(opened) != expected
        or _snapshot(current) != expected
        or opened.st_nlink != 1
        or current.st_nlink != 1
        or opened.st_uid != os.geteuid()
        or opened.st_mode & 0o022
        or opened.st_dev != os.fstat(directory_fd).st_dev
        or read_descriptor_mount_id(fd)
        != handle.report.mount.mount_id
    ):
        raise CopyVerificationError(
            "Partial archive identity is unsafe or changed"
        )


def _read_exact(fd, size):
    chunks = bytearray()

    while len(chunks) < size:
        chunk = os.read(fd, size - len(chunks))
        if not chunk:
            raise CopyVerificationError("Unexpected end of file")
        chunks.extend(chunk)

    return bytes(chunks)


def resume_partial_copy(handle, source_path, identity, record, evidence):
    """Resume a planned archive without overwriting existing bytes."""

    if not isinstance(handle, VerifiedVolumeHandle):
        raise ValueError("Protected volume handle required")
    if not isinstance(record, ArchiveJournalRecord):
        raise ValueError("Archive journal record required")
    if not isinstance(identity, ContentIdentity):
        raise ValueError("Content identity required")
    if not isinstance(evidence, ArchiveEvidence):
        raise ValueError("Archive evidence required")

    plan = record.plan
    event = record.event
    partial = evidence.temporary
    source_path = Path(source_path)

    if (
        str(UUID(plan.operation_id)) != plan.operation_id
        or event.state != ArchiveState.PLANNED
        or event.snapshot is not None
        or event.verified_sha256 is not None
        or not source_path.is_absolute()
        or ".." in source_path.parts
        or source_path.name != plan.source_relative_path
        or source_path.resolve(strict=True) != source_path
        or identity.snapshot != plan.source_snapshot
        or identity.sha256 != plan.expected_sha256
        or not isinstance(identity.snapshot, FileSnapshot)
        or not re.fullmatch(r"[0-9a-f]{64}", identity.sha256)
        or identity.snapshot.size != plan.expected_size_bytes
        or plan.expected_size_bytes <= 0
    ):
        raise CopyVerificationError("Invalid partial recovery evidence")

    _validate_final_name(plan.destination_filename)

    if (
        partial.name != plan.temporary_name
        or partial.state != EvidenceState.SIZE_MISMATCH
        or partial.link_count != 1
        or partial.sha256 is not None
        or not isinstance(partial.snapshot, FileSnapshot)
        or not 0 <= partial.snapshot.size < plan.expected_size_bytes
        or evidence.final.name != plan.destination_filename
        or evidence.final.state != EvidenceState.MISSING
    ):
        raise CopyVerificationError("Partial recovery is not safe")

    expected = identity.snapshot
    before = partial.snapshot
    remaining = expected.size - before.size

    handle.revalidate(required_bytes=remaining)

    directory_fd = handle.fileno()
    _verify_directory(directory_fd)
    _require_missing(directory_fd, plan.destination_filename)

    if inspect_file(source_path) != expected:
        raise FileChangedError("Original source changed")

    source_fd = os.open(
        source_path,
        os.O_RDONLY | os.O_NOFOLLOW
        | os.O_NONBLOCK | os.O_CLOEXEC,
    )

    try:
        if _snapshot(os.fstat(source_fd)) != expected:
            raise FileChangedError("Original source changed")

        if _hash_descriptor(source_fd, expected.size) != identity.sha256:
            raise CopyVerificationError("Original SHA-256 mismatch")

        destination_fd = os.open(
            plan.temporary_name,
            os.O_RDWR | os.O_APPEND | os.O_NOFOLLOW
            | os.O_NONBLOCK | os.O_CLOEXEC,
            dir_fd=directory_fd,
        )

        try:
            _verify_partial(
                handle, destination_fd, plan.temporary_name, before
            )

            if (
                before.device == expected.device
                and before.inode == expected.inode
            ):
                raise CopyVerificationError("Source and partial are identical")

            os.lseek(source_fd, 0, os.SEEK_SET)
            os.lseek(destination_fd, 0, os.SEEK_SET)

            prefix_remaining = before.size

            while prefix_remaining:
                size = min(CHUNK_SIZE, prefix_remaining)

                original = _read_exact(source_fd, size)
                existing = _read_exact(destination_fd, size)

                if original != existing:
                    raise CopyVerificationError(
                        "Partial archive differs from original prefix"
                    )

                prefix_remaining -= size

            handle.revalidate(required_bytes=remaining)

            _verify_directory(directory_fd)
            _require_missing(directory_fd, plan.destination_filename)
            _verify_partial(
                handle, destination_fd, plan.temporary_name, before
            )

            if (
                _snapshot(os.fstat(source_fd)) != expected
                or inspect_file(source_path) != expected
            ):
                raise FileChangedError("Original changed before append")

            os.lseek(source_fd, before.size, os.SEEK_SET)

            while remaining:
                chunk = _read_exact(
                    source_fd, min(CHUNK_SIZE, remaining)
                )
                _write_all(destination_fd, chunk)
                remaining -= len(chunk)

            if (
                os.read(source_fd, 1)
                or _snapshot(os.fstat(source_fd)) != expected
                or inspect_file(source_path) != expected
            ):
                raise FileChangedError("Original changed during append")

            os.fsync(destination_fd)

            staged = _snapshot(os.fstat(destination_fd))

            if staged.size != expected.size:
                raise CopyVerificationError("Recovered copy size mismatch")

            verified = _hash_descriptor(destination_fd, expected.size)

            if verified != identity.sha256:
                raise CopyVerificationError("Recovered SHA-256 mismatch")

            handle.revalidate()
            _verify_directory(directory_fd)
            _require_missing(directory_fd, plan.destination_filename)
            _verify_partial(
                handle, destination_fd, plan.temporary_name, staged
            )

            if inspect_file(source_path) != expected:
                raise FileChangedError("Original changed after verification")

            os.fsync(directory_fd)

            return StagedCopy(
                operation_id=plan.operation_id,
                temporary_name=plan.temporary_name,
                sha256=verified,
                source_path=source_path,
                source_snapshot=expected,
                staged_snapshot=staged,
            )

        finally:
            os.close(destination_fd)

    finally:
        os.close(source_fd)
