"""Compare physical file size with reported transfer bytes."""

from dataclasses import dataclass
from enum import Enum


class SizeStatus(str, Enum):
    MATCH = "MATCH"
    MISMATCH = "MISMATCH"
    UNKNOWN = "UNKNOWN"


@dataclass(frozen=True)
class SizeCheck:
    status: SizeStatus
    received_bytes: int | None
    actual_bytes: int

    @property
    def difference(self):
        if self.received_bytes is None:
            return None

        return self.actual_bytes - self.received_bytes


def compare_received_size(snapshot, received_bytes):
    """Compare local size with the logged byte count."""

    if received_bytes is None:
        status = SizeStatus.UNKNOWN

    else:
        if type(received_bytes) is not int or received_bytes < 0:
            raise ValueError("Invalid received byte count")

        if snapshot.size == received_bytes:
            status = SizeStatus.MATCH
        else:
            status = SizeStatus.MISMATCH

    return SizeCheck(
        status=status,
        received_bytes=received_bytes,
        actual_bytes=snapshot.size,
    )