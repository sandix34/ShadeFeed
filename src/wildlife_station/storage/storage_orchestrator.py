"""Coordinate bounded and recoverable storage cycles."""

import sqlite3
import time

from contextlib import nullcontext
from dataclasses import dataclass
from enum import Enum
from pathlib import Path

from ..ingestion.transfer_evidence import (
    DEFAULT_INCOMING_ROOT,
    DEFAULT_FTP_DIRECTORY,
    DEFAULT_FTP_USERNAME,
)

from .archive_batch_preparation import (
    ArchiveBatchReport,
    ArchiveBatchState,
    prepare_archive_batch,
)

from .archive_cleanup_scheduler import (
    CleanupCycleReport,
    CleanupCycleState,
    _run_cleanup_cycle,
)

from .archive_discovery import ArchiveDiscoveryCursor

from .archive_discovery_store import (
    ArchiveDiscoveryScope,
    ArchiveDiscoveryStoreError,
    DiscoveryCursorWriteStatus,
    load_archive_discovery_cursor,
    save_archive_discovery_cursor,
)

from .archive_preparation import (
    ArchivePreparationError,
    _check_catalog,
    _read_volume_pair,
)

from .archive_queue import (
    ArchiveQueueReport,
    read_archive_queue,
)

from .archive_retry_policy import (
    ArchiveRetryPolicy,
    _validate_integer,
)

from .archive_scheduler import (
    ArchiveCycleReport,
    ArchiveCycleState,
    ArchiveSchedulerBusy,
    ArchiveSchedulerError,
    _exclusive_catalog,
    _run_archive_cycle,
    utc_now,
)

from .volume_guard import (
    VolumeReport,
    VolumeSpec,
    VolumeState,
    inspect_volume,
)


class StorageCycleState(str, Enum):

    FINISHED = "FINISHED"
    IDLE = "IDLE"
    BUSY = "BUSY"
    UNAVAILABLE = "UNAVAILABLE"
    WAIT = "WAIT"
    REVIEW = "REVIEW"
    STOPPED = "STOPPED"


@dataclass(frozen=True)
class StorageCyclePolicy:

    max_pending_operations: int = 20
    max_execution_operations: int = 5
    max_preparation_operations: int = 5
    max_execution_seconds: int = 15
    max_preparation_seconds: int = 15
    max_duration_seconds: int = 30
    max_cleanup_operations: int = 5
    max_cleanup_seconds: int = 10

    def __post_init__(self):

        limits = (
            (self.max_pending_operations, 10000),
            (self.max_execution_operations, 100),
            (self.max_preparation_operations, 100),
            (self.max_execution_seconds, 3600),
            (self.max_preparation_seconds, 3600),
            (self.max_duration_seconds, 3600),
            (self.max_cleanup_operations, 100),
            (self.max_cleanup_seconds, 3600),
        )

        for value, maximum in limits:

            if (
                type(value) is not int
                or not 1 <= value <= maximum
            ):
                raise ValueError("Invalid storage cycle policy")


@dataclass(frozen=True)
class StorageCycleReport:

    state: StorageCycleState
    reason: str
    volume: VolumeReport | None
    execution: ArchiveCycleReport | None
    preparation: ArchiveBatchReport | None
    queue_before: ArchiveQueueReport | None
    queue_after_execution: ArchiveQueueReport | None
    queue_after: ArchiveQueueReport | None
    new_reservation_limit: int | None
    next_cursor: ArchiveDiscoveryCursor | None
    duration_seconds: float
    restored_cursor: ArchiveDiscoveryCursor | None = None
    cursor_write: DiscoveryCursorWriteStatus | None = None
    cleanup: CleanupCycleReport | None = None
    queue_after_cleanup: ArchiveQueueReport | None = None

    @property
    def cleanup_attempted_count(self):

        return (
            self.cleanup.attempted_count
            if self.cleanup is not None
            else 0
        )

    @property
    def executed_count(self):

        return (
            self.execution.attempted_count
            if self.execution is not None
            else 0
        )

    @property
    def prepared_count(self):

        return (
            self.preparation.prepared_count
            if self.preparation is not None
            else 0
        )


