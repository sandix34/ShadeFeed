"""Verified recording copies using a protected volume descriptor."""

import hashlib
import os
import re
import stat

from dataclasses import dataclass
from pathlib import Path
from uuid import UUID

from ..ingestion.file_snapshot import (
    FileSnapshot,
    FileChangedError,
    inspect_file,
)

from .content_identity import (
    CHUNK_SIZE,
    ContentIdentity,
)

from .volume_access import VerifiedVolumeHandle


class CopyVerificationError(RuntimeError):
    """Raised when a staged recording copy cannot be verified."""


@dataclass(frozen=True)
class StagedCopy:
    operation_id: str
    temporary_name: str
    sha256: str
    source_path: Path
    source_snapshot: FileSnapshot
    staged_snapshot: FileSnapshot


def _snapshot(info):
    """Build a snapshot for a regular file."""

    if not stat.S_ISREG(info.st_mode):
        raise CopyVerificationError("Not a regular file")

    return FileSnapshot(
        device=info.st_dev,
        inode=info.st_ino,
        size=info.st_size,
        mtime_ns=info.st_mtime_ns,
        ctime_ns=info.st_ctime_ns,
    )


def _write_all(fd, data):
    """Write all bytes, including when os.write performs short writes."""

    remaining = memoryview(data)

    while remaining:
        written = os.write(fd, remaining)

        if written <= 0:
            raise OSError("Incomplete destination write")

        remaining = remaining[written:]


def _hash_descriptor(fd, expected_size):
    """Hash exactly the expected file size."""

    os.lseek(fd, 0, os.SEEK_SET)

    digest = hashlib.sha256()
    remaining = expected_size

    while remaining > 0:
        chunk = os.read(
            fd,
            min(CHUNK_SIZE, remaining),
        )

        if not chunk:
            raise CopyVerificationError(
                "Staged file is truncated"
            )

        digest.update(chunk)
        remaining -= len(chunk)

    if os.read(fd, 1):
        raise CopyVerificationError(
            "Staged file exceeds expected size"
        )

    return digest.hexdigest()


def stage_recording_copy(
    handle,
    source_path,
    identity,
    operation_id,
):
    """Copy original content to an exclusive temporary file."""

    if not isinstance(handle, VerifiedVolumeHandle):
        raise ValueError("Protected volume handle required")

    if (
        not isinstance(operation_id, str)
        or str(UUID(operation_id)) != operation_id
    ):
        raise ValueError("Invalid archive operation ID")

    source_path = Path(source_path)

    if (
        not source_path.is_absolute()
        or ".." in source_path.parts
    ):
        raise ValueError("Invalid source recording path")

    if not isinstance(identity, ContentIdentity):
        raise ValueError("Missing content identity")

    expected = identity.snapshot

    if (
        not isinstance(expected, FileSnapshot)
        or expected.size <= 0
    ):
        raise ValueError("Invalid source file snapshot")

    if (
        not isinstance(identity.sha256, str)
        or re.fullmatch(
            r"[0-9a-f]{64}", identity.sha256
        ) is None
    ):
        raise ValueError("Invalid content hash")

    handle.revalidate(
        required_bytes=expected.size
    )

    directory_fd = handle.fileno()

    temporary_name = (
        f".shadefeed-{operation_id}.part"
    )

    if inspect_file(source_path) != expected:
        raise FileChangedError(
            "Source changed before copy"
        )

    source_fd = os.open(
        source_path,
        os.O_RDONLY | os.O_NOFOLLOW
        | os.O_NONBLOCK | os.O_CLOEXEC,
    )

    try:
        if _snapshot(os.fstat(source_fd)) != expected:
            raise FileChangedError(
                "Source changed before reading"
            )

        destination_fd = os.open(
            temporary_name,
            os.O_RDWR | os.O_CREAT | os.O_EXCL
            | os.O_NOFOLLOW | os.O_CLOEXEC,
            0o600,
            dir_fd=directory_fd,
        )

        try:
            digest = hashlib.sha256()
            remaining = expected.size

            while remaining > 0:

                chunk = os.read(
                    source_fd,
                    min(CHUNK_SIZE, remaining),
                )

                if not chunk:
                    raise FileChangedError(
                        "Source truncated during copy"
                    )

                _write_all(destination_fd, chunk)

                digest.update(chunk)
                remaining -= len(chunk)

            if os.read(source_fd, 1):
                raise FileChangedError(
                    "Source grew during copy"
                )

            if _snapshot(os.fstat(source_fd)) != expected:
                raise FileChangedError(
                    "Source changed during copy"
                )

            if digest.hexdigest() != identity.sha256:
                raise CopyVerificationError(
                    "Source hash does not match expected content"
                )

            staged = _snapshot(
                os.fstat(destination_fd)
            )

            if staged.size != expected.size:
                raise CopyVerificationError(
                    "Staged file size mismatch"
                )

            if staged.device != os.fstat(directory_fd).st_dev:
                raise CopyVerificationError(
                    "Staged file is on an unexpected device"
                )

            os.fsync(destination_fd)

            verified_hash = _hash_descriptor(
                destination_fd,
                expected.size,
            )

            if verified_hash != identity.sha256:
                raise CopyVerificationError(
                    "Staged file hash mismatch"
                )

            if _snapshot(os.fstat(destination_fd)) != staged:
                raise CopyVerificationError(
                    "Staged file changed during verification"
                )

            if inspect_file(source_path) != expected:
                raise FileChangedError(
                    "Source replaced during verification"
                )

            handle.revalidate()

            current = _snapshot(
                os.stat(
                    temporary_name,
                    dir_fd=directory_fd,
                    follow_symlinks=False,
                )
            )

            if current != staged:
                raise CopyVerificationError(
                    "Staged pathname no longer matches file"
                )

            os.fsync(directory_fd)

            return StagedCopy(
                operation_id=operation_id,
                temporary_name=temporary_name,
                sha256=verified_hash,
                source_path=source_path,
                source_snapshot=expected,
                staged_snapshot=staged,
            )

        finally:
            os.close(destination_fd)

    finally:
        os.close(source_fd)
