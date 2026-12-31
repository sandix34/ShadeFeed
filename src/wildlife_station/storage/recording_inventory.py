"""Read-only inventory of incoming wildlife recordings."""

import stat

from dataclasses import dataclass
from pathlib import Path

from ..ingestion.file_resolver import is_video_candidate
from ..ingestion.file_snapshot import (
    FileSnapshot,
    FileChangedError,
    inspect_file,
)


@dataclass(frozen=True)
class InventoryEntry:
    path: Path
    snapshot: FileSnapshot


@dataclass(frozen=True)
class InventoryIssue:
    path: Path
    reason: str


@dataclass(frozen=True)
class InventoryReport:
    entries: tuple[InventoryEntry, ...]
    issues: tuple[InventoryIssue, ...]
    ignored_entries: int
    directory_changed: bool

    @property
    def total_bytes(self):
        return sum(
            entry.snapshot.size
            for entry in self.entries
        )

    @property
    def complete(self):
        return (
            not self.issues
            and not self.directory_changed
        )


def scan_recordings(root):
    """Inspect candidate MP4 files without modifying them."""

    root = Path(root)

    if not root.is_absolute() or ".." in root.parts:
        raise ValueError("Invalid inventory root")

    before = root.lstat()

    if not stat.S_ISDIR(before.st_mode):
        raise ValueError("Inventory root is not a directory")

    entries = []
    issues = []
    ignored = 0

    for path in sorted(root.iterdir()):

        if not is_video_candidate(path):
            ignored += 1
            continue

        try:
            snapshot = inspect_file(path)

        except FileNotFoundError:
            issues.append(
                InventoryIssue(path, "MISSING")
            )

        except FileChangedError:
            issues.append(
                InventoryIssue(path, "CHANGED")
            )

        except ValueError:
            issues.append(
                InventoryIssue(path, "UNSUPPORTED_TYPE")
            )

        except OSError:
            issues.append(
                InventoryIssue(path, "ACCESS_ERROR")
            )

        else:
            entries.append(
                InventoryEntry(path, snapshot)
            )

    after = root.lstat()

    if (
        not stat.S_ISDIR(after.st_mode)
        or before.st_dev != after.st_dev
        or before.st_ino != after.st_ino
    ):
        raise RuntimeError("Inventory root changed")

    directory_changed = (
        before.st_mtime_ns != after.st_mtime_ns
        or before.st_ctime_ns != after.st_ctime_ns
    )

    return InventoryReport(
        entries=tuple(entries),
        issues=tuple(issues),
        ignored_entries=ignored,
        directory_changed=directory_changed,
    )
