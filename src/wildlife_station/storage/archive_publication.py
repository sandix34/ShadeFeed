"""Publish a verified staged recording without overwriting files."""

import os
import re

from dataclasses import dataclass
from pathlib import Path
from uuid import UUID

from ..ingestion.file_snapshot import FileSnapshot

from .verified_copy import (
    StagedCopy,
    CopyVerificationError,
    _snapshot,
    _hash_descriptor,
)

from .volume_access import (
    VerifiedVolumeHandle,
    read_descriptor_mount_id,
)


@dataclass(frozen=True)
class PublishedCopy:
    operation_id: str
    temporary_name: str
    final_name: str
    sha256: str
    published_snapshot: FileSnapshot


def _validate_final_name(name):
    """Allow only an ordinary MP4 filename in the opened directory."""

    if (
        not isinstance(name, str)
        or not name
        or name.startswith(".")
        or "/" in name
        or "\\" in name
        or "\x00" in name
        or Path(name).suffix.lower() != ".mp4"
    ):
        raise ValueError("Invalid archive filename")


def _same_content_snapshot(first, second):
    """Compare file identity while allowing hard-link ctime changes."""

    return (
        first.device == second.device
        and first.inode == second.inode
        and first.size == second.size
        and first.mtime_ns == second.mtime_ns
    )


def _inspect_relative_file(directory_fd, name):

    return _snapshot(
        os.stat(
            name,
            dir_fd=directory_fd,
            follow_symlinks=False,
        )
    )


def publish_staged_copy(handle, staged, final_name):
    """Publish a verified staged file using an exclusive hard link."""

    if not isinstance(handle, VerifiedVolumeHandle):
        raise ValueError("Protected volume handle required")

    if not isinstance(staged, StagedCopy):
        raise ValueError("Missing staged copy")

    _validate_final_name(final_name)

    if (
        not isinstance(staged.operation_id, str)
        or str(UUID(staged.operation_id)) != staged.operation_id
        or staged.temporary_name
        != f".shadefeed-{staged.operation_id}.part"
    ):
        raise ValueError("Invalid staging operation identity")

    if (
        not isinstance(staged.sha256, str)
        or re.fullmatch(r"[0-9a-f]{64}", staged.sha256) is None
        or not isinstance(staged.staged_snapshot, FileSnapshot)
        or not isinstance(staged.source_snapshot, FileSnapshot)
        or staged.staged_snapshot.size <= 0
        or staged.staged_snapshot.size
        != staged.source_snapshot.size
    ):
        raise ValueError("Invalid staged content identity")

    handle.revalidate()

    directory_fd = handle.fileno()

    fd = os.open(
        staged.temporary_name,
        os.O_RDONLY | os.O_NOFOLLOW
        | os.O_NONBLOCK | os.O_CLOEXEC,
        dir_fd=directory_fd,
    )

    try:
        info = os.fstat(fd)
        before = _snapshot(info)

        if (
            before != staged.staged_snapshot
            or info.st_nlink != 1
        ):
            raise CopyVerificationError(
                "Staged file identity has changed"
            )

        if (
            before.device != os.fstat(directory_fd).st_dev
            or read_descriptor_mount_id(fd)
            != handle.report.mount.mount_id
        ):
            raise CopyVerificationError(
                "Staged file belongs to an unexpected mount"
            )

        digest = _hash_descriptor(fd, before.size)

        if digest != staged.sha256:
            raise CopyVerificationError(
                "Staged file hash no longer matches"
            )

        handle.revalidate()

        if (
            _snapshot(os.fstat(fd)) != before
            or _inspect_relative_file(
                directory_fd,
                staged.temporary_name,
            ) != before
        ):
            raise CopyVerificationError(
                "Staged file changed before publication"
            )

        os.link(
            f"/proc/self/fd/{fd}",
            final_name,
            dst_dir_fd=directory_fd,
            follow_symlinks=True,
        )

        published_info = os.fstat(fd)
        published = _snapshot(published_info)

        if (
            not _same_content_snapshot(before, published)
            or published_info.st_nlink != 2
        ):
            raise CopyVerificationError(
                "Unexpected file identity after publication"
            )

        if _hash_descriptor(fd, published.size) != staged.sha256:
            raise CopyVerificationError(
                "Published content hash mismatch"
            )

        os.fsync(fd)
        os.fsync(directory_fd)

        handle.revalidate()

        if (
            _snapshot(os.fstat(fd)) != published
            or _inspect_relative_file(
                directory_fd,
                staged.temporary_name,
            ) != published
            or _inspect_relative_file(
                directory_fd,
                final_name,
            ) != published
        ):
            raise CopyVerificationError(
                "Published file changed during verification"
            )

        return PublishedCopy(
            operation_id=staged.operation_id,
            temporary_name=staged.temporary_name,
            final_name=final_name,
            sha256=staged.sha256,
            published_snapshot=published,
        )

    finally:
        os.close(fd)
