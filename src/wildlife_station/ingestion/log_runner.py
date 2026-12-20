"""Run periodic FTPS log ingestion for ShadeFeed."""

import logging
import math

from .log_scanner import scan_logs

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

def run_log_ingestion(
    connection,
    log_path,
    stop_event,
    interval=5.0,
    once=False,
):
    """Run periodic ingestion until a stop is requested."""
    if not math.isfinite(interval) or interval <= 0:
        raise ValueError("Invalid scan interval")

    previous_issues = {}
    cycles = 0

    LOGGER.info("Log runner started")

    try:
        while not stop_event.is_set():
            results = scan_logs(connection, log_path)

            previous_issues = report_scan_results(
                results, previous_issues
            )

            cycles += 1

            if once:
                break

            stop_event.wait(interval)

    finally:
        LOGGER.info("Log runner stopped after %d cycles", cycles)

    return cycles