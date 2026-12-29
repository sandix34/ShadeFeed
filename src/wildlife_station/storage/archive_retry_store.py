"""Transactional persistence of archive retry decisions."""

from dataclasses import dataclass

from .archive_journal import (
    ArchiveJournalRecord,
    ArchiveState,
    _check_connection,
    _require_record,
)

from .archive_execution import (
    ArchiveExecutionResult,
    ArchiveExecutionState,
)

from .archive_retry_policy import (
    ArchiveRetryPolicy,
    ArchiveRetryState,
    ArchiveRetryStatus,
    RetryDecision,
    _validate_operation_id,
    _validate_integer,
    assess_archive_retry,
    update_archive_retry,
)


class ArchiveRetryStoreError(RuntimeError):
    """Raised when persisted retry evidence is inconsistent."""


@dataclass(frozen=True)
class ArchiveRetryObservation:

    record: ArchiveJournalRecord
    state: ArchiveRetryState | None
    decision: RetryDecision
    observed_at: int


@dataclass(frozen=True)
class ArchiveRetryWriteResult:

    state: ArchiveRetryState
    status: str


def _read_retry_state(connection, operation_id):

    row = connection.execute(
        """
        SELECT
            operation_id,
            event_id,
            status,
            attempt_count,
            consecutive_waits,
            last_attempt_at,
            next_attempt_at
        FROM archive_retry_state
        WHERE operation_id = ?
        """,
        (operation_id,),
    ).fetchone()

    if row is None:
        return None

    try:

        return ArchiveRetryState(
            operation_id=row[0],
            event_id=row[1],
            status=ArchiveRetryStatus(row[2]),
            attempt_count=row[3],
            consecutive_waits=row[4],
            last_attempt_at=row[5],
            next_attempt_at=row[6],
        )

    except ValueError as error:

        raise ArchiveRetryStoreError(
            "Invalid persistent archive retry state"
        ) from error


def inspect_archive_retry(
    connection,
    operation_id,
    *,
    now,
):
    """Read journal and retry state in a consistent snapshot."""

    _check_connection(connection)

    _validate_operation_id(operation_id)
    _validate_integer(now, "current timestamp")

    connection.execute("BEGIN")

    try:

        record = _require_record(
            connection,
            operation_id,
        )

        state = _read_retry_state(
            connection,
            operation_id,
        )

        if record.event.state == ArchiveState.REVIEW:

            decision = RetryDecision.HOLD_REVIEW

        else:

            decision = assess_archive_retry(
                state,
                operation_id=operation_id,
                event_id=record.event.event_id,
                now=now,
            )

        return ArchiveRetryObservation(
            record=record,
            state=state,
            decision=decision,
            observed_at=now,
        )

    finally:
        connection.rollback()


def _verify_previous_event(connection, record):
    """Check that the previously observed event still exists."""

    event = record.event

    snapshot = event.snapshot

    physical = (
        (
            snapshot.device,
            snapshot.inode,
            snapshot.size,
            snapshot.mtime_ns,
            snapshot.ctime_ns,
        )
        if snapshot is not None
        else (None, None, None, None, None)
    )

    row = connection.execute(
        """
        SELECT
            state,
            reason,
            verified_sha256,
            device,
            inode,
            size_bytes,
            mtime_ns,
            ctime_ns
        FROM archive_events
        WHERE event_id = ?
            AND operation_id = ?
        """,
        (
            event.event_id,
            record.plan.operation_id,
        ),
    ).fetchone()

    expected = (
        event.state.value,
        event.reason,
        event.verified_sha256,
        *physical,
    )

    if row is None or tuple(row) != expected:

        raise ArchiveRetryStoreError(
            "Previously observed archive event changed"
        )


def _verify_complete_location(
    connection,
    record,
    execution,
):

    plan = record.plan
    event = record.event
    location = execution.location

    if (
        event.state != ArchiveState.PUBLISHED
        or event.snapshot is None
        or event.verified_sha256 != plan.expected_sha256
        or event.snapshot.size != plan.expected_size_bytes
        or location is None
        or execution.record != record
        or location.operation_id != plan.operation_id
        or location.recording_id != plan.recording_id
        or location.volume_id != plan.destination_volume_id
        or location.relative_path != plan.destination_filename
        or location.sha256 != plan.expected_sha256
        or location.status not in (
            "CREATED",
            "UNCHANGED",
        )
    ):
        raise ArchiveRetryStoreError(
            "Incomplete archive completion evidence"
        )

    snapshot = event.snapshot

    row = connection.execute(
        """
        SELECT
            recording_id,
            volume_id,
            relative_path,
            device,
            inode,
            size_bytes,
            mtime_ns,
            ctime_ns,
            ended_at
        FROM recording_locations
        WHERE location_id = ?
        """,
        (location.location_id,),
    ).fetchone()

    expected = (
        plan.recording_id,
        plan.destination_volume_id,
        plan.destination_filename,
        snapshot.device,
        snapshot.inode,
        snapshot.size,
        snapshot.mtime_ns,
        snapshot.ctime_ns,
        None,
    )

    if row is None or tuple(row) != expected:

        raise ArchiveRetryStoreError(
            "Completed archive location differs from catalog"
        )


