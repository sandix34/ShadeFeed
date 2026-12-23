"""Coordinate one FTPS ingestion cycle."""

from dataclasses import dataclass
from pathlib import Path

from .log_scanner import scan_logs

from .log_runner import (
    report_scan_results,
    run_transfer_cycle,
)

from .transfer_store import (
    initialize_transfer_store,
    get_transfer_cursor,
)

from .transfer_expiry import (
    TransferExpiry,
    DEFAULT_TIMEOUT_SECONDS,
)


@dataclass(frozen=True)
class LogCycleReport:
    scanned_sources: int
    failed_sources: int
    new_lines: int
    processed_events: int
    expired_attempts: int
    caught_up: bool

    @property
    def logs_ready(self):
        """Return whether qualification may proceed."""

        return (
            self.scanned_sources > 0
            and self.failed_sources == 0
            and self.caught_up
        )


class LogCycle:
    """Maintain log ingestion state across cycles."""

    def __init__(
        self,
        connection,
        log_path="/var/log/vsftpd.log",
        transfer_directory="/incoming",
        batch_limit=500,
        transfer_timeout=DEFAULT_TIMEOUT_SECONDS,
    ):

        if type(batch_limit) is not int or batch_limit <= 0:
            raise ValueError("Invalid transfer batch limit")

        self.connection = connection
        self.log_path = Path(log_path)
        self.batch_limit = batch_limit
        self.expiry = TransferExpiry(transfer_timeout)

        self.previous_issues = {}

        initialize_transfer_store(
            connection,
            transfer_directory,
        )

    def run_cycle(self):
        """Scan logs and correlate a bounded event batch."""

        results = scan_logs(
            self.connection,
            self.log_path,
        )

        self.previous_issues = report_scan_results(
            results,
            self.previous_issues,
        )

        scanned = [
            result
            for result in results
            if result["status"] == "SCANNED"
        ]

        failed = len(results) - len(scanned)

        scan_complete = bool(scanned) and failed == 0

        # Do not expire pending transfers while
        # log evidence is incomplete.
        eligible_results = results if scan_complete else []

        processed, expired = run_transfer_cycle(
            self.connection,
            eligible_results,
            self.expiry,
            self.batch_limit,
        )

        latest_event = self.connection.execute("""
            SELECT COALESCE(MAX(id), 0)
            FROM log_events
        """).fetchone()[0]

        cursor = get_transfer_cursor(
            self.connection
        )

        return LogCycleReport(
            scanned_sources=len(scanned),
            failed_sources=failed,
            new_lines=sum(
                result["processed"]
                for result in scanned
            ),
            processed_events=processed,
            expired_attempts=expired,
            caught_up=cursor == latest_event,
        )