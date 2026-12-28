"""Read-only assessment of operational ingestion log readiness."""

import os
import sqlite3
import stat

from contextlib import ExitStack
from dataclasses import dataclass
from enum import Enum
from pathlib import Path

from wildlife_station.ingestion.log_scanner import (
    discover_log_paths,
)

from wildlife_station.ingestion.log_reader import (
    verify_log_anchor,
)

from wildlife_station.ingestion.sqlite_store import (
    find_latest_source,
    get_checkpoint,
    get_log_anchor,
)


class ReadinessState(str, Enum):

    READY = "READY"
    PENDING = "PENDING"
    CHANGED = "CHANGED"
    UNAVAILABLE = "UNAVAILABLE"
    UNSUPPORTED = "UNSUPPORTED"
    INCONSISTENT = "INCONSISTENT"


@dataclass(frozen=True)
class LogObservation:

    path: Path
    state: ReadinessState
    reason: str
    source_id: int | None = None
    size: int | None = None
    checkpoint: int | None = None


@dataclass(frozen=True)
class IngestionReadiness:

    state: ReadinessState
    reason: str
    logs: tuple = ()
    latest_event_id: int | None = None
    transfer_cursor: int | None = None
    active_transfers: int | None = None

    @property
    def ready(self):

        return self.state == ReadinessState.READY


def _snapshot(info):

    return (
        info.st_dev,
        info.st_ino,
        info.st_size,
        info.st_mtime_ns,
        info.st_ctime_ns,
        info.st_mode,
    )


def _inspect_log(connection, path, stream, info):
    """Compare one physical log with its persistent checkpoint."""

    source = find_latest_source(
        connection,
        info.st_dev,
        info.st_ino,
    )

    if source is None:

        return LogObservation(
            path,
            ReadinessState.PENDING,
            "Physical log source is not registered",
            size=info.st_size,
        )

    source_id, generation, known_path = source

    checkpoint = get_checkpoint(
        connection, source_id
    )

    def observation(state, reason):

        return LogObservation(
            path=path,
            state=state,
            reason=reason,
            source_id=source_id,
            size=info.st_size,
            checkpoint=checkpoint,
        )

    if (
        type(checkpoint) is not int
        or checkpoint < 0
        or checkpoint > info.st_size
    ):
        return observation(
            ReadinessState.INCONSISTENT,
            "Invalid log checkpoint",
        )

    if known_path != str(path):

        return observation(
            ReadinessState.PENDING,
            "Log path registration is not current",
        )

    try:

        if (
            checkpoint == 0
            and get_log_anchor(connection, source_id)
            is not None
        ):
            raise ValueError("Unexpected historical anchor")

        verify_log_anchor(
            connection,
            source_id,
            stream,
            checkpoint,
        )

    except (ValueError, TypeError, UnicodeError):

        return observation(
            ReadinessState.INCONSISTENT,
            "Historical log anchor verification failed",
        )

    if checkpoint != info.st_size:

        return observation(
            ReadinessState.PENDING,
            "Physical log contains unread bytes",
        )

    return observation(
        ReadinessState.READY,
        "Physical log and checkpoint match",
    )


