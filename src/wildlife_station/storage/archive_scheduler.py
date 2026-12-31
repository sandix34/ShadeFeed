"""Bounded scheduling of recoverable archive operations."""

import fcntl
import os
import sqlite3
import stat
import time

from contextlib import contextmanager
from dataclasses import dataclass
from enum import Enum
from pathlib import Path

from ..ingestion.transfer_evidence import (
    DEFAULT_INCOMING_ROOT,
    DEFAULT_FTP_DIRECTORY,
    DEFAULT_FTP_USERNAME,
)

from .archive_preparation import _check_catalog

from .archive_queue import (
    ArchiveQueueReport,
    read_archive_queue,
)

from .archive_execution import (
    ArchiveExecutionResult,
    execute_archive_step,
)

from .archive_retry_policy import (
    ArchiveRetryPolicy,
    RetryDecision,
    _validate_integer,
)

from .archive_retry_store import (
    ArchiveRetryStoreError,
    ArchiveRetryWriteResult,
    inspect_archive_retry,
    record_archive_retry_outcome,
)

from .archive_journal import ArchiveJournalConflict

from .volume_guard import VolumeSpec

from .volume_access import (
    VolumeAccessError,
    open_verified_volume,
)


class ArchiveSchedulerError(RuntimeError):
    """Raised when a scheduling cycle cannot safely continue."""


class ArchiveSchedulerBusy(RuntimeError):
    """Raised when another cooperating scheduler holds the lock."""


class ArchiveCycleState(str, Enum):

    FINISHED = "FINISHED"
    IDLE = "IDLE"
    BUSY = "BUSY"
    UNAVAILABLE = "UNAVAILABLE"
    STOPPED = "STOPPED"


@dataclass(frozen=True)
class ArchiveCycleAttempt:

    operation_id: str
    execution: ArchiveExecutionResult
    retry: ArchiveRetryWriteResult | None = None


@dataclass(frozen=True)
class ArchiveCycleReport:

    state: ArchiveCycleState
    reason: str
    queue: ArchiveQueueReport | None
    attempts: tuple[ArchiveCycleAttempt, ...]
    skipped_count: int
    duration_seconds: float

    @property
    def attempted_count(self):

        return len(self.attempts)

    @property
    def persisted_count(self):

        return sum(
            attempt.retry is not None
            for attempt in self.attempts
        )


def utc_now():

    return int(time.time())


@contextmanager
def _exclusive_catalog(connection, *, archive_root):
    """Serialize cooperating scheduler cycles using the catalog directory."""

    matches = [
        row[2]
        for row in connection.execute(
            "PRAGMA database_list"
        )
        if row[1] == "main"
    ]

    if len(matches) != 1 or not matches[0]:
        raise ArchiveSchedulerError(
            "Persistent catalog file required"
        )

    path = Path(matches[0])
    parent = path.parent

    if (
        not path.is_absolute()
        or path.resolve(strict=True) != path
    ):
        raise ArchiveSchedulerError(
            "Unexpected catalog path redirection"
        )

    if parent == archive_root:
        raise ArchiveSchedulerError(
            "Catalog and archive directories must be distinct"
        )

    before = path.lstat()
    directory = parent.lstat()

    if not stat.S_ISREG(before.st_mode):
        raise ArchiveSchedulerError(
            "Catalog is not a regular file"
        )

    fd = os.open(
        parent,
        os.O_RDONLY
        | os.O_DIRECTORY
        | os.O_NOFOLLOW
        | os.O_CLOEXEC,
    )

    try:

        opened = os.fstat(fd)

        expected = (
            before.st_dev,
            before.st_ino,
        )

        expected_directory = (
            directory.st_dev,
            directory.st_ino,
        )

        def verify():

            current = path.lstat()
            current_directory = parent.lstat()

            if (
                not stat.S_ISREG(current.st_mode)
                or not stat.S_ISDIR(opened.st_mode)
                or not stat.S_ISDIR(current_directory.st_mode)
                or path.resolve(strict=True) != path
                or (
                    opened.st_dev,
                    opened.st_ino,
                ) != expected_directory
                or (
                    current_directory.st_dev,
                    current_directory.st_ino,
                ) != expected_directory
                or (
                    current.st_dev,
                    current.st_ino,
                ) != expected
            ):
                raise ArchiveSchedulerError(
                    "Catalog file or directory identity changed"
                )

        verify()

        try:

            fcntl.flock(
                fd,
                fcntl.LOCK_EX | fcntl.LOCK_NB,
            )

        except BlockingIOError as error:

            raise ArchiveSchedulerBusy(
                "Another archive scheduler is active"
            ) from error

        verify()

        yield verify

    finally:
        os.close(fd)


