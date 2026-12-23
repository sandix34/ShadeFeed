import sqlite3
import unittest
from threading import Event
from unittest.mock import Mock, patch

from src.wildlife_station.ingestion import log_runner


class TestLogRunner(unittest.TestCase):

    def test_repeated_error_not_logged(self):
        results = [{
            "path": "test.log",
            "status": "ERROR",
            "processed": None,
            "error": "Access denied",
        }]

        with self.assertLogs(log_runner.LOGGER, level="WARNING"):
            issues = log_runner.report_scan_results(results, {})

        with self.assertNoLogs(log_runner.LOGGER, level="INFO"):
            log_runner.report_scan_results(results, issues)

    def test_changed_error_is_logged(self):
        previous = {
            "test.log": ("ERROR", "Access denied")
        }

        results = [{
            "path": "test.log",
            "status": "ERROR",
            "processed": None,
            "error": "File missing",
        }]

        with self.assertLogs(log_runner.LOGGER, level="WARNING"):
            issues = log_runner.report_scan_results(results, previous)

        self.assertEqual(
            issues["test.log"], ("ERROR", "File missing")
        )

    def test_recovery_and_new_lines(self):
        previous = {
            "test.log": ("ERROR", "Access denied")
        }

        results = [{
            "path": "test.log",
            "status": "SCANNED",
            "processed": 2,
            "error": None,
        }]

        with self.assertLogs(log_runner.LOGGER, level="INFO") as logs:
            issues = log_runner.report_scan_results(results, previous)

        self.assertEqual(issues, {})
        self.assertEqual(len(logs.output), 2)

    def test_idle_scan_is_silent(self):
        results = [{
            "path": "test.log",
            "status": "SCANNED",
            "processed": 0,
            "error": None,
        }]

        with self.assertNoLogs(log_runner.LOGGER, level="INFO"):
            log_runner.report_scan_results(results, {})

    def test_single_cycle(self):
        stop_event = Mock()
        stop_event.is_set.return_value = False

        with patch.object(
            log_runner, "scan_logs", return_value=[]
        ) as scanner:

            cycles = log_runner.run_log_ingestion(
                None, "test.log", stop_event, once=True
            )

        self.assertEqual(cycles, 1)
        scanner.assert_called_once()
        stop_event.wait.assert_not_called()

    def test_stop_before_scan(self):
        stop_event = Event()
        stop_event.set()

        with patch.object(log_runner, "scan_logs") as scanner:
            cycles = log_runner.run_log_ingestion(
                None, "test.log", stop_event
            )

        self.assertEqual(cycles, 0)
        scanner.assert_not_called()

    def test_periodic_cycles(self):
        stop_event = Mock()
        stop_event.is_set.side_effect = [False, False, True]

        with patch.object(
            log_runner, "scan_logs", return_value=[]
        ) as scanner:

            cycles = log_runner.run_log_ingestion(
                None, "test.log", stop_event, interval=5
            )

        self.assertEqual(cycles, 2)
        self.assertEqual(scanner.call_count, 2)
        self.assertEqual(stop_event.wait.call_count, 2)
        stop_event.wait.assert_called_with(5)

    def test_invalid_interval(self):
        for interval in (0, -1, float("nan"), float("inf")):
            with self.subTest(interval=interval):
                with self.assertRaises(ValueError):
                    log_runner.run_log_ingestion(
                        None, "test.log", Event(), interval=interval
                    )

    def test_critical_error_propagates(self):
        with patch.object(
            log_runner,
            "scan_logs",
            side_effect=sqlite3.OperationalError("Database failure"),
        ):
            with self.assertRaises(sqlite3.OperationalError):
                log_runner.run_log_ingestion(
                    None, "test.log", Event(), once=True
                )