"""Read-only discovery of recordings requiring archive preparation."""

import os
import sqlite3

from dataclasses import dataclass
from enum import Enum
from pathlib import Path

from ..ingestion.file_snapshot import (
    FileSnapshot,
    FileChangedError,
    inspect_file,
)

from ..ingestion.transfer_evidence import (
    DEFAULT_INCOMING_ROOT,
    DEFAULT_FTP_DIRECTORY,
    DEFAULT_FTP_USERNAME,
    build_transfer_evidence_index,
)

from .archive_journal import _check_connection

from .archive_preparation import (
    ArchivePreparationError,
    _read_volume_pair,
)

from .archive_eligibility import (
    ArchiveEligibilityState,
    assess_archive_candidate,
)

from .block_device import resolve_filesystem_uuid

from .ingestion_readiness import (
    ReadinessState,
    assess_ingestion_readiness,
)

from .ingestion_source_identity import (
    IngestionSourceError,
    open_bound_ingestion,
)

from .qualification_reader import (
    read_latest_qualification,
    assess_qualification,
)

from .recording_inventory import scan_recordings


class DiscoveryState(str, Enum):

    READY = "READY"
    WAIT = "WAIT"
    REVIEW = "REVIEW"


class DiscoveryItemState(str, Enum):

    NEW = "NEW"
    REFRESH = "REFRESH"
    RESERVED = "RESERVED"
    WAIT = "WAIT"
    REVIEW = "REVIEW"


@dataclass(frozen=True)
class ArchiveDiscoveryItem:

    path: Path
    snapshot: FileSnapshot | None
    state: DiscoveryItemState
    reason: str


@dataclass(frozen=True)
class ArchiveDiscoveryCursor:

    priority: int
    mtime_ns: int
    path: Path

    def __post_init__(self):

        if (
            type(self.priority) is not int
            or self.priority not in (0, 1)
            or type(self.mtime_ns) is not int
            or not isinstance(self.path, Path)
            or not self.path.is_absolute()
            or ".." in self.path.parts
            or self.path.name.startswith(".")
            or self.path.suffix.lower() != ".mp4"
        ):
            raise ValueError("Invalid discovery cursor")

    @property
    def key(self):

        return (
            self.priority,
            self.mtime_ns,
            str(self.path),
        )

    @classmethod
    def from_item(cls, item):

        if (
            not isinstance(item, ArchiveDiscoveryItem)
            or item.state not in (
                DiscoveryItemState.NEW,
                DiscoveryItemState.REFRESH,
            )
            or not isinstance(item.snapshot, FileSnapshot)
        ):
            raise ValueError("Invalid discovery cursor candidate")

        return cls(
            priority=(
                0 if item.state == DiscoveryItemState.REFRESH
                else 1
            ),
            mtime_ns=item.snapshot.mtime_ns,
            path=item.path,
        )


@dataclass(frozen=True)
class ArchiveDiscoveryReport:

    state: DiscoveryState
    reason: str
    selected: tuple[ArchiveDiscoveryItem, ...] = ()
    new_count: int = 0
    refresh_count: int = 0
    reserved_count: int = 0
    wait_count: int = 0
    review_count: int = 0

    @property
    def ready(self):

        return self.state == DiscoveryState.READY

    @property
    def eligible_count(self):

        return self.new_count + self.refresh_count


def _verify_root(root, filesystem_uuid):

    if (
        root.resolve(strict=True) != root
        or not root.is_dir()
    ):
        raise ArchivePreparationError(
            "Incoming root is not canonical"
        )

    info = root.stat()

    try:

        physical = resolve_filesystem_uuid(
            filesystem_uuid
        )

    except ValueError as error:

        raise ArchivePreparationError(
            "Incoming filesystem identity is invalid"
        ) from error

    if physical.topology.device != (
        os.major(info.st_dev),
        os.minor(info.st_dev),
    ):
        raise ArchivePreparationError(
            "Incoming root differs from registered filesystem"
        )

    return (
        info.st_dev,
        info.st_ino,
        info.st_mtime_ns,
        info.st_ctime_ns,
    )


