
"""Command-line interface for ShadeFeed ingestion."""

import argparse
import logging
import math
import os
import signal
import sqlite3
import time

from contextlib import closing
from pathlib import PurePosixPath

from .sqlite_store import connect_database, initialize_database
from .log_runner import run_log_ingestion
from .transfer_expiry import DEFAULT_TIMEOUT_SECONDS


class StopRequest:
    """Cooperative stop request for the command-line process."""

    def __init__(self):
        self.requested = False

    def request_stop(self, signum, frame):
        self.requested = True

    def is_set(self):
        return self.requested

    def wait(self, interval):
        if not self.requested:
            time.sleep(interval)


def main(argv=None):
    """Run the ingestion command-line interface."""

    parser = argparse.ArgumentParser(
        description="ShadeFeed FTPS ingestion"
    )

    parser.add_argument("--db", required=True)
    parser.add_argument("--log", default="/var/log/vsftpd.log")
    parser.add_argument("--interval", type=float, default=5.0)

    parser.add_argument(
        "--once",
        action="store_true",
        help="Run one ingestion cycle",
    )

    parser.add_argument(
        "--transfer-directory",
        help="Enable transfer tracking for an FTPS directory",
    )

    parser.add_argument(
        "--transfer-timeout",
        type=float,
        default=DEFAULT_TIMEOUT_SECONDS,
        help="Pending transfer observation timeout in seconds",
    )

    parser.add_argument(
        "--transfer-batch-limit",
        type=int,
        default=500,
        help="Maximum transfer events processed per cycle",
    )

    args = parser.parse_args(argv)

    if not math.isfinite(args.interval) or args.interval <= 0:
        parser.error("--interval must be a positive finite number")

    if (
        not math.isfinite(args.transfer_timeout)
        or args.transfer_timeout <= 0
    ):
        parser.error(
            "--transfer-timeout must be a positive finite number"
        )

    if args.transfer_batch_limit <= 0:
        parser.error(
            "--transfer-batch-limit must be positive"
        )

    if args.transfer_directory is not None:
        directory = PurePosixPath(args.transfer_directory)

        if not directory.is_absolute() or ".." in directory.parts:
            parser.error("Invalid --transfer-directory")

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
    )

    stop_request = StopRequest()

    previous_int = signal.signal(
        signal.SIGINT, stop_request.request_stop
    )

    previous_term = signal.signal(
        signal.SIGTERM, stop_request.request_stop
    )

    try:
        with closing(connect_database(args.db)) as connection:

            initialize_database(connection)

            run_log_ingestion(
                connection,
                args.log,
                stop_request,
                interval=args.interval,
                once=args.once,
                transfer_directory=args.transfer_directory,
                transfer_batch_limit=args.transfer_batch_limit,
                transfer_timeout=args.transfer_timeout,
            )

    except (sqlite3.Error, OSError, ValueError) as error:
        logging.error("Ingestion failed: %s", error)
        return 1

    finally:
        signal.signal(signal.SIGINT, previous_int)
        signal.signal(signal.SIGTERM, previous_term)

    return 0


if __name__ == "__main__":
    os.umask(0o077)
    raise SystemExit(main())
