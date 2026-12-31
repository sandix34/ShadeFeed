"""Calculate content hashes for unchanged original recordings."""

import hashlib
import os
import stat

from dataclasses import dataclass
from pathlib import Path

from ..ingestion.file_snapshot import (
    FileSnapshot,
    FileChangedError,
    inspect_file,
)


CHUNK_SIZE = 1024 * 1024


@dataclass(frozen=True)
class ContentIdentity:
    sha256: str
    snapshot: FileSnapshot


def _descriptor_snapshot(fd):
    """Inspect the identity of an open file descriptor."""

    info = os.fstat(fd)

    if not stat.S_ISREG(info.st_mode):
        raise ValueError("Not a regular file")

    return FileSnapshot(
        device=info.st_dev,
        inode=info.st_ino,
        size=info.st_size,
        mtime_ns=info.st_mtime_ns,
        ctime_ns=info.st_ctime_ns,
    )


def calculate_content_identity(path, expected_snapshot):
    """Hash a nonempty file matching the expected snapshot."""

    path = Path(path)

    if not path.is_absolute() or ".." in path.parts:
        raise ValueError("Invalid recording path")

    if not isinstance(expected_snapshot, FileSnapshot):
        raise ValueError("Missing expected snapshot")

    if expected_snapshot.size <= 0:
        raise ValueError("Cannot identify an empty recording")

    if inspect_file(path) != expected_snapshot:
        raise FileChangedError("File changed before hashing")

    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK

    fd = os.open(path, flags)

    try:
        if _descriptor_snapshot(fd) != expected_snapshot:
            raise FileChangedError(
                "File changed before reading"
            )

        digest = hashlib.sha256()
        remaining = expected_snapshot.size

        while remaining > 0:
            chunk = os.read(
                fd,
                min(CHUNK_SIZE, remaining),
            )

            if not chunk:
                raise FileChangedError(
                    "File truncated during hashing"
                )

            digest.update(chunk)
            remaining -= len(chunk)

        if os.read(fd, 1):
            raise FileChangedError(
                "File grew during hashing"
            )

        if _descriptor_snapshot(fd) != expected_snapshot:
            raise FileChangedError(
                "File changed during hashing"
            )

        if inspect_file(path) != expected_snapshot:
            raise FileChangedError(
                "File replaced during hashing"
            )

        return ContentIdentity(
            sha256=digest.hexdigest(),
            snapshot=expected_snapshot,
        )

    finally:
        os.close(fd)
