"""Bounded preparation of discovered archive candidates."""

import time

from dataclasses import dataclass
from enum import Enum
from pathlib import Path

from ..ingestion.transfer_evidence import (
    DEFAULT_INCOMING_ROOT,
    DEFAULT_FTP_DIRECTORY,
    DEFAULT_FTP_USERNAME,
)

from .archive_discovery import (
    ArchiveDiscoveryItem,
    ArchiveDiscoveryCursor,
    ArchiveDiscoveryReport,
    DiscoveryState,
    DiscoveryItemState,
    discover_archive_candidates,
)

from .archive_preparation import (
    ArchivePreparation,
    ArchivePreparationState,
    _check_catalog,
    prepare_archive_operation,
)


class ArchiveBatchState(str, Enum):

    FINISHED = "FINISHED"
    IDLE = "IDLE"
    WAIT = "WAIT"
    REVIEW = "REVIEW"
    STOPPED = "STOPPED"


@dataclass(frozen=True)
class ArchiveBatchAttempt:

    candidate: ArchiveDiscoveryItem
    preparation: ArchivePreparation


@dataclass(frozen=True)
class ArchiveBatchReport:

    state: ArchiveBatchState
    reason: str
    discovery: ArchiveDiscoveryReport
    attempts: tuple[ArchiveBatchAttempt, ...]
    duration_seconds: float
    next_cursor: ArchiveDiscoveryCursor | None = None

    @property
    def attempted_count(self):

        return len(self.attempts)

    @property
    def prepared_count(self):

        return sum(
            attempt.preparation.state
            == ArchivePreparationState.PREPARED
            for attempt in self.attempts
        )

    @property
    def wait_count(self):

        return sum(
            attempt.preparation.state
            == ArchivePreparationState.WAIT
            for attempt in self.attempts
        )

    @property
    def review_count(self):

        return sum(
            attempt.preparation.state
            == ArchivePreparationState.REVIEW
            for attempt in self.attempts
        )

    @property
    def unattempted_count(self):

        return (
            len(self.discovery.selected)
            - self.attempted_count
        )


def prepare_archive_batch(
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
    max_operations=5,
    max_duration_seconds=15,
    monotonic=time.monotonic,
    after=None,
    max_new_operations=None,
):
    """Discover and prepare bounded work without archive file writes."""

    _check_catalog(connection)

    if (
        type(max_operations) is not int
        or not 1 <= max_operations <= 100
    ):
        raise ValueError("Invalid maximum operation count")

    if (
        type(max_duration_seconds) is not int
        or not 1 <= max_duration_seconds <= 3600
    ):
        raise ValueError("Invalid preparation time budget")

    if (
        after is not None
        and not isinstance(after, ArchiveDiscoveryCursor)
    ):
        raise ValueError("Invalid preparation cursor")

    if max_new_operations is None:
        max_new_operations = max_operations

    if (
        type(max_new_operations) is not int
        or not 0 <= max_new_operations <= max_operations
    ):
        raise ValueError("Invalid new operation limit")

    started = monotonic()

    attempts = []

    options = {
        "source_volume_id": source_volume_id,
        "destination_volume_id": destination_volume_id,
        "camera_id": camera_id,
        "incoming_root": incoming_root,
        "log_path": log_path,
        "ftp_directory": ftp_directory,
        "ftp_username": ftp_username,
    }

    discovery = discover_archive_candidates(
        connection,
        binding,
        limit=max_operations,
        after=after,
        new_limit=max_new_operations,
        **options,
    )

    def result(state, reason):

        return ArchiveBatchReport(
            state=state,
            reason=reason,
            discovery=discovery,
            attempts=tuple(attempts),
            duration_seconds=monotonic() - started,
            next_cursor=(
                ArchiveDiscoveryCursor.from_item(
                    attempts[-1].candidate
                )
                if attempts else after
            ),
        )

    if discovery.state == DiscoveryState.WAIT:

        return result(
            ArchiveBatchState.WAIT,
            discovery.reason,
        )

    if discovery.state == DiscoveryState.REVIEW:

        return result(
            ArchiveBatchState.REVIEW,
            discovery.reason,
        )

    if not discovery.selected:

        return result(
            ArchiveBatchState.IDLE,
            "No eligible preparation candidates",
        )

    new_candidates = sum(
        item.state == DiscoveryItemState.NEW
        for item in discovery.selected
    )

    if (
        len(discovery.selected) > max_operations
        or new_candidates > max_new_operations
        or len({item.path for item in discovery.selected})
        != len(discovery.selected)
        or any(
            item.state not in (
                DiscoveryItemState.NEW,
                DiscoveryItemState.REFRESH,
            )
            for item in discovery.selected
        )
    ):
        return result(
            ArchiveBatchState.STOPPED,
            "Discovery selection violates preparation limits",
        )

    for candidate in discovery.selected:

        if monotonic() - started >= max_duration_seconds:

            return result(
                ArchiveBatchState.STOPPED,
                "Preparation time budget reached",
            )

        if candidate.snapshot is None:

            return result(
                ArchiveBatchState.STOPPED,
                "Missing discovered recording snapshot",
            )

        preparation = prepare_archive_operation(
            connection,
            binding,
            candidate.path,
            expected_snapshot=candidate.snapshot,
            allow_new_reservation=(
                candidate.state == DiscoveryItemState.NEW
            ),
            **options,
        )

        attempts.append(
            ArchiveBatchAttempt(
                candidate=candidate,
                preparation=preparation,
            )
        )

        if connection.in_transaction:

            connection.rollback()

            return result(
                ArchiveBatchState.STOPPED,
                "Preparation left an open transaction",
            )

    return result(
        ArchiveBatchState.FINISHED,
        "Selected preparation candidates processed",
    )