def run_storage_cycle(
    connection,
    binding,
    spec,
    *,
    source_volume_id,
    destination_volume_id,
    camera_id,
    policy=StorageCyclePolicy(),
    retry_policy=ArchiveRetryPolicy(),
    incoming_root=DEFAULT_INCOMING_ROOT,
    log_path=Path("/var/log/vsftpd.log"),
    ftp_directory=DEFAULT_FTP_DIRECTORY,
    ftp_username=DEFAULT_FTP_USERNAME,
    after=None,
    persist_cursor=True,
    clock=utc_now,
    monotonic=time.monotonic,
):
    """Execute archives and cleanup before preparing new reservations."""

    _check_catalog(connection)

    if not isinstance(spec, VolumeSpec):
        raise ValueError("Invalid storage volume specification")

    if not isinstance(policy, StorageCyclePolicy):
        raise ValueError("Invalid storage cycle policy")

    if not isinstance(retry_policy, ArchiveRetryPolicy):
        raise ValueError("Invalid archive retry policy")

    for value in (
        source_volume_id,
        destination_volume_id,
        camera_id,
    ):

        if (
            not isinstance(value, str)
            or not value.strip()
            or "\x00" in value
        ):
            raise ValueError("Invalid storage identifier")

    root = Path(incoming_root)

    if not root.is_absolute() or ".." in root.parts:
        raise ValueError("Invalid incoming root")

    if after is not None:

        if (
            not isinstance(after, ArchiveDiscoveryCursor)
            or after.path.parent != root
        ):
            raise ValueError("Invalid storage cycle cursor")

    if type(persist_cursor) is not bool:

        raise ValueError("Invalid cursor persistence option")

    if persist_cursor and after is not None:

        raise ValueError(
            "Explicit cursor requires manual cursor mode"
        )

    scope = (

        ArchiveDiscoveryScope(
            source_id=getattr(binding, "source_id", None),
            source_volume_id=source_volume_id,
            destination_volume_id=destination_volume_id,
            camera_id=camera_id,
            incoming_root=root,
        )
        if persist_cursor else None
    )

    cursor = after
    restored_cursor = None
    cursor_write = None

    started = monotonic()

    volume = None
    execution = None
    cleanup = None
    preparation = None
    queue_before = None
    queue_after_execution = None
    queue_after_cleanup = None
    queue_after = None
    new_limit = None
    last_now = None

    def current_time():

        nonlocal last_now

        now = clock()

        _validate_integer(now, "storage cycle timestamp")

        if last_now is not None and now < last_now:

            raise ArchiveSchedulerError(
                "Clock moved backwards during storage cycle"
            )

        last_now = now

        return now

    def remaining_budget(phase_limit):

        remaining = (
            policy.max_duration_seconds
            - (monotonic() - started)
        )

        return max(
            0,
            min(phase_limit, int(remaining)),
        )

    def result(state, reason):

        return StorageCycleReport(
            state=state,
            reason=reason,
            volume=volume,
            execution=execution,
            preparation=preparation,
            queue_before=queue_before,
            queue_after_execution=queue_after_execution,
            queue_after=queue_after,
            new_reservation_limit=new_limit,
            next_cursor=(
                cursor
                if persist_cursor
                else (
                    preparation.next_cursor
                    if preparation is not None
                    else after
                )
            ),
            duration_seconds=monotonic() - started,
            restored_cursor=restored_cursor,
            cursor_write=cursor_write,
            cleanup=cleanup,
            queue_after_cleanup=queue_after_cleanup,
        )

    def read_queue():

        return read_archive_queue(
            connection,
            destination_volume_id,
            limit=policy.max_execution_operations,
            now=current_time(),
        )

    def usable(report):

        return (
            report.state in (
                VolumeState.READY,
                VolumeState.WARNING,
            )
            and report.mount is not None
            and report.identity is not None
            and report.capacity is not None
            and not report.capacity.read_only
        )

    def recheck_destination(initial_volume, volumes):

        nonlocal volume

        volume = inspect_volume(spec)

        if (
            not usable(volume)
            or volume.mount != initial_volume.mount
            or volume.identity != initial_volume.identity
        ):
            return (
                StorageCycleState.UNAVAILABLE,
                "Destination volume became unavailable or changed",
            )

        if _read_volume_pair(
            connection, source_volume_id, destination_volume_id
        ) != volumes:
            return (
                StorageCycleState.REVIEW,
                "Catalog volume identity changed",
            )

        return None

    options = {
        "incoming_root": root,
        "log_path": log_path,
        "ftp_directory": ftp_directory,
        "ftp_username": ftp_username,
    }

    try:

        with _exclusive_catalog(
            connection,
            archive_root=spec.mount_point,
        ) as verify_catalog:

            volumes = _read_volume_pair(
                connection,
                source_volume_id,
                destination_volume_id,
            )

            if volumes[1] != spec.filesystem_uuid:

                return result(
                    StorageCycleState.REVIEW,
                    "Destination UUID differs from catalog",
                )

            volume = inspect_volume(spec)

            if not usable(volume):

                return result(
                    StorageCycleState.UNAVAILABLE,
                    volume.reason,
                )

            initial_volume = volume

            if persist_cursor:

                verify_catalog()

                restored_cursor = load_archive_discovery_cursor(
                    connection,
                    scope,
                )

                cursor = restored_cursor

            queue_before = read_queue()
            queue_after = queue_before

            if queue_before.clock_uncertain_count:

                return result(
                    StorageCycleState.WAIT,
                    "Archive retry clock is uncertain",
                )

            if queue_before.pending:

                budget = remaining_budget(
                    policy.max_execution_seconds
                )

                if budget == 0:

                    return result(
                        StorageCycleState.FINISHED,
                        "Storage cycle time budget reached",
                    )

                verify_catalog()

                queue_after = None

                execution = _run_archive_cycle(
                    connection,
                    binding,
                    spec,
                    destination_volume_id=destination_volume_id,
                    max_operations=policy.max_execution_operations,
                    max_duration_seconds=budget,
                    retry_policy=retry_policy,
                    clock=current_time,
                    monotonic=monotonic,
                    catalog_context=nullcontext(verify_catalog),
                    **options,
                )

                if execution.state in (
                    ArchiveCycleState.STOPPED,
                    ArchiveCycleState.BUSY,
                    ArchiveCycleState.UNAVAILABLE,
                ):

                    queue_after = None

                    return result(
                        StorageCycleState(execution.state.value),
                        execution.reason,
                    )

            verify_catalog()

            queue_after_execution = read_queue()
            queue_after = queue_after_execution

            if queue_after_execution.clock_uncertain_count:

                return result(
                    StorageCycleState.WAIT,
                    "Archive retry clock is uncertain",
                )

            budget = remaining_budget(
                policy.max_preparation_seconds
            )

            if budget == 0:

                return result(
                    StorageCycleState.FINISHED,
                    "Storage cycle time budget reached",
                )

            failure = recheck_destination(initial_volume, volumes)
            if failure is not None:
                return result(*failure)

            queue_after_cleanup = queue_after_execution

            if queue_after_execution.cleanup_pending_count:

                budget = remaining_budget(
                    policy.max_cleanup_seconds
                )

                if budget == 0:
                    return result(
                        StorageCycleState.FINISHED,
                        "Storage cycle time budget reached",
                    )

                verify_catalog()
                queue_after_cleanup = None
                queue_after = None

                cleanup = _run_cleanup_cycle(
                    connection,
                    spec,
                    destination_volume_id=destination_volume_id,
                    max_operations=policy.max_cleanup_operations,
                    max_duration_seconds=budget,
                    clock=current_time,
                    monotonic=monotonic,
                    catalog_context=nullcontext(verify_catalog),
                )

                if cleanup.state in (
                    CleanupCycleState.STOPPED,
                    CleanupCycleState.BUSY,
                    CleanupCycleState.UNAVAILABLE,
                ):
                    return result(
                        StorageCycleState(cleanup.state.value),
                        cleanup.reason,
                    )

                verify_catalog()
                queue_after_cleanup = read_queue()
                queue_after = queue_after_cleanup

                if queue_after_cleanup.clock_uncertain_count:
                    return result(
                        StorageCycleState.WAIT,
                        "Archive retry clock is uncertain",
                    )

                failure = recheck_destination(initial_volume, volumes)
                if failure is not None:
                    return result(*failure)

            new_limit = min(
                policy.max_preparation_operations,
                max(
                    0,
                    policy.max_pending_operations
                    - queue_after_cleanup.pending_count,
                ),
            )

            if volume.state == VolumeState.WARNING:

                new_limit = 0

            verify_catalog()

            budget = remaining_budget(
                policy.max_preparation_seconds
            )

            if budget == 0:

                return result(
                    StorageCycleState.FINISHED,
                    "Storage cycle time budget reached",
                )

            queue_after = None

            preparation = prepare_archive_batch(
                connection,
                binding,
                source_volume_id=source_volume_id,
                destination_volume_id=destination_volume_id,
                camera_id=camera_id,
                max_operations=policy.max_preparation_operations,
                max_new_operations=new_limit,
                max_duration_seconds=budget,
                after=cursor,
                monotonic=monotonic,
                **options,
            )

            verify_catalog()

            queue_after = read_queue()

            maximum_pending = max(
                policy.max_pending_operations,
                queue_after_cleanup.pending_count,
            )

            if (
                queue_after.pending_count > maximum_pending
                or queue_after.pending_count
                > queue_after_cleanup.pending_count + new_limit
            ):

                return result(
                    StorageCycleState.STOPPED,
                    "Unexpected archive backlog expansion",
                )

            if persist_cursor:

                if preparation.attempts:

                    if preparation.state not in (
                        ArchiveBatchState.FINISHED,
                        ArchiveBatchState.STOPPED,
                    ):

                        return result(
                            StorageCycleState.STOPPED,
                            "Inconsistent discovery progress",
                        )

                    expected_progress = (
                        ArchiveDiscoveryCursor.from_item(
                            preparation.attempts[-1].candidate
                        )
                    )

                    if preparation.next_cursor != expected_progress:

                        return result(
                            StorageCycleState.STOPPED,
                            "Invalid discovery continuation evidence",
                        )

                    verify_catalog()

                    saved = save_archive_discovery_cursor(
                        connection,
                        scope,
                        expected_progress,
                        expected_cursor=cursor,
                    )

                    cursor = saved.cursor
                    cursor_write = saved.status

                elif preparation.next_cursor != cursor:

                    return result(
                        StorageCycleState.STOPPED,
                        "Discovery cursor advanced without attempted work",
                    )

            if preparation.state in (
                ArchiveBatchState.WAIT,
                ArchiveBatchState.REVIEW,
                ArchiveBatchState.STOPPED,
            ):

                return result(
                    StorageCycleState(preparation.state.value),
                    preparation.reason,
                )

            if (
                preparation.state == ArchiveBatchState.IDLE
                and (
                    execution is None
                    or execution.attempted_count == 0
                )
                and (
                    cleanup is None
                    or cleanup.attempted_count == 0
                )
            ):

                return result(
                    StorageCycleState.IDLE,
                    "No eligible storage work",
                )

            return result(
                StorageCycleState.FINISHED,
                "Bounded storage cycle completed",
            )

    except ArchiveSchedulerBusy as error:

        return result(
            StorageCycleState.BUSY,
            str(error),
        )

    except ArchivePreparationError as error:

        return result(
            StorageCycleState.REVIEW,
            str(error),
        )

    except (
        ArchiveSchedulerError,
        ArchiveDiscoveryStoreError,
        ValueError,
    ) as error:

        return result(
            StorageCycleState.STOPPED,
            str(error),
        )

    except (OSError, sqlite3.Error):

        return result(
            StorageCycleState.STOPPED,
            "Storage cycle temporarily unavailable",
        )
