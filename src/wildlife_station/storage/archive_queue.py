"""Read-only selection of pending archive operations."""

from dataclasses import dataclass, replace
from enum import Enum

from .archive_journal import ArchiveState

from .archive_retry_policy import (
    ArchiveRetryState,
    ArchiveRetryStatus,
    RetryDecision,
    _validate_integer,
    assess_archive_retry,
)

from .catalog_store import (
    CATALOG_APPLICATION_ID,
    CATALOG_SCHEMA_VERSION,
)


class ArchiveQueueState(str, Enum):

    QUEUED = "QUEUED"
    CATALOG_COMPLETE = "CATALOG_COMPLETE"
    REVIEW = "REVIEW"


@dataclass(frozen=True)
class ArchiveQueueItem:

    operation_id: str
    event_id: int | None
    recording_id: str | None
    source_location_id: int
    journal_state: ArchiveState | None
    queue_state: ArchiveQueueState
    reason: str


@dataclass(frozen=True)
class ArchiveQueueReport:

    destination_volume_id: str
    pending: tuple[ArchiveQueueItem, ...]
    review: tuple[ArchiveQueueItem, ...]
    pending_count: int
    review_count: int
    complete_count: int
    deferred_count: int = 0
    clock_uncertain_count: int = 0

    cleanup_pending: tuple[ArchiveQueueItem, ...] = ()
    cleanup_pending_count: int = 0
    cleanup_authorized_count: int = 0

    @property
    def remaining_cleanup_count(self):
        return self.cleanup_pending_count - len(self.cleanup_pending)

    @property
    def cleanup_next_cursor(self):
        if not self.cleanup_pending:
            return None
        return self.cleanup_pending[-1].event_id

    @property
    def due_count(self):

        return self.pending_count - self.deferred_count

    @property
    def remaining_due_count(self):

        return self.due_count - len(self.pending)

    @property
    def total_count(self):

        return (
            self.pending_count
            + self.review_count
            + self.complete_count
        )

    @property
    def remaining_count(self):

        return self.pending_count - len(self.pending)


def _check_connection(connection):

    if connection.in_transaction:
        raise ValueError("An active transaction already exists")

    requirements = {
        "foreign_keys": 1,
        "application_id": CATALOG_APPLICATION_ID,
        "user_version": CATALOG_SCHEMA_VERSION,
    }

    for pragma, expected in requirements.items():

        actual = connection.execute(
            f"PRAGMA {pragma}"
        ).fetchone()[0]

        if actual != expected:
            raise ValueError(
                f"Invalid catalog property: {pragma}"
            )


def _classify(row):

    (
        operation_id,
        source_location_id,
        destination_volume_id,
        expected_sha256,
        expected_size,
        recording_id,
        source_volume_id,
        source_ended_at,
        source_size,
        recording_sha256,
        content_size,
        event_id,
        event_state,
        event_sha256,
        event_size,
        destination_path_count,
        destination_active_count,
        matching_location_count,
        cleanup_state,
        cleanup_event_id,
    ) = row

    journal_state = (
        ArchiveState(event_state)
        if event_state is not None
        else None
    )

    def item(state, reason):

        return ArchiveQueueItem(
            operation_id=operation_id,
            event_id=event_id,
            recording_id=recording_id,
            source_location_id=source_location_id,
            journal_state=journal_state,
            queue_state=state,
            reason=reason,
        )

    if journal_state is None:

        return item(
            ArchiveQueueState.REVIEW,
            "Archive operation has no journal event",
        )

    if journal_state == ArchiveState.REVIEW:

        return item(
            ArchiveQueueState.REVIEW,
            "Archive operation is suspended for review",
        )

    if (
        recording_id is None
        or source_volume_id == destination_volume_id
        or recording_sha256 != expected_sha256
        or source_size != expected_size
        or content_size != expected_size
    ):

        return item(
            ArchiveQueueState.REVIEW,
            "Archive source catalog evidence is inconsistent",
        )

    if journal_state in (
        ArchiveState.STAGED,
        ArchiveState.PUBLISHED,
    ):

        if (
            event_sha256 != expected_sha256
            or event_size != expected_size
        ):

            return item(
                ArchiveQueueState.REVIEW,
                "Archive journal proof differs from expected content",
            )

    if cleanup_state is not None:

        if (
            journal_state != ArchiveState.PUBLISHED
            or cleanup_event_id != event_id
            or cleanup_state not in (
                "AUTHORIZED",
                "COMPLETE",
            )
            or destination_path_count != 1
            or destination_active_count != 1
            or matching_location_count != 1
        ):

            return item(
                ArchiveQueueState.REVIEW,
                "Archive cleanup state conflicts with catalog evidence",
            )

    if journal_state == ArchiveState.PUBLISHED:

        if (
            destination_path_count == 1
            and destination_active_count == 1
            and matching_location_count == 1
        ):

            return item(
                ArchiveQueueState.CATALOG_COMPLETE,
                (
                    "Published location is registered with completed cleanup"
                    if cleanup_state == "COMPLETE"
                    else "Published location is registered"
                ),
            )

    if (
        destination_path_count != 0
        or destination_active_count != 0
    ):

        return item(
            ArchiveQueueState.REVIEW,
            "Existing archive locations conflict with journal",
        )

    if source_ended_at is not None:

        return item(
            ArchiveQueueState.REVIEW,
            "Original location is no longer active",
        )

    reasons = {
        ArchiveState.PLANNED:
            "Archive staging is pending",
        ArchiveState.STAGED:
            "Archive publication is pending",
        ArchiveState.PUBLISHED:
            "Archive location registration is pending",
    }

    return item(
        ArchiveQueueState.QUEUED,
        reasons[journal_state],
    )


