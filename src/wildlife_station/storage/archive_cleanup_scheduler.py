"""Bounded scheduling of recoverable archive cleanup."""

import sqlite3
import time

from dataclasses import dataclass
from enum import Enum

from .archive_preparation import _check_catalog
from .archive_journal import (
    ArchiveJournalConflict, ArchiveState, read_archive_record,
)
from .archive_queue import (
    ArchiveQueueReport, ArchiveQueueState, read_archive_queue,
)
from .archive_scheduler import (
    ArchiveSchedulerError, ArchiveSchedulerBusy,
    _exclusive_catalog, utc_now,
)
from .archive_cleanup_execution import (
    CleanupExecutionResult,
    execute_archive_cleanup_step,
)
from .archive_cleanup_cursor_store import (
    ArchiveCleanupCursor,
    CleanupCursorStoreError,
    CleanupCursorWriteResult,
    load_cleanup_cursor,
    save_cleanup_cursor,
)
from .archive_retry_policy import _validate_integer
from .volume_guard import VolumeSpec
from .volume_access import VolumeAccessError, open_verified_volume


class CleanupCycleState(str, Enum):

    FINISHED = "FINISHED"
    IDLE = "IDLE"
    BUSY = "BUSY"
    UNAVAILABLE = "UNAVAILABLE"
    STOPPED = "STOPPED"


@dataclass(frozen=True)
class CleanupCycleAttempt:

    operation_id: str
    event_id: int
    execution: CleanupExecutionResult
    cursor_write: CleanupCursorWriteResult | None = None


@dataclass(frozen=True)
class CleanupCycleReport:

    state: CleanupCycleState
    reason: str
    queue: ArchiveQueueReport | None
    attempts: tuple[CleanupCycleAttempt, ...]
    restored_cursor: ArchiveCleanupCursor | None
    saved_cursor: ArchiveCleanupCursor | None
    duration_seconds: float

    @property
    def attempted_count(self):
        return len(self.attempts)

    @property
    def persisted_count(self):
        return sum(a.cursor_write is not None for a in self.attempts)


def _verify_selected(connection, volume_id, item):

    record = read_archive_record(
        connection, item.operation_id
    )

    if (
        item.queue_state != ArchiveQueueState.CATALOG_COMPLETE
        or record is None
        or record.event.state != ArchiveState.PUBLISHED
        or record.event.event_id != item.event_id
        or record.plan.destination_volume_id != volume_id
        or record.plan.recording_id != item.recording_id
        or record.plan.source_location_id != item.source_location_id
    ):
        raise ArchiveSchedulerError(
            "Selected cleanup operation changed"
        )

    return record


def _run_cleanup_cycle(
    connection,
    spec,
    *,
    destination_volume_id,
    max_operations=5,
    max_duration_seconds=15,
    clock=utc_now,
    monotonic=time.monotonic,
    catalog_context=None,
):
    """Run one bounded cleanup cycle under the catalog lock."""

    _check_catalog(connection)

    if not isinstance(spec, VolumeSpec):
        raise ValueError("Archive volume specification required")

    if type(max_operations) is not int or not 1 <= max_operations <= 100:
        raise ValueError("Invalid maximum cleanup operations")

    if (
        type(max_duration_seconds) is not int
        or not 1 <= max_duration_seconds <= 3600
    ):
        raise ValueError("Invalid cleanup time budget")

    started = monotonic()
    queue = None
    attempts = []
    restored = None
    cursor = None
    last_now = None

    def current_time():

        nonlocal last_now

        now = clock()
        _validate_integer(now, "cleanup scheduler timestamp")

        if last_now is not None and now < last_now:
            raise ArchiveSchedulerError(
                "Clock moved backwards during cleanup cycle"
            )

        last_now = now
        return now

    def result(state, reason):
        return CleanupCycleReport(
            state=state,
            reason=reason,
            queue=queue,
            attempts=tuple(attempts),
            restored_cursor=restored,
            saved_cursor=cursor,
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

            if volume is None or volume[0] != spec.filesystem_uuid:
                raise ArchiveSchedulerError(
                    "Cleanup destination differs from catalog"
                )

            restored = load_cleanup_cursor(
                connection, destination_volume_id
            )

            cursor = restored

            queue = read_archive_queue(
                connection,
                destination_volume_id,
                now=current_time(),
                cleanup_limit=max_operations,
                cleanup_after_event_id=(
                    cursor.last_event_id if cursor else None
                ),
            )

            if not queue.cleanup_pending:
                return result(
                    CleanupCycleState.IDLE,
                    "No pending archive cleanup",
                )

            if monotonic() - started >= max_duration_seconds:
                return result(
                    CleanupCycleState.FINISHED,
                    "Cleanup time budget reached",
                )

            with open_verified_volume(spec) as handle:

                for item in queue.cleanup_pending:

                    if monotonic() - started >= max_duration_seconds:
                        return result(
                            CleanupCycleState.FINISHED,
                            "Cleanup time budget reached",
                        )

                    verify_catalog()
                    handle.revalidate()

                    current_time()
                    record = _verify_selected(
                        connection, destination_volume_id, item
                    )

                    execution = execute_archive_cleanup_step(
                        connection, handle, item.operation_id
                    )

                    if (
                        not isinstance(execution, CleanupExecutionResult)
                        or execution.operation_id != item.operation_id
                    ):
                        raise ArchiveSchedulerError(
                            "Unexpected cleanup execution result"
                        )

                    attempts.append(
                        CleanupCycleAttempt(
                            item.operation_id,
                            item.event_id,
                            execution,
                        )
                    )

                    verify_catalog()
                    handle.revalidate()

                    if _verify_selected(
                        connection, destination_volume_id, item
                    ) != record:
                        raise ArchiveSchedulerError(
                            "Cleanup journal changed during execution"
                        )

                    current_time()
                    stored = save_cleanup_cursor(
                        connection,
                        destination_volume_id,
                        item.event_id,
                        expected_cursor=cursor,
                    )

                    cursor = stored.cursor

                    attempts[-1] = CleanupCycleAttempt(
                        item.operation_id,
                        item.event_id,
                        execution,
                        stored,
                    )

            return result(
                CleanupCycleState.FINISHED,
                "Bounded cleanup cycle completed",
            )

    except ArchiveSchedulerBusy as error:

        return result(CleanupCycleState.BUSY, str(error))

    except VolumeAccessError as error:

        return result(CleanupCycleState.UNAVAILABLE, str(error))

    except (
        ArchiveSchedulerError,
        CleanupCursorStoreError,
        ArchiveJournalConflict,
        ValueError,
    ) as error:

        return result(CleanupCycleState.STOPPED, str(error))

    except (OSError, sqlite3.Error):

        return result(
            CleanupCycleState.STOPPED,
            "Cleanup scheduler temporarily unavailable",
        )


def run_cleanup_cycle(
    connection,
    spec,
    *,
    destination_volume_id,
    max_operations=5,
    max_duration_seconds=15,
    clock=utc_now,
    monotonic=time.monotonic,
):
    """Run an independently locked cleanup cycle."""

    return _run_cleanup_cycle(
        connection,
        spec,
        destination_volume_id=destination_volume_id,
        max_operations=max_operations,
        max_duration_seconds=max_duration_seconds,
        clock=clock,
        monotonic=monotonic,
    )
