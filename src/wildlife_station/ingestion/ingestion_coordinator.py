"""Coordinate FTPS ingestion and media qualification."""

import math
import time

from dataclasses import dataclass

from .log_cycle import LogCycleReport


@dataclass(frozen=True)
class IngestionCycleReport:
    logs: LogCycleReport
    qualification: dict
    elapsed_seconds: float


class IngestionCoordinator:
    """Coordinate the two ingestion engines."""

    def __init__(
        self,
        log_cycle,
        qualification_engine,
        clock=None,
    ):

        self.log_cycle = log_cycle
        self.qualification_engine = qualification_engine

        self.clock = (
            time.monotonic if clock is None else clock
        )

    def run_cycle(self, stop_event=None):
        """Run one coordinated ingestion cycle."""

        if stop_event is not None and stop_event.is_set():
            return None

        start = self.clock()

        log_report = self.log_cycle.run_cycle()

        qualification_report = (
            self.qualification_engine.run_cycle(
                logs_ready=log_report.logs_ready,
                stop_event=stop_event,
            )
        )

        return IngestionCycleReport(
            logs=log_report,
            qualification=qualification_report,
            elapsed_seconds=self.clock() - start,
        )

    def run(
        self,
        stop_event,
        interval=5.0,
        once=False,
        on_report=None,
    ):
        """Run ingestion until a stop is requested."""

        if (
            isinstance(interval, bool)
            or not isinstance(interval, (int, float))
            or not math.isfinite(interval)
            or interval <= 0
        ):
            raise ValueError("Invalid ingestion interval")

        cycles = 0

        while not stop_event.is_set():

            report = self.run_cycle(
                stop_event=stop_event,
            )

            if report is None:
                break

            cycles += 1

            if on_report is not None:
                on_report(report)

            if once or stop_event.is_set():
                break

            stop_event.wait(interval)

        return cycles