def _retry_decision(item, values, now):
    """Interpret persistent retry metadata from the queue snapshot."""

    if values[0] is None:

        state = None

    else:

        state = ArchiveRetryState(
            operation_id=item.operation_id,
            event_id=values[0],
            status=ArchiveRetryStatus(values[1]),
            attempt_count=values[2],
            consecutive_waits=values[3],
            last_attempt_at=values[4],
            next_attempt_at=values[5],
        )

    return assess_archive_retry(
        state,
        operation_id=item.operation_id,
        event_id=item.event_id,
        now=now,
    )


def read_archive_queue(
    connection,
    destination_volume_id,
    *,
    limit=10,
    now=None,
    cleanup_limit=0,
    cleanup_after_event_id=None,
):
    """Read a bounded queue without modifying catalog state."""

    _check_connection(connection)

    if (
        not isinstance(destination_volume_id, str)
        or not destination_volume_id.strip()
        or "\x00" in destination_volume_id
    ):
        raise ValueError("Invalid destination volume ID")

    if (
        type(limit) is not int
        or not 1 <= limit <= 1000
    ):
        raise ValueError("Invalid archive queue limit")

    if now is not None:

        _validate_integer(
            now,
            "current timestamp",
        )

    if type(cleanup_limit) is not int or not 0 <= cleanup_limit <= 1000:
        raise ValueError("Invalid cleanup queue limit")

    if cleanup_after_event_id is not None:
        if (
            type(cleanup_after_event_id) is not int
            or cleanup_after_event_id <= 0
        ):
            raise ValueError("Invalid cleanup queue cursor")

    cleanup_after = []
    cleanup_wrap = []
    cleanup_pending_count = 0
    cleanup_authorized_count = 0

    pending = []
    review = []

    pending_count = 0
    review_count = 0
    complete_count = 0
    deferred_count = 0
    clock_uncertain_count = 0

    connection.execute("BEGIN")

    try:

        volume = connection.execute(
            """
            SELECT filesystem_uuid
            FROM storage_volumes
            WHERE volume_id = ?
            """,
            (destination_volume_id,),
        ).fetchone()

        if volume is None:
            raise ValueError(
                "Unknown archive destination volume"
            )

        if (
            not isinstance(volume[0], str)
            or not volume[0].strip()
        ):
            raise ValueError(
                "Archive destination has no filesystem UUID"
            )

        rows = connection.execute(
            """
            WITH destination_paths AS (
                SELECT
                    relative_path,
                    COUNT(*) AS location_count
                FROM recording_locations
                WHERE volume_id = ?
                GROUP BY relative_path
            )

            SELECT
                o.operation_id,
                o.source_location_id,
                o.destination_volume_id,
                o.expected_sha256,
                o.expected_size_bytes,

                s.recording_id,
                s.volume_id,
                s.ended_at,
                s.size_bytes,

                r.sha256,
                c.size_bytes,

                e.event_id,
                e.state,
                e.verified_sha256,
                e.size_bytes,

                COALESCE(paths.location_count, 0),

                (
                    SELECT COUNT(*)
                    FROM recording_locations AS d
                    WHERE d.volume_id = o.destination_volume_id
                        AND d.recording_id = s.recording_id
                        AND d.ended_at IS NULL
                ),

                (
                    SELECT COUNT(*)
                    FROM recording_locations AS d
                    WHERE d.volume_id = o.destination_volume_id
                        AND d.recording_id = s.recording_id
                        AND d.relative_path = o.destination_filename
                        AND d.ended_at IS NULL
                        AND d.device = e.device
                        AND d.inode = e.inode
                        AND d.size_bytes = e.size_bytes
                        AND d.mtime_ns = e.mtime_ns
                        AND (
                            (
                                cleanup.operation_id IS NULL
                                AND d.ctime_ns = e.ctime_ns
                            )
                            OR
                            (
                                cleanup.publication_event_id = e.event_id
                                AND cleanup.location_id = d.location_id
                                AND (
                                    (
                                        cleanup.state = 'AUTHORIZED'
                                        AND cleanup.final_ctime_ns IS NULL
                                        AND cleanup.completed_at IS NULL
                                        AND d.ctime_ns = e.ctime_ns
                                    )
                                    OR
                                    (
                                        cleanup.state = 'COMPLETE'
                                        AND typeof(cleanup.final_ctime_ns)
                                            = 'integer'
                                        AND cleanup.completed_at IS NOT NULL
                                        AND d.ctime_ns = cleanup.final_ctime_ns
                                    )
                                )
                            )
                        )
                ),

                cleanup.state,
                cleanup.publication_event_id,

                retry.event_id,
                retry.status,
                retry.attempt_count,
                retry.consecutive_waits,
                retry.last_attempt_at,
                retry.next_attempt_at

            FROM archive_operations AS o

            LEFT JOIN recording_locations AS s
                ON s.location_id = o.source_location_id

            LEFT JOIN recordings AS r
                ON r.recording_id = s.recording_id

            LEFT JOIN contents AS c
                ON c.sha256 = r.sha256

            LEFT JOIN archive_events AS e

                ON e.event_id = (
                    SELECT MAX(previous.event_id)
                    FROM archive_events AS previous
                    WHERE previous.operation_id = o.operation_id
                )

            LEFT JOIN destination_paths AS paths
                ON paths.relative_path = o.destination_filename

            LEFT JOIN archive_cleanup_state AS cleanup
                ON cleanup.operation_id = o.operation_id

            LEFT JOIN archive_retry_state AS retry
                ON retry.operation_id = o.operation_id

            WHERE o.destination_volume_id = ?

            ORDER BY
                CASE e.state
                    WHEN 'PUBLISHED' THEN 0
                    WHEN 'STAGED' THEN 1
                    WHEN 'PLANNED' THEN 2
                    ELSE 3
                END,
                e.event_id,
                o.operation_id
            """,
            (
                destination_volume_id,
                destination_volume_id,
            ),
        )

        for row in rows:

            item = _classify(row[:20])

            if (
                now is not None
                and item.queue_state != ArchiveQueueState.REVIEW
            ):

                try:

                    decision = _retry_decision(
                        item,
                        row[20:],
                        now,
                    )

                except ValueError:

                    decision = RetryDecision.CONFLICT

                if decision in (
                    RetryDecision.HOLD_REVIEW,
                    RetryDecision.CONFLICT,
                ):

                    item = replace(
                        item,
                        queue_state=ArchiveQueueState.REVIEW,
                        reason=(
                            "Persistent retry state requires review: "
                            + decision.value
                        ),
                    )

                elif (
                    item.queue_state == ArchiveQueueState.QUEUED
                ):

                    if decision == RetryDecision.COMPLETE:

                        item = replace(
                            item,
                            queue_state=ArchiveQueueState.REVIEW,
                            reason=(
                                "Completed retry state conflicts "
                                "with pending archive location"
                            ),
                        )

                    elif decision in (
                        RetryDecision.WAIT,
                        RetryDecision.CLOCK_UNCERTAIN,
                    ):

                        pending_count += 1
                        deferred_count += 1

                        if decision == RetryDecision.CLOCK_UNCERTAIN:
                            clock_uncertain_count += 1

                        continue

            if item.queue_state == ArchiveQueueState.QUEUED:

                pending_count += 1

                if len(pending) < limit:
                    pending.append(item)

            elif item.queue_state == ArchiveQueueState.REVIEW:

                review_count += 1

                if len(review) < limit:
                    review.append(item)

            else:

                complete_count += 1

                if row[18] != "COMPLETE":

                    cleanup_pending_count += 1

                    if row[18] == "AUTHORIZED":
                        cleanup_authorized_count += 1

                    if (
                        cleanup_after_event_id is None
                        or item.event_id > cleanup_after_event_id
                    ):
                        target = cleanup_after
                    else:
                        target = cleanup_wrap

                    if len(target) < cleanup_limit:
                        target.append(item)

        return ArchiveQueueReport(
            destination_volume_id=destination_volume_id,
            pending=tuple(pending),
            review=tuple(review),
            pending_count=pending_count,
            review_count=review_count,
            complete_count=complete_count,
            deferred_count=deferred_count,
            clock_uncertain_count=clock_uncertain_count,
            cleanup_pending=tuple(
                (cleanup_after + cleanup_wrap)[:cleanup_limit]
            ),
            cleanup_pending_count=cleanup_pending_count,
            cleanup_authorized_count=cleanup_authorized_count,
        )

    finally:
        connection.rollback()