def _classify_catalog(
    connection,
    assessment,
    source_id,
    source_volume_id,
    destination_volume_id,
    camera_id,
):

    path = assessment.path
    snapshot = assessment.snapshot
    observation = assessment.observation

    def item(state, reason):

        return ArchiveDiscoveryItem(
            path,
            snapshot,
            state,
            reason,
        )

    rows = connection.execute(
        """
        SELECT
            l.location_id,
            l.ended_at,
            l.device,
            l.inode,
            l.size_bytes,
            l.mtime_ns,
            l.ctime_ns,
            r.camera_id,
            r.sha256,
            c.size_bytes,
            o.operation_id,
            o.expected_sha256,
            o.expected_size_bytes,
            e.state,
            retry.status

        FROM recording_locations AS l

        JOIN recordings AS r
            ON r.recording_id = l.recording_id

        JOIN contents AS c
            ON c.sha256 = r.sha256

        LEFT JOIN archive_operations AS o

            ON o.source_location_id = l.location_id
            AND o.destination_volume_id = ?

        LEFT JOIN archive_events AS e

            ON e.event_id = (
                SELECT MAX(previous.event_id)
                FROM archive_events AS previous
                WHERE previous.operation_id = o.operation_id
            )

        LEFT JOIN archive_retry_state AS retry
            ON retry.operation_id = o.operation_id

        WHERE l.volume_id = ?
            AND l.relative_path = ?
        """,
        (
            destination_volume_id,
            source_volume_id,
            path.name,
        ),
    ).fetchall()

    if not rows:

        return item(
            DiscoveryItemState.NEW,
            "Eligible recording is not registered",
        )

    if len(rows) != 1 or rows[0][1] is not None:

        return item(
            DiscoveryItemState.REVIEW,
            "Historical recording path requires review",
        )

    row = rows[0]

    expected_snapshot = (
        snapshot.device,
        snapshot.inode,
        snapshot.size,
        snapshot.mtime_ns,
        snapshot.ctime_ns,
    )

    if (
        tuple(row[2:7]) != expected_snapshot
        or row[7] != camera_id
        or row[9] != snapshot.size
    ):

        return item(
            DiscoveryItemState.REVIEW,
            "Recording differs from existing catalog location",
        )

    location_id = row[0]
    operation_id = row[10]
    journal_state = row[13]
    retry_status = row[14]

    if operation_id is not None:

        if (
            row[11] != row[8]
            or row[12] != snapshot.size
            or journal_state not in (
                "PLANNED",
                "STAGED",
                "PUBLISHED",
            )
            or retry_status == "REVIEW"
        ):

            return item(
                DiscoveryItemState.REVIEW,
                "Archive reservation requires review",
            )

        if retry_status == "COMPLETE":

            return item(
                DiscoveryItemState.RESERVED,
                "Archive execution already completed",
            )

    qualification = assess_qualification(
        path,
        snapshot,
        observation,
    )

    linked = connection.execute(
        """
        SELECT
            location_id,
            source_path,
            transfer_evidence,
            received_bytes,
            start_event_id,
            outcome_event_id,
            action,
            qualification_status,
            storage_state,
            assessment_reason,
            qualification_version,
            source_created_at,
            result_json

        FROM recording_qualifications

        WHERE source_id = ?
            AND source_qualification_id = ?
        """,
        (
            source_id,
            observation.qualification_id,
        ),
    ).fetchone()

    expected_link = (
        location_id,
        observation.path,
        observation.transfer_evidence,
        observation.received_bytes,
        observation.start_event_id,
        observation.outcome_event_id,
        observation.action,
        observation.status,
        qualification.state.value,
        qualification.reason,
        observation.qualification_version,
        observation.created_at,
        observation.result_json,
    )

    if (
        linked is not None
        and tuple(linked) != expected_link
    ):

        return item(
            DiscoveryItemState.REVIEW,
            "Existing qualification linkage conflicts",
        )

    if operation_id is None:

        return item(
            DiscoveryItemState.NEW,
            "Registered recording requires archive reservation",
        )

    if linked is None:

        return item(
            DiscoveryItemState.REFRESH,
            "Current qualification requires linkage",
        )

    return item(
        DiscoveryItemState.RESERVED,
        "Archive operation already reserved",
    )


