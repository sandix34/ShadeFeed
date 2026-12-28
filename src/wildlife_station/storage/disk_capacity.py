"""Read-only filesystem capacity monitoring."""

import os
import stat

from dataclasses import dataclass
from enum import Enum
from pathlib import Path


class CapacityState(str, Enum):
    NORMAL = "NORMAL"
    WARNING = "WARNING"
    CRITICAL = "CRITICAL"
    UNAVAILABLE = "UNAVAILABLE"
    READ_ONLY = "READ_ONLY"


@dataclass(frozen=True)
class CapacityThresholds:
    warning_percent: int = 15
    critical_percent: int = 5

    def __post_init__(self):
        if (
            type(self.warning_percent) is not int
            or type(self.critical_percent) is not int
            or not (
                0 <= self.critical_percent
                < self.warning_percent
                <= 100
            )
        ):
            raise ValueError("Invalid capacity thresholds")


@dataclass(frozen=True)
class DiskCapacity:
    device_id: int
    total_bytes: int
    free_bytes: int
    available_bytes: int
    read_only: bool

    @property
    def used_bytes(self):
        return self.total_bytes - self.free_bytes

    @property
    def reserved_bytes(self):
        return self.free_bytes - self.available_bytes

    @property
    def available_percent(self):
        return self.available_bytes * 100 / self.total_bytes


@dataclass(frozen=True)
class CapacityReport:
    path: Path
    state: CapacityState
    capacity: DiskCapacity | None
    reason: str


def classify_capacity(capacity, thresholds):
    """Classify a filesystem using unprivileged available space."""

    if not isinstance(capacity, DiskCapacity):
        raise ValueError("Missing capacity information")

    if not isinstance(thresholds, CapacityThresholds):
        raise ValueError("Invalid capacity thresholds")

    if not (
        capacity.total_bytes > 0
        and 0 <= capacity.available_bytes
        <= capacity.free_bytes
        <= capacity.total_bytes
    ):
        raise ValueError("Invalid filesystem capacity")

    if capacity.read_only:
        return CapacityState.READ_ONLY

    available = capacity.available_bytes * 100

    if available <= (
        thresholds.critical_percent * capacity.total_bytes
    ):
        return CapacityState.CRITICAL

    if available <= (
        thresholds.warning_percent * capacity.total_bytes
    ):
        return CapacityState.WARNING

    return CapacityState.NORMAL


def _directory_identity(info):
    """Return the physical identity of a directory."""

    if not stat.S_ISDIR(info.st_mode):
        raise ValueError("Path is not a directory")

    return (info.st_dev, info.st_ino)


def inspect_capacity(path, thresholds=None):
    """Inspect filesystem capacity without writing to the volume."""

    path = Path(path)

    if not path.is_absolute() or ".." in path.parts:
        raise ValueError("Invalid storage path")

    if thresholds is None:
        thresholds = CapacityThresholds()

    if not isinstance(thresholds, CapacityThresholds):
        raise ValueError("Invalid capacity thresholds")

    try:
        before = _directory_identity(path.lstat())

        fd = os.open(
            path,
            os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,
        )

        try:
            opened = _directory_identity(os.fstat(fd))

            if opened != before:
                raise ValueError("Directory changed before inspection")

            info = os.fstatvfs(fd)

            after = _directory_identity(path.lstat())

            if after != opened:
                raise ValueError("Directory changed during inspection")

            if info.f_frsize <= 0:
                raise ValueError("Invalid filesystem block size")

            capacity = DiskCapacity(
                device_id=opened[0],
                total_bytes=info.f_blocks * info.f_frsize,
                free_bytes=info.f_bfree * info.f_frsize,
                available_bytes=info.f_bavail * info.f_frsize,
                read_only=bool(info.f_flag & os.ST_RDONLY),
            )

            state = classify_capacity(capacity, thresholds)

            return CapacityReport(
                path=path,
                state=state,
                capacity=capacity,
                reason="Filesystem capacity inspected",
            )

        finally:
            os.close(fd)

    except (OSError, ValueError) as error:
        return CapacityReport(
            path=path,
            state=CapacityState.UNAVAILABLE,
            capacity=None,
            reason=str(error),
        )
