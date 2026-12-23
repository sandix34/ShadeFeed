"""Coordinate concurrent ingestion and qualification."""

import math


class ConcurrentIngestionCoordinator:
    """Keep FTP ingestion independent of media decoding."""

    def __init__(
        self,
        log_cycle,
        qualification_worker,
    ):

        self.log_cycle = log_cycle
        self.worker = qualification_worker

    def _drain_reports(self, callback):

        while True:

            report = self.worker.poll()

            if report is None:
                break

            if callback is not None:
                callback(report)

    def run(
        self,
        stop_event,
        interval=5.0,
        on_log_report=None,
        on_qualification_report=None,
    ):
        """Run continuous concurrent ingestion."""

        if (
            isinstance(interval, bool)
            or not isinstance(interval, (int, float))
            or not math.isfinite(interval)
            or interval <= 0
        ):
            raise ValueError("Invalid ingestion interval")

        cycles = 0

        if stop_event.is_set():
            return cycles

        self.worker.start()

        try:

            while not stop_event.is_set():

                # Detect worker errors and collect reports.
                self._drain_reports(
                    on_qualification_report
                )

                log_report = self.log_cycle.run_cycle()

                cycles += 1

                if not stop_event.is_set():

                    self.worker.submit(
                        log_report.logs_ready
                    )

                if on_log_report is not None:

                    on_log_report(log_report)

                self._drain_reports(
                    on_qualification_report
                )

                if stop_event.is_set():
                    break

                stop_event.wait(interval)

        finally:

            # Ensure that the worker and its database
            # connection are closed.
            self.worker.close()

        # Collect reports completed during shutdown.
        self._drain_reports(
            on_qualification_report
        )

        return cycles