def discover_archive_candidates(
    connection,
    binding,
    *,
    source_volume_id,
    destination_volume_id,
    camera_id,
    incoming_root=DEFAULT_INCOMING_ROOT,
    log_path=Path("/var/log/vsftpd.log"),
    ftp_directory=DEFAULT_FTP_DIRECTORY,
    ftp_username=DEFAULT_FTP_USERNAME,
    limit=5,
    after=None,
    new_limit=None,
):
    """Select bounded preparation work without modifying stored data."""

    _check_connection(connection)

    if type(limit) is not int or not 1 <= limit <= 1000:
        raise ValueError("Invalid discovery limit")

    if new_limit is None:
        new_limit = limit

    if (
        type(new_limit) is not int
        or not 0 <= new_limit <= limit
    ):
        raise ValueError("Invalid new candidate limit")

    for value in (
        source_volume_id,
        destination_volume_id,
        camera_id,
    ):

        if (
            not isinstance(value, str)
            or not value.strip()
            or "\x00" in value
        ):
            raise ValueError("Invalid discovery identifier")

    root = Path(incoming_root)

    if not root.is_absolute() or ".." in root.parts:
        raise ValueError("Invalid incoming root")

    if after is not None:

        if (
            not isinstance(after, ArchiveDiscoveryCursor)
            or after.path.parent != root
        ):
            raise ValueError("Invalid discovery continuation")

    items = []

    def result(state, reason):

        selected = [
            item
            for item in items
            if item.state in (
                DiscoveryItemState.NEW,
                DiscoveryItemState.REFRESH,
            )
        ]

        def selection_key(item):

            return ArchiveDiscoveryCursor.from_item(item).key

        selected.sort(key=selection_key)

        if after is not None:

            later = [
                item for item in selected
                if selection_key(item) > after.key
            ]

            earlier = [
                item for item in selected
                if selection_key(item) <= after.key
            ]

            selected = later + earlier

        bounded = []
        new_selected = 0

        for item in selected:

            if item.state == DiscoveryItemState.NEW:

                if new_selected >= new_limit:
                    continue

                new_selected += 1

            bounded.append(item)

            if len(bounded) >= limit:
                break

        selected = bounded

        def count(status):

            return sum(
                item.state == status
                for item in items
            )

        return ArchiveDiscoveryReport(
            state=state,
            reason=reason,
            selected=(
                tuple(selected[:limit])
                if state == DiscoveryState.READY
                else ()
            ),
            new_count=count(DiscoveryItemState.NEW),
            refresh_count=count(DiscoveryItemState.REFRESH),
            reserved_count=count(DiscoveryItemState.RESERVED),
            wait_count=count(DiscoveryItemState.WAIT),
            review_count=count(DiscoveryItemState.REVIEW),
        )

    try:

        connection.execute("BEGIN")

        try:

            volumes = _read_volume_pair(
                connection,
                source_volume_id,
                destination_volume_id,
            )

            root_before = _verify_root(
                root,
                volumes[0],
            )

            with open_bound_ingestion(binding) as ingestion:

                version = ingestion.execute(
                    "PRAGMA data_version"
                ).fetchone()[0]

                readiness = assess_ingestion_readiness(
                    ingestion,
                    log_path,
                )

                if not readiness.ready:

                    state = (
                        DiscoveryState.REVIEW
                        if readiness.state in (
                            ReadinessState.INCONSISTENT,
                            ReadinessState.UNSUPPORTED,
                        )
                        else DiscoveryState.WAIT
                    )

                    return result(state, readiness.reason)

                try:

                    inventory = scan_recordings(root)

                except RuntimeError:

                    return result(
                        DiscoveryState.WAIT,
                        "Incoming inventory changed",
                    )

                if inventory.directory_changed:

                    return result(
                        DiscoveryState.WAIT,
                        "Incoming directory changed during inventory",
                    )

                for issue in inventory.issues:

                    if issue.path.name.startswith("."):
                        continue

                    state = (
                        DiscoveryItemState.REVIEW
                        if issue.reason == "UNSUPPORTED_TYPE"
                        else DiscoveryItemState.WAIT
                    )

                    items.append(
                        ArchiveDiscoveryItem(
                            issue.path,
                            None,
                            state,
                            issue.reason,
                        )
                    )

                index = build_transfer_evidence_index(
                    ingestion,
                    incoming_root=root,
                    ftp_directory=ftp_directory,
                    ftp_username=ftp_username,
                )

                if not index.caught_up:

                    return result(
                        DiscoveryState.WAIT,
                        "Transfer correlation is not current",
                    )

                for entry in inventory.entries:

                    path = entry.path

                    if path.name.startswith("."):
                        continue

                    if (
                        entry.snapshot.device != root_before[0]
                        or path.resolve(strict=True) != path
                    ):

                        items.append(
                            ArchiveDiscoveryItem(
                                path,
                                entry.snapshot,
                                DiscoveryItemState.REVIEW,
                                "Unexpected recording filesystem or path",
                            )
                        )

                        continue

                    assessment = assess_archive_candidate(
                        path,
                        entry.snapshot,
                        read_latest_qualification(
                            ingestion,
                            path,
                        ),
                        index,
                    )

                    if assessment.state == (
                        ArchiveEligibilityState.CANDIDATE
                    ):

                        items.append(
                            _classify_catalog(
                                connection,
                                assessment,
                                binding.source_id,
                                source_volume_id,
                                destination_volume_id,
                                camera_id,
                            )
                        )

                    else:

                        state = (
                            DiscoveryItemState.WAIT
                            if assessment.state in (
                                ArchiveEligibilityState.PENDING,
                                ArchiveEligibilityState.CHANGED,
                                ArchiveEligibilityState.UNAVAILABLE,
                            )
                            else DiscoveryItemState.REVIEW
                        )

                        items.append(
                            ArchiveDiscoveryItem(
                                path,
                                entry.snapshot,
                                state,
                                assessment.reason,
                            )
                        )

                final_readiness = assess_ingestion_readiness(
                    ingestion,
                    log_path,
                )

                final_version = ingestion.execute(
                    "PRAGMA data_version"
                ).fetchone()[0]

                if (
                    final_readiness != readiness
                    or version != final_version
                    or _verify_root(
                        root,
                        volumes[0],
                    ) != root_before
                ):

                    return result(
                        DiscoveryState.WAIT,
                        "Discovery evidence changed",
                    )

                for item in items:

                    if item.state not in (
                        DiscoveryItemState.NEW,
                        DiscoveryItemState.REFRESH,
                    ):
                        continue

                    try:

                        current = inspect_file(item.path)

                    except ValueError:

                        return result(
                            DiscoveryState.WAIT,
                            "Eligible recording type changed",
                        )

                    if current != item.snapshot:

                        return result(
                            DiscoveryState.WAIT,
                            "Eligible recording changed during discovery",
                        )

                return result(
                    DiscoveryState.READY,
                    "Archive preparation candidates identified",
                )

        finally:
            connection.rollback()

    except (
        ArchivePreparationError,
        IngestionSourceError,
    ) as error:

        return result(
            DiscoveryState.REVIEW,
            str(error),
        )

    except (
        FileChangedError,
        OSError,
        sqlite3.Error,
    ):

        return result(
            DiscoveryState.WAIT,
            "Archive discovery temporarily unavailable",
        )
