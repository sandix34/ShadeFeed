"""Command-line entry point for concurrent ShadeFeed ingestion."""

import argparse
import fcntl
import logging
import math
import os
import signal
import sqlite3

from pathlib import Path, PurePosixPath
from contextlib import closing, contextmanager

from .sqlite_store import (
    connect_database,
    initialize_database,
)

from .ingestion_cli import StopRequest

from .log_cycle import LogCycle

from .qualification_engine import QualificationEngine

from .qualification_worker import QualificationWorker

from .concurrent_coordinator import (
    ConcurrentIngestionCoordinator,
)


LOGGER = logging.getLogger(__name__)


@contextmanager
def exclusive_database_lock(db_path):
    """Prevent concurrent instances using the same database."""

    lock_path = db_path.with_name(
        db_path.name + ".lock"
    )

    with lock_path.open("a") as lock:

        try:
            fcntl.flock(
                lock.fileno(),
                fcntl.LOCK_EX | fcntl.LOCK_NB,
            )

        except BlockingIOError as error:

            raise RuntimeError(
                "An ingestion instance already holds the database lock"
            ) from error

        yield


def configure_database(connection):
    """Enable SQLite settings for concurrent ingestion."""

    mode = connection.execute(
        "PRAGMA journal_mode=WAL"
    ).fetchone()[0]

    if mode.lower() != "wal":
        raise RuntimeError("SQLite WAL mode unavailable")

    connection.execute("PRAGMA synchronous=FULL")
    connection.execute("PRAGMA busy_timeout=5000")


def main(argv=None):

    parser = argparse.ArgumentParser(
        description="ShadeFeed concurrent ingestion"
    )

    parser.add_argument("--db", required=True)

    parser.add_argument(
        "--log",
        default="/var/log/vsftpd.log",
    )

    parser.add_argument(
        "--incoming-root",
        default="/srv/shadefeed/umbra/incoming",
    )

    parser.add_argument(
        "--transfer-directory",
        default="/incoming",
    )

    parser.add_argument(
        "--ftp-username",
        default="umbra_ftp",
    )

    parser.add_argument(
        "--interval",
        type=float,
        default=5.0,
    )

    parser.add_argument(
        "--transfer-timeout",
        type=float,
        default=600.0,
    )

    parser.add_argument(
        "--transfer-batch-limit",
        type=int,
        default=500,
    )

    parser.add_argument(
        "--stability-seconds",
        type=float,
        default=15.0,
    )

    parser.add_argument(
        "--max-jobs",
        type=int,
        default=1,
    )

    args = parser.parse_args(argv)

    for name in (
        "interval",
        "transfer_timeout",
        "stability_seconds",
    ):

        value = getattr(args, name)

        if not math.isfinite(value) or value <= 0:
            parser.error(f"Invalid {name}")

    if args.transfer_batch_limit <= 0:
        parser.error("Invalid transfer batch limit")

    if args.max_jobs <= 0:
        parser.error("Invalid qualification budget")

    root = Path(args.incoming_root)

    if not root.is_absolute() or ".." in root.parts:
        parser.error("Invalid incoming root")

    directory = PurePosixPath(args.transfer_directory)

    if not directory.is_absolute() or ".." in directory.parts:
        parser.error("Invalid transfer directory")

    if not args.ftp_username.strip():
        parser.error("Invalid FTP username")

    db_path = Path(args.db).expanduser().resolve()

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
    )

    stop = StopRequest()

    previous_int = signal.signal(
        signal.SIGINT,
        stop.request_stop,
    )

    previous_term = signal.signal(
        signal.SIGTERM,
        stop.request_stop,
    )

    previous_log = None
    previous_qualification = None

    def report_logs(report):

        nonlocal previous_log

        readiness = (
            report.logs_ready,
            report.scanned_sources,
            report.failed_sources,
        )

        if (
            readiness != previous_log
            or report.new_lines
            or report.processed_events
            or report.expired_attempts
        ):

            LOGGER.info("Log cycle: %s", report)

        previous_log = readiness

    def report_qualification(report):

        nonlocal previous_qualification

        if (
            report != previous_qualification
            or report.get("qualified", 0)
        ):

            LOGGER.info("Qualification: %s", report)

        previous_qualification = report

    @contextmanager
    def engine_context():

        with closing(connect_database(db_path)) as connection:

            configure_database(connection)

            yield QualificationEngine(
                connection,
                incoming_root=root,
                ftp_directory=str(directory),
                ftp_username=args.ftp_username,
                max_jobs=args.max_jobs,
                max_deep_decodes=1,
                stability_seconds=args.stability_seconds,
            )

    try:

        with exclusive_database_lock(db_path):

            with closing(connect_database(db_path)) as connection:

                configure_database(connection)

                initialize_database(connection)

                logs = LogCycle(
                    connection,
                    log_path=args.log,
                    transfer_directory=str(directory),
                    batch_limit=args.transfer_batch_limit,
                    transfer_timeout=args.transfer_timeout,
                )

                worker = QualificationWorker(
                    engine_context
                )

                coordinator = ConcurrentIngestionCoordinator(
                    logs,
                    worker,
                )

                LOGGER.info(
                    "Concurrent ingestion started: %s",
                    db_path,
                )

                cycles = coordinator.run(
                    stop,
                    interval=args.interval,
                    on_log_report=report_logs,
                    on_qualification_report=report_qualification,
                )

                LOGGER.info(
                    "Concurrent ingestion stopped after %d cycles",
                    cycles,
                )

    except (
        sqlite3.Error,
        OSError,
        RuntimeError,
        ValueError,
    ) as error:

        LOGGER.error("Ingestion failed: %s", error)

        return 1

    finally:

        signal.signal(signal.SIGINT, previous_int)
        signal.signal(signal.SIGTERM, previous_term)

    return 0


if __name__ == "__main__":

    os.umask(0o077)

    raise SystemExit(main())