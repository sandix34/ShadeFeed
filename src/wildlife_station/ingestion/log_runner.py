
"""Run periodic FTPS log ingestion for ShadeFeed."""

import logging
import math

from .log_scanner import scan_logs

from .transfer_expiry import (
    TransferExpiry,
    DEFAULT_TIMEOUT_SECONDS,
)

from .transfer_store import (
    initialize_transfer_store,
    process_transfer_batch,
    expire_pending_attempts,
)


LOGGER = logging.getLogger(__name__)


def report_scan_results(results, previous_issues):
    """Report new events and changes in source errors."""

    current_issues = {}

    for result in results:
        path = result["path"]
        status = result["status"]

        if status == "SCANNED":
            if path in previous_issues:
                LOGGER.info("Scan succeeded again: %s", path)

            if result["processed"] > 0:
                LOGGER.info(
                    "%s: %d new lines",
                    path,
                    result["processed"],
                )

        else:
            issue = (status, result["error"])
            current_issues[path] = issue

            if previous_issues.get(path) != issue:
                LOGGER.warning("%s: %s - %s", path, *issue)

    return current_issues


def run_transfer_cycle(connection, results, expiry, batch_limit):
    """Process new transfer events and observe pending attempts."""

    processed = process_transfer_batch(
        connection,
        limit=batch_limit,
    )

    eligible_sources = {
        result["source_id"]
        for result in results
        if result["status"] == "SCANNED"
        and result.get("source_id") is not None
    }

    expired = expire_pending_attempts(
        connection,
        expiry,
        eligible_sources,
    )

    if processed:
        LOGGER.info(
            "Transfer correlation: %d events processed",
            processed,
        )

    if expired:
        LOGGER.warning(
            "Transfer expiration: %d attempts marked UNKNOWN",
            expired,
        )

    return processed, expired


def run_log_ingestion(
    connection,
    log_path,
    stop_event,
    interval=5.0,
    once=False,
    transfer_directory=None,
    transfer_batch_limit=500,
    transfer_timeout=DEFAULT_TIMEOUT_SECONDS,
):
    """Run periodic ingestion until a stop is requested."""

    if not math.isfinite(interval) or interval <= 0:
        raise ValueError("Invalid scan interval")

    expiry = None

    if transfer_directory is not None:

        if (
            type(transfer_batch_limit) is not int
            or transfer_batch_limit <= 0
        ):
            raise ValueError("Invalid transfer batch limit")

        expiry = TransferExpiry(transfer_timeout)

        initialize_transfer_store(
            connection,
            transfer_directory,
        )

        LOGGER.info("Transfer tracking enabled")

    previous_issues = {}
    cycles = 0

    LOGGER.info("Log runner started")

    try:
        while not stop_event.is_set():

            results = scan_logs(connection, log_path)

            previous_issues = report_scan_results(
                results, previous_issues
            )

            if expiry is not None:
                run_transfer_cycle(
                    connection,
                    results,
                    expiry,
                    transfer_batch_limit,
                )

            cycles += 1

            if once:
                break

            stop_event.wait(interval)

    finally:
        LOGGER.info(
            "Log runner stopped after %d cycles", cycles
        )

    return cycles
