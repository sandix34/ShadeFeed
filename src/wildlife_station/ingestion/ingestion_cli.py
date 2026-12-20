"""Command-line interface for ShadeFeed ingestion."""

import argparse
import logging
import math
import os
import signal
import sqlite3
import time
from contextlib import closing

from .sqlite_store import connect_database, initialize_database
from .log_runner import run_log_ingestion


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
        description="ShadeFeed FTPS log ingestion"
    )

    parser.add_argument("--db", required=True)
    parser.add_argument("--log", default="/var/log/vsftpd.log")
    parser.add_argument("--interval", type=float, default=5.0)
    parser.add_argument("--once", action="store_true")

    args = parser.parse_args(argv)

    if not math.isfinite(args.interval) or args.interval <= 0:
        parser.error("--interval must be a positive finite number")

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