def record_archive_retry_outcome(
    connection,
    observation,
    execution,
    *,
    now,
    policy=ArchiveRetryPolicy(),
):
    """Persist an execution outcome using compare-and-set semantics."""

    _check_connection(connection)

    if connection.execute(
        "PRAGMA query_only"
    ).fetchone()[0] != 0:

        raise ValueError("Writable catalog required")

    if not isinstance(
        observation,
        ArchiveRetryObservation,
    ):
        raise ValueError("Retry observation required")

    if not isinstance(
        execution,
        ArchiveExecutionResult,
    ):
        raise ValueError("Archive execution result required")

    _validate_integer(now, "current timestamp")

    if now < observation.observed_at:
        raise ArchiveRetryStoreError(
            "Clock moved backwards during archive execution"
        )

    if observation.decision != RetryDecision.DUE:
        raise ArchiveRetryStoreError(
            "Archive operation was not due"
        )

    previous_record = observation.record

    operation_id = previous_record.plan.operation_id

    if execution.operation_id != operation_id:

        raise ArchiveRetryStoreError(
            "Execution result belongs to another operation"
        )

    if (
        execution.record is not None
        and execution.record.plan != previous_record.plan
    ):
        raise ArchiveRetryStoreError(
            "Execution result references another archive plan"
        )

    with connection:

        connection.execute("BEGIN IMMEDIATE")

        current = _require_record(
            connection,
            operation_id,
        )

        if current.plan != previous_record.plan:

            raise ArchiveRetryStoreError(
                "Archive plan changed during execution"
            )

        _verify_previous_event(
            connection,
            previous_record,
        )

        if current.event.state == ArchiveState.REVIEW:

            raise ArchiveRetryStoreError(
                "Archive journal is suspended for review"
            )

        before_event = previous_record.event
        after_event = current.event

        if execution.state == ArchiveExecutionState.ADVANCED:

            expected = {
                ArchiveState.PLANNED: ArchiveState.STAGED,
                ArchiveState.STAGED: ArchiveState.PUBLISHED,
            }.get(before_event.state)

            if (
                execution.record != current
                or after_event.state != expected
                or after_event.event_id <= before_event.event_id
            ):
                raise ArchiveRetryStoreError(
                    "Execution progress is not confirmed by journal"
                )

        elif execution.state == ArchiveExecutionState.COMPLETE:

            _verify_complete_location(
                connection,
                current,
                execution,
            )

        elif execution.state == ArchiveExecutionState.REVIEW:

            if (
                execution.record is not None
                and execution.record != current
            ):
                raise ArchiveRetryStoreError(
                    "Stale archive review evidence"
                )

        proposed = update_archive_retry(
            observation.state,
            operation_id=operation_id,
            before_event_id=before_event.event_id,
            after_event_id=after_event.event_id,
            outcome=execution.state,
            now=now,
            policy=policy,
        )

        existing = _read_retry_state(
            connection,
            operation_id,
        )

        if existing == proposed:

            return ArchiveRetryWriteResult(
                state=existing,
                status="UNCHANGED",
            )

        if existing != observation.state:

            raise ArchiveRetryStoreError(
                "Archive retry state changed concurrently"
            )

        values = (
            proposed.event_id,
            proposed.status.value,
            proposed.attempt_count,
            proposed.consecutive_waits,
            proposed.last_attempt_at,
            proposed.next_attempt_at,
        )

        if existing is None:

            connection.execute(
                """
                INSERT INTO archive_retry_state (
                    operation_id,
                    event_id,
                    status,
                    attempt_count,
                    consecutive_waits,
                    last_attempt_at,
                    next_attempt_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    operation_id,
                    *values,
                ),
            )

            status = "CREATED"

        else:

            connection.execute(
                """
                UPDATE archive_retry_state
                SET event_id = ?,
                    status = ?,
                    attempt_count = ?,
                    consecutive_waits = ?,
                    last_attempt_at = ?,
                    next_attempt_at = ?
                WHERE operation_id = ?
                """,
                (
                    *values,
                    operation_id,
                ),
            )

            status = "UPDATED"

        stored = _read_retry_state(
            connection,
            operation_id,
        )

        if stored != proposed:

            raise ArchiveRetryStoreError(
                "Stored retry state differs from expected state"
            )

        return ArchiveRetryWriteResult(
            state=stored,
            status=status,
        )
