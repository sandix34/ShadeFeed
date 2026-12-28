"""Conservative read-only verification of mounted storage volumes."""

import os
import re
import stat

from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path

from .block_device import (
    FilesystemIdentity,
    read_block_topology,
    resolve_filesystem_uuid,
)

from .disk_capacity import (
    CapacityState,
    CapacityThresholds,
    DiskCapacity,
    inspect_capacity,
)

from .mount_info import (
    MountEntry,
    find_exact_mount,
    read_mount_info,
)


class VolumeState(str, Enum):
    READY = "READY"
    WARNING = "WARNING"
    CRITICAL = "CRITICAL"
    NOT_MOUNTED = "NOT_MOUNTED"
    UUID_UNAVAILABLE = "UUID_UNAVAILABLE"
    WRONG_DEVICE = "WRONG_DEVICE"
    WRONG_FILESYSTEM = "WRONG_FILESYSTEM"
    SYSTEM_DISK = "SYSTEM_DISK"
    READ_ONLY = "READ_ONLY"
    CHANGED = "CHANGED"
    UNAVAILABLE = "UNAVAILABLE"


@dataclass(frozen=True)
class VolumeSpec:
    mount_point: Path
    filesystem_uuid: str
    filesystem_type: str = "ext4"
    thresholds: CapacityThresholds = field(
        default_factory=CapacityThresholds
    )

    def __post_init__(self):
        path = Path(self.mount_point)

        if (
            not path.is_absolute()
            or ".." in path.parts
            or path == Path("/")
        ):
            raise ValueError("Invalid archive mount point")

        if (
            not isinstance(self.filesystem_uuid, str)
            or re.fullmatch(
                r"[A-Za-z0-9][A-Za-z0-9-]{0,127}",
                self.filesystem_uuid,
            ) is None
        ):
            raise ValueError("Invalid filesystem UUID")

        if (
            not isinstance(self.filesystem_type, str)
            or not self.filesystem_type
        ):
            raise ValueError("Invalid filesystem type")

        if not isinstance(
            self.thresholds, CapacityThresholds
        ):
            raise ValueError("Invalid capacity thresholds")

        object.__setattr__(self, "mount_point", path)


@dataclass(frozen=True)
class VolumeReport:
    state: VolumeState
    reason: str
    mount: MountEntry | None = None
    identity: FilesystemIdentity | None = None
    capacity: DiskCapacity | None = None


def _device_number(device_id):
    return (
        os.major(device_id),
        os.minor(device_id),
    )


def _directory_snapshot(path):
    """Inspect an exact directory without accepting symbolic links."""

    if path.resolve(strict=True) != path:
        raise ValueError("Volume path contains a symbolic link")

    info = path.lstat()

    if not stat.S_ISDIR(info.st_mode):
        raise ValueError("Volume path is not a directory")

    return (info.st_dev, info.st_ino)


def _system_topology():
    """Identify the block device containing the operating system."""

    device = _device_number(Path("/").stat().st_dev)

    return read_block_topology(device)


def inspect_volume(spec):
    """Verify volume identity and capacity without writing files."""

    if not isinstance(spec, VolumeSpec):
        raise ValueError("Missing volume specification")

    mount = None
    identity = None
    capacity = None

    def report(state, reason):
        return VolumeReport(
            state=state,
            reason=reason,
            mount=mount,
            identity=identity,
            capacity=capacity,
        )

    try:
        mount = find_exact_mount(
            read_mount_info(),
            spec.mount_point,
        )

        if mount is None:
            return report(
                VolumeState.NOT_MOUNTED,
                "Expected volume is not mounted",
            )

        if (
            mount.filesystem_type != spec.filesystem_type
            or mount.root != "/"
        ):
            return report(
                VolumeState.WRONG_FILESYSTEM,
                "Unexpected filesystem type or mount root",
            )

        before = _directory_snapshot(spec.mount_point)

        try:
            identity = resolve_filesystem_uuid(
                spec.filesystem_uuid
            )

        except (OSError, ValueError):
            return report(
                VolumeState.UUID_UNAVAILABLE,
                "Expected filesystem UUID is unavailable",
            )

        if (
            identity.topology.device != mount.device
            or _device_number(before[0]) != mount.device
        ):
            return report(
                VolumeState.WRONG_DEVICE,
                "Mounted device does not match expected UUID",
            )

        system = _system_topology()

        if (
            identity.topology.disk_device
            == system.disk_device
        ):
            return report(
                VolumeState.SYSTEM_DISK,
                "Archive volume belongs to the system disk",
            )

        capacity_report = inspect_capacity(
            spec.mount_point,
            spec.thresholds,
        )

        capacity = capacity_report.capacity

        if (
            capacity_report.state == CapacityState.UNAVAILABLE
            or capacity is None
        ):
            return report(
                VolumeState.UNAVAILABLE,
                capacity_report.reason,
            )

        if _device_number(capacity.device_id) != mount.device:
            return report(
                VolumeState.CHANGED,
                "Capacity inspected on a different device",
            )

        current_mount = find_exact_mount(
            read_mount_info(),
            spec.mount_point,
        )

        current_identity = resolve_filesystem_uuid(
            spec.filesystem_uuid
        )

        after = _directory_snapshot(spec.mount_point)

        if (
            current_mount != mount
            or current_identity != identity
            or after != before
            or _system_topology() != system
        ):
            return report(
                VolumeState.CHANGED,
                "Volume identity changed during inspection",
            )

        if (
            mount.read_only
            or capacity_report.state == CapacityState.READ_ONLY
            or capacity.read_only
        ):
            return report(
                VolumeState.READ_ONLY,
                "Filesystem is read-only",
            )

        if capacity_report.state == CapacityState.CRITICAL:
            return report(
                VolumeState.CRITICAL,
                "Available capacity is critical",
            )

        if capacity_report.state == CapacityState.WARNING:
            return report(
                VolumeState.WARNING,
                "Available capacity is below warning threshold",
            )

        if capacity_report.state != CapacityState.NORMAL:
            return report(
                VolumeState.UNAVAILABLE,
                "Unexpected capacity state",
            )

        return report(
            VolumeState.READY,
            "Expected storage volume verified",
        )

    except (OSError, ValueError) as error:
        return report(
            VolumeState.UNAVAILABLE,
            str(error),
        )
