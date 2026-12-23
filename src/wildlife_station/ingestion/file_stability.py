"""Track physical file stability using monotonic time."""

import math
import time

from dataclasses import dataclass
from enum import Enum
from pathlib import Path

from .file_snapshot import FileSnapshot


class StabilityStatus(str, Enum):
    OBSERVING = "OBSERVING"
    STABLE = "STABLE"
    EMPTY = "EMPTY"


@dataclass(frozen=True)
class StabilityObservation:
    snapshot: FileSnapshot
    status: StabilityStatus
    stable_seconds: float


@dataclass(frozen=True)
class _TrackedFile:
    snapshot: FileSnapshot
    unchanged_since: float


def _validate_time(value, name):
    """Validate a finite, non-negative time value."""

    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or value < 0
    ):
        raise ValueError(f"Invalid {name}")

    return float(value)


class FileStabilityTracker:
    """Track unchanged files across complete scan cycles."""

    def __init__(
        self,
        stability_seconds=15.0,
        max_observation_gap=60.0,
    ):
        self.stability_seconds = _validate_time(
            stability_seconds,
            "stability interval",
        )

        self.max_observation_gap = _validate_time(
            max_observation_gap,
            "observation gap",
        )

        if self.stability_seconds <= 0:
            raise ValueError(
                "Stability interval must be positive"
            )

        if self.max_observation_gap <= 0:
            raise ValueError(
                "Observation gap must be positive"
            )

        self._tracked = {}
        self._last_scan = None

    def reset(self):
        """Discard all accumulated observations."""

        self._tracked.clear()
        self._last_scan = None

    def observe(self, snapshots, now=None):
        """Evaluate one complete directory observation.

        Missing files lose their previous stability history.
        Files that could not be inspected must not be included.
        """

        if now is None:
            now = time.monotonic()

        now = _validate_time(now, "observation time")

        normalized = {}

        for path, snapshot in snapshots.items():
            path = Path(path)

            if not path.is_absolute() or ".." in path.parts:
                raise ValueError(
                    "Invalid observation path"
                )

            if not isinstance(snapshot, FileSnapshot):
                raise ValueError(
                    "Invalid file snapshot"
                )

            if path in normalized:
                raise ValueError(
                    "Duplicate observation path"
                )

            normalized[path] = snapshot

        # Do not trust observation history across clock
        # regressions or excessively long scan interruptions.
        if self._last_scan is not None:

            gap = now - self._last_scan

            if (
                gap < 0
                or gap > self.max_observation_gap
            ):
                self.reset()

        observations = {}
        next_tracked = {}

        for path, snapshot in normalized.items():

            if snapshot.size <= 0:
                observations[path] = StabilityObservation(
                    snapshot=snapshot,
                    status=StabilityStatus.EMPTY,
                    stable_seconds=0.0,
                )

                continue

            previous = self._tracked.get(path)

            if (
                previous is None
                or previous.snapshot != snapshot
            ):
                unchanged_since = now
            else:
                unchanged_since = previous.unchanged_since

            elapsed = now - unchanged_since

            if elapsed >= self.stability_seconds:
                status = StabilityStatus.STABLE
            else:
                status = StabilityStatus.OBSERVING

            observations[path] = StabilityObservation(
                snapshot=snapshot,
                status=status,
                stable_seconds=elapsed,
            )

            next_tracked[path] = _TrackedFile(
                snapshot=snapshot,
                unchanged_since=unchanged_since,
            )

        self._tracked = next_tracked
        self._last_scan = now

        return observations