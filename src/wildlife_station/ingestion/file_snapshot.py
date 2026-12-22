"""Read-only physical inspection of reception files."""

import os
import stat
from dataclasses import dataclass
from pathlib import Path


class FileChangedError(RuntimeError):
    """Raised when a file changes during inspection."""


@dataclass(frozen=True)
class FileSnapshot:
    """Physical identity and metadata of a regular file."""

    device: int
    inode: int
    size: int
    mtime_ns: int
    ctime_ns: int

    @property
    def is_empty(self):
        return self.size == 0


def _snapshot(info):
    """Build a snapshot from operating system metadata."""

    if not stat.S_ISREG(info.st_mode):
        raise ValueError("Not a regular file")

    return FileSnapshot(
        device=info.st_dev,
        inode=info.st_ino,
        size=info.st_size,
        mtime_ns=info.st_mtime_ns,
        ctime_ns=info.st_ctime_ns,
    )


def inspect_file(path):
    """Inspect a regular file without following its final symlink."""

    path = Path(path)

    before = _snapshot(path.lstat())

    flags = (
        os.O_RDONLY
        | os.O_NOFOLLOW
        | os.O_NONBLOCK
    )

    fd = os.open(path, flags)

    try:
        opened = _snapshot(os.fstat(fd))
        after = _snapshot(path.lstat())

        if before != opened or opened != after:
            raise FileChangedError(
                "File changed during inspection"
            )

        return opened

    finally:
        os.close(fd)


def same_snapshot(first, second):
    """Return whether two physical snapshots match."""

    return first == second