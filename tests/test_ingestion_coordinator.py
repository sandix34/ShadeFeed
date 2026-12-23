import unittest

from threading import Event
from unittest.mock import Mock, call

from src.wildlife_station.ingestion.log_cycle import (
    LogCycleReport,
)

from src.wildlife_station.ingestion.ingestion_coordinator import (
    IngestionCoordinator,
)


class TestIngestionCoordinator(unittest.TestCase):

    def setUp(self):

        self.log_cycle = Mock()
        self.engine = Mock()
        self.stop_event = Event()

        self.ready_report = LogCycleReport(
            scanned_sources=4,
            failed_sources=0,
            new_lines=5,
            processed_events=5,
            expired_attempts=0,
            caught_up=True,
        )

        self.log_cycle.run_cycle.return_value = (
            self.ready_report
        )

        self.engine.run_cycle.return_value = {
            "qualified": 2,
            "cache_hits": 10,
            "blocked": 0,
        }

        self.coordinator = IngestionCoordinator(
            self.log_cycle,
            self.engine,
        )

    def test_cycle_order_and_duration(self):

        sequence = Mock()

        sequence.attach_mock(
            self.log_cycle, "logs"
        )

        sequence.attach_mock(
            self.engine, "qualification"
        )

        clock = Mock(side_effect=[10.0, 10.5])

        coordinator = IngestionCoordinator(
            self.log_cycle,
            self.engine,
            clock=clock,
        )

        report = coordinator.run_cycle(
            self.stop_event
        )

        self.assertEqual(
            sequence.mock_calls,
            [
                call.logs.run_cycle(),
                call.qualification.run_cycle(
                    logs_ready=True,
                    stop_event=self.stop_event,
                ),
            ],
        )

        self.assertEqual(report.logs, self.ready_report)
        self.assertEqual(report.qualification["qualified"], 2)
        self.assertEqual(report.elapsed_seconds, 0.5)

    def test_incomplete_logs(self):

        self.log_cycle.run_cycle.return_value = (
            LogCycleReport(
                scanned_sources=3,
                failed_sources=1,
                new_lines=0,
                processed_events=0,
                expired_attempts=0,
                caught_up=True,
            )
        )

        self.coordinator.run_cycle(self.stop_event)

        self.engine.run_cycle.assert_called_once_with(
            logs_ready=False,
            stop_event=self.stop_event,
        )

    def test_stop_before_cycle(self):

        self.stop_event.set()

        report = self.coordinator.run_cycle(
            self.stop_event
        )

        self.assertIsNone(report)
        self.log_cycle.run_cycle.assert_not_called()
        self.engine.run_cycle.assert_not_called()

    def test_stop_during_log_cycle(self):

        def scan_and_stop():

            self.stop_event.set()

            return self.ready_report

        self.log_cycle.run_cycle.side_effect = (
            scan_and_stop
        )

        self.coordinator.run_cycle(self.stop_event)

        self.assertTrue(self.stop_event.is_set())

        self.engine.run_cycle.assert_called_once_with(
            logs_ready=True,
            stop_event=self.stop_event,
        )

    def test_run_once(self):

        callback = Mock()

        cycles = self.coordinator.run(
            self.stop_event,
            once=True,
            on_report=callback,
        )

        self.assertEqual(cycles, 1)
        self.assertEqual(callback.call_count, 1)
        self.assertEqual(self.log_cycle.run_cycle.call_count, 1)

    def test_run_until_stop(self):

        reports = []

        def callback(report):

            reports.append(report)

            if len(reports) == 3:
                self.stop_event.set()

        cycles = self.coordinator.run(
            self.stop_event,
            interval=0.001,
            on_report=callback,
        )

        self.assertEqual(cycles, 3)
        self.assertEqual(len(reports), 3)
        self.assertEqual(self.engine.run_cycle.call_count, 3)

    def test_invalid_interval(self):

        for value in (
            0, -1, True, None, "5",
            float("inf"), float("nan"),
        ):

            with self.subTest(value=value):

                with self.assertRaises(ValueError):

                    self.coordinator.run(
                        self.stop_event,
                        interval=value,
                    )

    def test_log_error_propagates(self):

        self.log_cycle.run_cycle.side_effect = (
            RuntimeError("Log failure")
        )

        with self.assertRaises(RuntimeError):

            self.coordinator.run_cycle(
                self.stop_event
            )

        self.engine.run_cycle.assert_not_called()

    def test_qualification_error_propagates(self):

        self.engine.run_cycle.side_effect = (
            RuntimeError("Qualification failure")
        )

        with self.assertRaises(RuntimeError):

            self.coordinator.run_cycle(
                self.stop_event
            )


if __name__ == "__main__":
    unittest.main()