def assess_ingestion_readiness(
    connection,
    log_path=Path("/var/log/vsftpd.log"),
):
    """Assess detected log readiness without writing to ingestion."""

    if connection.in_transaction:
        raise ValueError("Active transaction not allowed")

    if connection.execute(
        "PRAGMA query_only"
    ).fetchone()[0] != 1:
        raise ValueError("Read-only ingestion connection required")

    log_path = Path(log_path)

    if (
        not log_path.is_absolute()
        or ".." in log_path.parts
        or not log_path.name
    ):
        raise ValueError("Invalid log path")

    observations = []
    opened = []
    identities = set()

    latest_event = None
    cursor = None
    active_transfers = None

    def report(state, reason):

        return IngestionReadiness(
            state=state,
            reason=reason,
            logs=tuple(observations),
            latest_event_id=latest_event,
            transfer_cursor=cursor,
            active_transfers=active_transfers,
        )

    try:

        if (
            log_path.parent.resolve(strict=True)
            != log_path.parent
        ):
            return report(
                ReadinessState.UNAVAILABLE,
                "Unexpected log directory redirection",
            )

        paths, unsupported = discover_log_paths(log_path)

        if unsupported:

            return report(
                ReadinessState.UNSUPPORTED,
                "Unsupported log archives detected",
            )

        if not paths:

            return report(
                ReadinessState.UNAVAILABLE,
                "No log files discovered",
            )

        initial_version = connection.execute(
            "PRAGMA data_version"
        ).fetchone()[0]

        with ExitStack() as stack:

            connection.execute("BEGIN")

            try:

                for path in paths:

                    try:

                        fd = os.open(
                            path,
                            os.O_RDONLY
                            | os.O_NOFOLLOW
                            | os.O_NONBLOCK
                            | os.O_CLOEXEC,
                        )

                        stack.callback(os.close, fd)

                        info = os.fstat(fd)

                        if not stat.S_ISREG(info.st_mode):

                            return report(
                                ReadinessState.UNAVAILABLE,
                                "Unsafe physical log file",
                            )

                        if (
                            _snapshot(info)
                            != _snapshot(path.lstat())
                        ):
                            return report(
                                ReadinessState.CHANGED,
                                "Log identity changed during opening",
                            )

                        identity = (
                            info.st_dev,
                            info.st_ino,
                        )

                        if identity in identities:

                            return report(
                                ReadinessState.INCONSISTENT,
                                "Duplicate physical log identity",
                            )

                        identities.add(identity)

                        stream = stack.enter_context(
                            os.fdopen(
                                fd,
                                "rb",
                                closefd=False,
                            )
                        )

                        opened.append(
                            (path, fd, _snapshot(info))
                        )

                        observation = _inspect_log(
                            connection,
                            path,
                            stream,
                            info,
                        )

                        observations.append(observation)

                    except OSError:

                        return report(
                            ReadinessState.UNAVAILABLE,
                            "Unable to inspect physical log",
                        )

                latest_event = connection.execute(
                    """
                    SELECT COALESCE(MAX(id), 0)
                    FROM log_events
                    """
                ).fetchone()[0]

                cursor_row = connection.execute(
                    """
                    SELECT last_event_id
                    FROM transfer_cursor
                    WHERE id = 1
                    """
                ).fetchone()

                active_transfers = connection.execute(
                    """
                    SELECT COUNT(*)
                    FROM transfer_attempts
                    WHERE state = 'IN_PROGRESS'
                    """
                ).fetchone()[0]

                if cursor_row is None:

                    return report(
                        ReadinessState.INCONSISTENT,
                        "Transfer cursor is missing",
                    )

                cursor = cursor_row[0]

            finally:

                connection.rollback()

            for path, fd, initial in opened:

                try:

                    unchanged = (
                        initial
                        == _snapshot(os.fstat(fd))
                        == _snapshot(path.lstat())
                    )

                except OSError:

                    unchanged = False

                if not unchanged:

                    return report(
                        ReadinessState.CHANGED,
                        "Physical log changed during assessment",
                    )

            final_paths, final_unsupported = (
                discover_log_paths(log_path)
            )

            if (
                paths != final_paths
                or unsupported != final_unsupported
            ):
                return report(
                    ReadinessState.CHANGED,
                    "Log discovery changed during assessment",
                )

            final_version = connection.execute(
                "PRAGMA data_version"
            ).fetchone()[0]

            if initial_version != final_version:

                return report(
                    ReadinessState.CHANGED,
                    "Ingestion database changed during assessment",
                )

            for observation in observations:

                if observation.state != ReadinessState.READY:

                    return report(
                        observation.state,
                        observation.reason,
                    )

            if (
                type(cursor) is not int
                or cursor < 0
                or cursor > latest_event
            ):
                return report(
                    ReadinessState.INCONSISTENT,
                    "Invalid transfer cursor",
                )

            if cursor != latest_event:

                return report(
                    ReadinessState.PENDING,
                    "Transfer correlation has not caught up",
                )

            return report(
                ReadinessState.READY,
                "Observed logs and transfer correlation are current",
            )

    except (OSError, sqlite3.Error):

        return report(
            ReadinessState.UNAVAILABLE,
            "Unable to complete ingestion readiness assessment",
        )