def _run_archive_cycle(
    connection,
    binding,
    spec,
    *,
    destination_volume_id,
    max_operations=5,
    max_duration_seconds=15,
    retry_policy=ArchiveRetryPolicy(),
    incoming_root=DEFAULT_INCOMING_ROOT,
    log_path=Path("/var/log/vsftpd.log"),
    ftp_directory=DEFAULT_FTP_DIRECTORY,
    ftp_username=DEFAULT_FTP_USERNAME,
    clock=utc_now,
    monotonic=time.monotonic,
    catalog_context=None,
):
    """Execute a bounded cycle of eligible archive operations."""

    _check_catalog(connection)

    if not isinstance(spec, VolumeSpec):
        raise ValueError("Archive volume specification required")

    if not isinstance(retry_policy, ArchiveRetryPolicy):
        raise ValueError("Invalid archive retry policy")

    if (
        type(max_operations) is not int
        or not 1 <= max_operations <= 100
    ):
        raise ValueError("Invalid maximum operation count")

    if (
        type(max_duration_seconds) is not int
        or not 1 <= max_duration_seconds <= 3600
    ):
        raise ValueError("Invalid cycle time budget")

    started = monotonic()

    queue = None
    attempts = []
    skipped_count = 0

    last_now = None

    def current_time():

        nonlocal last_now

        now = clock()

        _validate_integer(now, "scheduler timestamp")

        if last_now is not None and now < last_now:

            raise ArchiveSchedulerError(
                "Clock moved backwards during scheduler cycle"
            )

        last_now = now

        return now

    def result(state, reason):

        return ArchiveCycleReport(
            state=state,
            reason=reason,
            queue=queue,
            attempts=tuple(attempts),
            skipped_count=skipped_count,
            duration_seconds=monotonic() - started,
        )

    try:

        context = (
            _exclusive_catalog(
                connection,
                archive_root=spec.mount_point,
            )
            if catalog_context is None
            else catalog_context
        )

        with context as verify_catalog:

            volume = connection.execute(
                """
                SELECT filesystem_uuid
                FROM storage_volumes
                WHERE volume_id = ?
                """,
                (destination_volume_id,),
            ).fetchone()

            if (
                volume is None
                or volume[0] != spec.filesystem_uuid
            ):
                raise ArchiveSchedulerError(
                    "Configured archive volume differs from catalog"
                )

            queue = read_archive_queue(
                connection,
                destination_volume_id,
                limit=max_operations,
                now=current_time(),
            )

            if not queue.pending:

                return result(
                    ArchiveCycleState.IDLE,
                    "No archive operation is currently due",
                )

            if (
                monotonic() - started
                >= max_duration_seconds
            ):

                return result(
                    ArchiveCycleState.FINISHED,
                    "Cycle time budget reached before execution",
                )

            with open_verified_volume(spec) as handle:

                for item in queue.pending:

                    if (
                        monotonic() - started
                        >= max_duration_seconds
                    ):

                        return result(
                            ArchiveCycleState.FINISHED,
                            "Cycle time budget reached",
                        )

                    verify_catalog()
                    handle.revalidate()

                    observation = inspect_archive_retry(
                        connection,
                        item.operation_id,
                        now=current_time(),
                    )

                    if (
                        observation.decision != RetryDecision.DUE
                        or observation.record.event.event_id
                        != item.event_id
                    ):

                        skipped_count += 1
                        continue

                    if (
                        observation.record.plan.destination_volume_id
                        != destination_volume_id
                    ):
                        raise ArchiveSchedulerError(
                            "Selected operation destination changed"
                        )

                    execution = execute_archive_step(
                        connection,
                        handle,
                        binding,
                        item.operation_id,
                        incoming_root=incoming_root,
                        log_path=log_path,
                        ftp_directory=ftp_directory,
                        ftp_username=ftp_username,
                    )

                    attempts.append(
                        ArchiveCycleAttempt(
                            operation_id=item.operation_id,
                            execution=execution,
                        )
                    )

                    verify_catalog()

                    stored = record_archive_retry_outcome(
                        connection,
                        observation,
                        execution,
                        now=current_time(),
                        policy=retry_policy,
                    )

                    attempts[-1] = ArchiveCycleAttempt(
                        operation_id=item.operation_id,
                        execution=execution,
                        retry=stored,
                    )

            return result(
                ArchiveCycleState.FINISHED,
                "Bounded archive cycle completed",
            )

    except ArchiveSchedulerBusy as error:

        return result(
            ArchiveCycleState.BUSY,
            str(error),
        )

    except VolumeAccessError as error:

        return result(
            ArchiveCycleState.UNAVAILABLE,
            str(error),
        )

    except (
        ArchiveSchedulerError,
        ArchiveRetryStoreError,
        ArchiveJournalConflict,
        ValueError,
    ) as error:

        return result(
            ArchiveCycleState.STOPPED,
            str(error),
        )

    except (OSError, sqlite3.Error):

        return result(
            ArchiveCycleState.STOPPED,
            "Archive scheduler temporarily unavailable",
        )


def run_archive_cycle(
    connection,
    binding,
    spec,
    *,
    destination_volume_id,
    max_operations=5,
    max_duration_seconds=15,
    retry_policy=ArchiveRetryPolicy(),
    incoming_root=DEFAULT_INCOMING_ROOT,
    log_path=Path("/var/log/vsftpd.log"),
    ftp_directory=DEFAULT_FTP_DIRECTORY,
    ftp_username=DEFAULT_FTP_USERNAME,
    clock=utc_now,
    monotonic=time.monotonic,
):
    """Execute an independently locked archive cycle."""

    return _run_archive_cycle(
        connection,
        binding,
        spec,
        destination_volume_id=destination_volume_id,
        max_operations=max_operations,
        max_duration_seconds=max_duration_seconds,
        retry_policy=retry_policy,
        incoming_root=incoming_root,
        log_path=log_path,
        ftp_directory=ftp_directory,
        ftp_username=ftp_username,
        clock=clock,
        monotonic=monotonic,
    )
