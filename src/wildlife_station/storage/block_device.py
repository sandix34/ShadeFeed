"""Read-only identification of Linux block devices and filesystem UUIDs."""

import os
import re
import stat

from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class BlockDeviceTopology:
    device: tuple[int, int]
    disk_device: tuple[int, int]
    kernel_name: str
    disk_name: str


@dataclass(frozen=True)
class FilesystemIdentity:
    filesystem_uuid: str
    device_path: Path
    topology: BlockDeviceTopology


def _validate_device(device):
    """Validate a Linux major/minor device identity."""

    if (
        not isinstance(device, tuple)
        or len(device) != 2
        or any(
            type(value) is not int or value < 0
            for value in device
        )
    ):
        raise ValueError("Invalid block device identity")


def _read_device_number(path):
    """Read a major/minor device number from sysfs."""

    text = path.read_text().strip()

    if re.fullmatch(r"[0-9]+:[0-9]+", text) is None:
        raise ValueError("Invalid sysfs device number")

    major, minor = (
        int(value) for value in text.split(":")
    )

    return (major, minor)


def read_block_topology(
    device,
    sysfs_root=Path("/sys/dev/block"),
):
    """Resolve a block device and its parent disk."""

    _validate_device(device)

    major, minor = device

    node = (
        Path(sysfs_root) / f"{major}:{minor}"
    ).resolve(strict=True)

    if not node.is_dir():
        raise ValueError("Invalid sysfs block device")

    if _read_device_number(node / "dev") != device:
        raise ValueError("Sysfs device identity mismatch")

    try:
        partition_number = (
            node / "partition"
        ).read_text().strip()

    except FileNotFoundError:
        parent = node

    else:
        if (
            not partition_number.isdecimal()
            or int(partition_number) <= 0
        ):
            raise ValueError("Invalid partition number")

        parent = node.parent

    disk_device = _read_device_number(parent / "dev")

    if parent != node and disk_device == device:
        raise ValueError("Invalid parent disk identity")

    return BlockDeviceTopology(
        device=device,
        disk_device=disk_device,
        kernel_name=node.name,
        disk_name=parent.name,
    )


def _block_node_device(path):
    """Read the identity represented by a block device node."""

    info = path.stat()

    if not stat.S_ISBLK(info.st_mode):
        raise ValueError("Not a block device")

    return (
        os.major(info.st_rdev),
        os.minor(info.st_rdev),
    )


def resolve_filesystem_uuid(
    filesystem_uuid,
    uuid_directory=Path("/dev/disk/by-uuid"),
    sysfs_root=Path("/sys/dev/block"),
):
    """Resolve a filesystem UUID to its block device topology."""

    if (
        not isinstance(filesystem_uuid, str)
        or re.fullmatch(
            r"[A-Za-z0-9][A-Za-z0-9-]{0,127}",
            filesystem_uuid,
        ) is None
    ):
        raise ValueError("Invalid filesystem UUID")

    entry = Path(uuid_directory) / filesystem_uuid

    before = entry.lstat()

    if not stat.S_ISLNK(before.st_mode):
        raise ValueError("UUID entry is not a symbolic link")

    device_path = entry.resolve(strict=True)
    device = _block_node_device(device_path)

    topology = read_block_topology(
        device,
        sysfs_root=sysfs_root,
    )

    after = entry.lstat()

    if (
        before.st_dev != after.st_dev
        or before.st_ino != after.st_ino
        or before.st_ctime_ns != after.st_ctime_ns
        or entry.resolve(strict=True) != device_path
        or _block_node_device(entry) != device
    ):
        raise ValueError("UUID device changed during inspection")

    return FilesystemIdentity(
        filesystem_uuid=filesystem_uuid,
        device_path=device_path,
        topology=topology,
    )
