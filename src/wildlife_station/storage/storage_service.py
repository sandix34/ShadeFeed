"""Supervise periodic, bounded Storage V1 cycles."""

from dataclasses import dataclass
from enum import Enum
from threading import Event

from .storage_orchestrator import (
    StorageCycleReport,
    StorageCycleState,
    run_storage_cycle,
)


class StorageServiceState(str, Enum):

    STOP_REQUESTED = "STOP_REQUESTED"
    CYCLE_LIMIT = "CYCLE_LIMIT"
    REVIEW_REQUIRED = "REVIEW_REQUIRED"
    FAILED = "FAILED"


@dataclass(frozen=True)
class StorageServiceReport:

    state: StorageServiceState
    reason: str
    completed_cycles: int
    last_cycle: StorageCycleReport | None

    @property
    def successful(self):

        return self.state in (
            StorageServiceState.STOP_REQUESTED,
            StorageServiceState.CYCLE_LIMIT,
        )


def run_storage_service(
    connection,
    binding,
    spec,
    *,
    source_volume_id,
    destination_volume_id,
    camera_id,
    interval_seconds=10,
    stop_event=None,
    max_cycles=None,
    on_cycle=None,
    **cycle_options,
):
    """Run storage cycles until requested to stop or blocked."""

    if (
        type(interval_seconds) is not int
        or not 1 <= interval_seconds <= 3600
    ):
        raise ValueError("Invalid storage service interval")

    if max_cycles is not None:

        if type(max_cycles) is not int or max_cycles < 1:
            raise ValueError("Invalid storage cycle limit")

    if on_cycle is not None and not callable(on_cycle):
        raise ValueError("Invalid storage cycle callback")

    stop = stop_event if stop_event is not None else Event()

    completed = 0
    last_cycle = None

    def result(state, reason):

        return StorageServiceReport(
            state=state,
            reason=reason,
            completed_cycles=completed,
            last_cycle=last_cycle,
        )

    while not stop.is_set():

        last_cycle = run_storage_cycle(
            connection,
            binding,
            spec,
            source_volume_id=source_volume_id,
            destination_volume_id=destination_volume_id,
            camera_id=camera_id,
            **cycle_options,
        )

        if not isinstance(last_cycle, StorageCycleReport):
            raise RuntimeError("Invalid storage cycle result")

        completed += 1

        if on_cycle is not None:
            on_cycle(last_cycle)

        if last_cycle.state == StorageCycleState.REVIEW:

            return result(
                StorageServiceState.REVIEW_REQUIRED,
                last_cycle.reason,
            )

        if last_cycle.state == StorageCycleState.STOPPED:

            return result(
                StorageServiceState.FAILED,
                last_cycle.reason,
            )

        if stop.is_set():

            return result(
                StorageServiceState.STOP_REQUESTED,
                "Storage service stop requested",
            )

        if max_cycles is not None and completed >= max_cycles:

            return result(
                StorageServiceState.CYCLE_LIMIT,
                "Storage cycle limit reached",
            )

        if stop.wait(interval_seconds):
            break

    return result(
        StorageServiceState.STOP_REQUESTED,
        "Storage service stop requested",
    )
