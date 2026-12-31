"""Safely remove an authorized archive temporary hard link."""

import os
import stat

from contextlib import ExitStack

from .archive_preparation import _check_catalog
from .archive_assessment import _verify_volume_binding
from .archive_execution import _exclusive_volume
from .archive_durability import _verify_descriptor
from .archive_cleanup_store import (
    _inspect_cleanup,
    _validate_request,
)
from .archive_cleanup_policy import ArchiveCleanupAction
from .verified_copy import _snapshot


class ArchiveCleanupRemovalError(RuntimeError):
    """Raised when temporary link removal is unsafe."""


def _verify_directory(directory_fd):

    info = os.fstat(directory_fd)

    if (
        not stat.S_ISDIR(info.st_mode)
        or info.st_uid != os.geteuid()
        or info.st_mode & 0o022
    ):
        raise ArchiveCleanupRemovalError(
            "Archive directory is not exclusively controlled"
        )


def _verify_name(directory_fd, evidence):

    info = os.stat(
        evidence.name,
        dir_fd=directory_fd,
        follow_symlinks=False,
    )

    if (
        not stat.S_ISREG(info.st_mode)
        or _snapshot(info) != evidence.snapshot
        or info.st_nlink != evidence.link_count
    ):
        raise ArchiveCleanupRemovalError(
            "Archive filename identity changed"
        )


def _remove_verified_link(handle, observation):

    plan = observation.record.plan
    evidence = observation.evidence
    directory_fd = handle.fileno()

    _verify_directory(directory_fd)

    flags = (
        os.O_RDONLY
        | os.O_NOFOLLOW
        | os.O_NONBLOCK
        | os.O_CLOEXEC
    )

    with ExitStack() as stack:

        descriptors = []

        for item in (evidence.temporary, evidence.final):

            fd = os.open(
                item.name, flags, dir_fd=directory_fd
            )

            stack.callback(os.close, fd)
            descriptors.append((fd, item))

        _verify_volume_binding(
            handle, observation.filesystem_uuid
        )

        _verify_directory(directory_fd)

        for fd, item in descriptors:

            _verify_descriptor(
                fd, directory_fd, handle, item
            )

            _verify_name(directory_fd, item)

        if not evidence.same_inode:
            raise ArchiveCleanupRemovalError(
                "Verified hard-link pair required"
            )

        os.unlink(
            plan.temporary_name,
            dir_fd=directory_fd,
        )


def remove_archive_temporary_link(
    connection, handle, operation_id
):
    """Remove only a persistently authorized temporary link."""

    _check_catalog(connection)
    _validate_request(handle, operation_id)

    with _exclusive_volume(handle):

        connection.execute("BEGIN IMMEDIATE")

        try:

            before = _inspect_cleanup(
                connection, handle, operation_id
            )

            action = before.decision.action

            if action in (
                ArchiveCleanupAction.VERIFY_REMOVED,
                ArchiveCleanupAction.CONFIRM_COMPLETE,
            ):
                return before

            if action != ArchiveCleanupAction.REMOVE_TEMPORARY:
                raise ArchiveCleanupRemovalError(
                    before.decision.reason
                )

            _remove_verified_link(handle, before)

            after = _inspect_cleanup(
                connection, handle, operation_id
            )

            if (
                after.record != before.record
                or after.location != before.location
                or after.authorization != before.authorization
                or after.filesystem_uuid != before.filesystem_uuid
                or after.decision.action
                != ArchiveCleanupAction.VERIFY_REMOVED
            ):
                raise ArchiveCleanupRemovalError(
                    "Post-removal evidence is inconsistent"
                )

            return after

        finally:

            connection.rollback()
