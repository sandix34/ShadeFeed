"""Conservative retry scheduling for archive execution."""

from dataclasses import dataclass
from enum import Enum
from uuid import UUID

from .archive_execution import ArchiveExecutionState


MAX_INTEGER = 2**63 - 1


class ArchiveRetryStatus(str, Enum):

    READY = "READY"
    DEFERRED = "DEFERRED"
    REVIEW = "REVIEW"
    COMPLETE = "COMPLETE"


class RetryDecision(str, Enum):

    DUE = "DUE"
    WAIT = "WAIT"
    HOLD_REVIEW = "HOLD_REVIEW"
    COMPLETE = "COMPLETE"
    CLOCK_UNCERTAIN = "CLOCK_UNCERTAIN"
    CONFLICT = "CONFLICT"


def _validate_operation_id(value):

    if (
        not isinstance(value, str)
        or str(UUID(value)) != value
    ):
        raise ValueError("Invalid archive operation ID")


def _validate_integer(value, name, minimum=0):

    if (
        type(value) is not int
        or not minimum <= value <= MAX_INTEGER
    ):
        raise ValueError(f"Invalid {name}")


@dataclass(frozen=True)
class ArchiveRetryPolicy:

    initial_delay_seconds: int = 30
    maximum_delay_seconds: int = 900

    def __post_init__(self):

        _validate_integer(
            self.initial_delay_seconds,
            "initial retry delay",
            minimum=1,
        )

        _validate_integer(
            self.maximum_delay_seconds,
            "maximum retry delay",
            minimum=1,
        )

        if (
            self.initial_delay_seconds
            > self.maximum_delay_seconds
        ):
            raise ValueError(
                "Initial retry delay exceeds maximum"
            )


@dataclass(frozen=True)
class ArchiveRetryState:

    operation_id: str
    event_id: int
    status: ArchiveRetryStatus
    attempt_count: int
    consecutive_waits: int
    last_attempt_at: int
    next_attempt_at: int | None = None

    def __post_init__(self):

        _validate_operation_id(self.operation_id)

        _validate_integer(
            self.event_id,
            "journal event ID",
            minimum=1,
        )

        _validate_integer(
            self.attempt_count,
            "attempt count",
            minimum=1,
        )

        _validate_integer(
            self.consecutive_waits,
            "consecutive wait count",
        )

        _validate_integer(
            self.last_attempt_at,
            "last attempt timestamp",
        )

        if not isinstance(
            self.status,
            ArchiveRetryStatus,
        ):
            raise ValueError("Invalid retry status")

        if self.consecutive_waits > self.attempt_count:

            raise ValueError(
                "Wait count exceeds total attempts"
            )

        if self.status == ArchiveRetryStatus.DEFERRED:

            _validate_integer(
                self.next_attempt_at,
                "next attempt timestamp",
            )

            if (
                self.consecutive_waits < 1
                or self.next_attempt_at <= self.last_attempt_at
            ):
                raise ValueError(
                    "Invalid deferred retry state"
                )

        elif (
            self.consecutive_waits != 0
            or self.next_attempt_at is not None
        ):
            raise ValueError(
                "Unexpected delay for retry status"
            )


def retry_delay_seconds(
    consecutive_waits,
    policy=ArchiveRetryPolicy(),
):
    """Calculate bounded exponential retry delay."""

    _validate_integer(
        consecutive_waits,
        "consecutive wait count",
        minimum=1,
    )

    if not isinstance(policy, ArchiveRetryPolicy):
        raise ValueError("Invalid retry policy")

    exponent = min(
        consecutive_waits - 1,
        policy.maximum_delay_seconds.bit_length(),
    )

    return min(
        policy.initial_delay_seconds * (1 << exponent),
        policy.maximum_delay_seconds,
    )


def assess_archive_retry(
    previous,
    *,
    operation_id,
    event_id,
    now,
):
    """Determine whether an operation may be attempted."""

    _validate_operation_id(operation_id)

    _validate_integer(
        event_id,
        "journal event ID",
        minimum=1,
    )

    _validate_integer(now, "current timestamp")

    if previous is None:
        return RetryDecision.DUE

    if not isinstance(previous, ArchiveRetryState):
        raise ValueError("Invalid previous retry state")

    if (
        previous.operation_id != operation_id
        or event_id < previous.event_id
    ):
        return RetryDecision.CONFLICT

    if previous.status == ArchiveRetryStatus.REVIEW:
        return RetryDecision.HOLD_REVIEW

    if previous.status == ArchiveRetryStatus.COMPLETE:

        if event_id != previous.event_id:
            return RetryDecision.CONFLICT

        return RetryDecision.COMPLETE

    if now < previous.last_attempt_at:
        return RetryDecision.CLOCK_UNCERTAIN

    if event_id > previous.event_id:

        # Persistent journal progress supersedes an old delay.
        return RetryDecision.DUE

    if previous.status == ArchiveRetryStatus.DEFERRED:

        if now < previous.next_attempt_at:
            return RetryDecision.WAIT

    return RetryDecision.DUE


def update_archive_retry(
    previous,
    *,
    operation_id,
    before_event_id,
    after_event_id,
    outcome,
    now,
    policy=ArchiveRetryPolicy(),
):
    """Derive retry state from one completed execution attempt."""

    if not isinstance(outcome, ArchiveExecutionState):
        raise ValueError("Invalid execution outcome")

    if not isinstance(policy, ArchiveRetryPolicy):
        raise ValueError("Invalid retry policy")

    _validate_integer(
        after_event_id,
        "final journal event ID",
        minimum=1,
    )

    decision = assess_archive_retry(
        previous,
        operation_id=operation_id,
        event_id=before_event_id,
        now=now,
    )

    if decision != RetryDecision.DUE:
        raise ValueError(
            "Archive operation is not due for execution"
        )

    if after_event_id < before_event_id:
        raise ValueError(
            "Archive journal moved backwards"
        )

    if outcome == ArchiveExecutionState.ADVANCED:

        if after_event_id <= before_event_id:
            raise ValueError(
                "Execution advanced without journal progress"
            )

    if outcome in (
        ArchiveExecutionState.COMPLETE,
        ArchiveExecutionState.REVIEW,
    ):

        if after_event_id != before_event_id:
            raise ValueError(
                "Unexpected journal change during execution"
            )

    attempts = (
        previous.attempt_count + 1
        if previous is not None
        else 1
    )

    consecutive_waits = 0
    next_attempt_at = None

    if outcome == ArchiveExecutionState.WAIT:

        status = ArchiveRetryStatus.DEFERRED

        previous_waits = 0

        if (
            previous is not None
            and previous.status == ArchiveRetryStatus.DEFERRED
            and previous.event_id == before_event_id
            and before_event_id == after_event_id
        ):
            previous_waits = previous.consecutive_waits

        consecutive_waits = previous_waits + 1

        delay = retry_delay_seconds(
            consecutive_waits,
            policy,
        )

        next_attempt_at = now + delay

    elif outcome == ArchiveExecutionState.ADVANCED:

        status = ArchiveRetryStatus.READY

    elif outcome == ArchiveExecutionState.REVIEW:

        status = ArchiveRetryStatus.REVIEW

    else:

        status = ArchiveRetryStatus.COMPLETE

    return ArchiveRetryState(
        operation_id=operation_id,
        event_id=after_event_id,
        status=status,
        attempt_count=attempts,
        consecutive_waits=consecutive_waits,
        last_attempt_at=now,
        next_attempt_at=next_attempt_at,
    )
