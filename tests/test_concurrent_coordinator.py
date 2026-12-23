import unittest

from collections import deque
from contextlib import contextmanager
from threading import Event
from unittest.mock import Mock, call

from src.wildlife_station.ingestion.log_cycle import (
    LogCycleReport,
)

from src.wildlife_station.ingestion.qualification_worker import (
    QualificationWorker,
)

from src.wildlife_station.ingestion.concurrent_coordinator import (
    ConcurrentIngestionCoordinator,
)


class TestConcurrentCoordinator(unittest.TestCase):

    def setUp(self):

        self.logs = Mock()
        self.worker = Mock()
        self.stop = Event()

        self.worker.poll.return_value = None

        self.ready = LogCycleReport(
            scanned_sources=4,
            failed_sources=0,
            new_lines=0,
            processed_events=0,
            expired_attempts=0,
            caught_up=True,
        )

        self.blocked = LogCycleReport(
            scanned_sources=3,
            failed_sources=1,
            new_lines=0,
            processed_events=0,
            expired_attempts=0,
            caught_up=True,
        )

        self.logs.run_cycle.return_value = self.ready

        self.coordinator = ConcurrentIngestionCoordinator(
            self.logs,
            self.worker,
        )

    def test_stop_before_start(self):

        self.stop.set()

        count = self.coordinator.run(self.stop)

        self.assertEqual(count, 0)
        self.worker.start.assert_not_called()
        self.logs.run_cycle.assert_not_called()

    def test_readiness_transmission(self):

        self.logs.run_cycle.side_effect = [
            self.ready,
            self.blocked,
            self.ready,
        ]

        reports = []

        def callback(report):

            reports.append(report)

            if len(reports) == 3:
                self.stop.set()

        count = self.coordinator.run(
            self.stop,
            interval=0.001,
            on_log_report=callback,
        )

        self.assertEqual(count, 3)

        self.assertEqual(
            self.worker.submit.call_args_list,
            [
                call(True),
                call(False),
                call(True),
            ],
        )

        self.worker.start.assert_called_once()
        self.worker.close.assert_called_once()

    def test_reports_drained_including_shutdown(self):

        reports = deque([
            {"qualified": 1},
            {"cache_hits": 1},
        ])

        def poll():

            if reports:
                return reports.popleft()

            return None

        self.worker.poll.side_effect = poll

        self.worker.close.side_effect = lambda: (
            reports.append({"deep_decodes": 1})
        )

        received = []

        self.coordinator.run(
            self.stop,
            on_log_report=lambda report: self.stop.set(),
            on_qualification_report=received.append,
        )

        self.assertEqual(
            received,
            [
                {"qualified": 1},
                {"cache_hits": 1},
                {"deep_decodes": 1},
            ],
        )

    def test_worker_failure_closes_worker(self):

        self.worker.poll.side_effect = (
            RuntimeError("Worker failure")
        )

        with self.assertRaises(RuntimeError):

            self.coordinator.run(self.stop)

        self.worker.close.assert_called_once()
        self.logs.run_cycle.assert_not_called()

    def test_log_failure_closes_worker(self):

        self.logs.run_cycle.side_effect = (
            RuntimeError("Log failure")
        )

        with self.assertRaises(RuntimeError):

            self.coordinator.run(self.stop)

        self.worker.close.assert_called_once()

    def test_submit_failure_closes_worker(self):

        self.worker.submit.side_effect = (
            RuntimeError("Submit failure")
        )

        with self.assertRaises(RuntimeError):

            self.coordinator.run(self.stop)

        self.worker.close.assert_called_once()

    def test_invalid_interval(self):

        for value in (
            0, -1, True, None, "5",
            float("inf"), float("nan"),
        ):

            with self.subTest(value=value):

                with self.assertRaises(ValueError):

                    self.coordinator.run(
                        self.stop,
                        interval=value,
                    )

        self.worker.start.assert_not_called()

    def test_stop_during_log_scan(self):

        def scan_and_stop():

            self.stop.set()

            return self.ready

        self.logs.run_cycle.side_effect = scan_and_stop

        count = self.coordinator.run(self.stop)

        self.assertEqual(count, 1)
        self.worker.submit.assert_not_called()
        self.worker.close.assert_called_once()

    def test_log_cycles_continue_while_worker_busy(self):

        started = Event()
        release = Event()

        engine = Mock()

        def run_cycle(**kwargs):

            started.set()

            if not release.wait(3):
                raise RuntimeError("Test timeout")

            return {"deep_decodes": 1}

        engine.run_cycle.side_effect = run_cycle

        @contextmanager
        def engine_context():
            yield engine

        worker = QualificationWorker(engine_context)

        coordinator = ConcurrentIngestionCoordinator(
            self.logs,
            worker,
        )

        log_reports = []
        qualification_reports = []

        def on_log(report):

            log_reports.append(report)

            if len(log_reports) == 1:

                self.assertTrue(started.wait(2))

            elif len(log_reports) == 2:

                self.assertFalse(release.is_set())

                self.stop.set()
                release.set()

        count = coordinator.run(
            self.stop,
            interval=0.001,
            on_log_report=on_log,
            on_qualification_report=qualification_reports.append,
        )

        self.assertEqual(count, 2)

        self.assertEqual(
            qualification_reports,
            [{"deep_decodes": 1}],
        )


if __name__ == "__main__":
    unittest.main()