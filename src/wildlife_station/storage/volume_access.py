"""Descriptor-based access to a verified storage volume."""

import os
import stat

from contextlib import contextmanager
from pathlib import Path

from .volume_guard import (
    VolumeSpec,
    VolumeState,
    inspect_volume,
)


class VolumeAccessError(RuntimeError):
    """Raised when protected volume access cannot be established."""


def read_descriptor_mount_id(fd):
    """Read the mount identity attached to an open Linux descriptor."""

    if type(fd) is not int or fd < 0:
        raise ValueError("Invalid directory descriptor")

    text = Path(
        f"/proc/self/fdinfo/{fd}"
    ).read_text(encoding="ascii")

    values = [
        line.split(":", 1)[1].strip()
        for line in text.splitlines()
        if line.startswith("mnt_id:")
    ]

    if (
        len(values) != 1
        or not values[0].isdecimal()
        or int(values[0]) <= 0
    ):
        raise ValueError("Missing or invalid descriptor mount ID")

    return int(values[0])


def _validate_required_bytes(required_bytes):
    if (
        type(required_bytes) is not int
        or required_bytes < 0
    ):
        raise ValueError("Invalid required capacity")


def _require_usable_report(report, spec, required_bytes):
    """Reject unavailable volumes and insufficient planned capacity."""

    if report.state not in (
        VolumeState.READY,
        VolumeState.WARNING,
    ):
        raise VolumeAccessError(
            f"{report.state.value}: {report.reason}"
        )

    if (
        report.mount is None
        or report.identity is None
        or report.capacity is None
    ):
        raise VolumeAccessError(
            "Incomplete volume verification"
        )

    capacity = report.capacity

    if capacity.read_only:
        raise VolumeAccessError("Volume is read-only")

    remaining = capacity.available_bytes - required_bytes

    if (
        remaining < 0
        or remaining * 100
        <= (
            spec.thresholds.critical_percent
            * capacity.total_bytes
        )
    ):
        raise VolumeAccessError(
            "Planned operation would reach critical capacity"
        )


def _verify_descriptor(fd, spec, report):
    """Confirm that the descriptor belongs to the verified mount."""

    try:
        info = os.fstat(fd)

        if not stat.S_ISDIR(info.st_mode):
            raise VolumeAccessError(
                "Descriptor is not a directory"
            )

        device = (
            os.major(info.st_dev),
            os.minor(info.st_dev),
        )

        if (
            device != report.mount.device
            or device != report.identity.topology.device
            or info.st_dev != report.capacity.device_id
        ):
            raise VolumeAccessError(
                "Descriptor device does not match verified volume"
            )

        if (
            read_descriptor_mount_id(fd)
            != report.mount.mount_id
        ):
            raise VolumeAccessError(
                "Descriptor mount ID does not match verified mount"
            )

        current = spec.mount_point.lstat()

        if (
            not stat.S_ISDIR(current.st_mode)
            or current.st_dev != info.st_dev
            or current.st_ino != info.st_ino
        ):
            raise VolumeAccessError(
                "Mount directory changed during opening"
            )

    except (OSError, ValueError) as error:
        raise VolumeAccessError(
            "Unable to verify directory descriptor"
        ) from error


class VerifiedVolumeHandle:
    """Hold a verified directory descriptor until explicitly closed."""

    def __init__(self, fd, spec, report):
        self._fd = fd
        self._spec = spec
        self._report = report

    @property
    def report(self):
        return self._report

    def fileno(self):
        if self._fd is None:
            raise VolumeAccessError("Volume handle is closed")

        return self._fd

    def revalidate(self, required_bytes=0):
        """Recheck the mount and its pinned directory descriptor."""

        _validate_required_bytes(required_bytes)

        fd = self.fileno()

        current = inspect_volume(self._spec)

        _require_usable_report(
            current,
            self._spec,
            required_bytes,
        )

        if (
            current.mount != self._report.mount
            or current.identity != self._report.identity
        ):
            raise VolumeAccessError(
                "Verified volume identity has changed"
            )

        _verify_descriptor(
            fd,
            self._spec,
            current,
        )

        self._report = current

        return current

    def close(self):
        """Close the descriptor exactly once."""

        if self._fd is not None:
            fd = self._fd
            self._fd = None
            os.close(fd)


@contextmanager
def open_verified_volume(spec, required_bytes=0):
    """Open and retain a directory descriptor on a verified volume."""

    if not isinstance(spec, VolumeSpec):
        raise ValueError("Missing volume specification")

    _validate_required_bytes(required_bytes)

    report = inspect_volume(spec)

    _require_usable_report(
        report,
        spec,
        required_bytes,
    )

    try:
        fd = os.open(
            spec.mount_point,
            os.O_RDONLY
            | os.O_DIRECTORY
            | os.O_NOFOLLOW
            | os.O_CLOEXEC,
        )

    except OSError as error:
        raise VolumeAccessError(
            "Unable to open verified volume"
        ) from error

    handle = VerifiedVolumeHandle(fd, spec, report)

    try:
        _verify_descriptor(fd, spec, report)

        handle.revalidate(
            required_bytes=required_bytes
        )

        yield handle

    finally:
        handle.close()
