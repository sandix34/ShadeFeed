import sqlite3
import unittest

from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from src.wildlife_station.ingestion.log_cycle import (
    LogCycle,
)

from src.wildlife_station.ingestion.log_reader import (
    ingest_log_path,
)

from src.wildlife_station.ingestion.sqlite_store import (
    connect_database,
    initialize_database,
)


class TestLogCycle(unittest.TestCase):

    def setUp(self):

        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)

        self.root = Path(directory.name)
        self.log_path = self.root / "vsftpd.log"

        self.connection = connect_database(":memory:")
        self.addCleanup(self.connection.close)

        initialize_database(self.connection)

    def create_cycle(self, **kwargs):

        return LogCycle(
            self.connection,
            log_path=self.log_path,
            **kwargs,
        )

    def test_successful_cycle_and_replay(self):

        self.log_path.write_bytes(b"first\nsecond\n")

        cycle = self.create_cycle()

        report = cycle.run_cycle()

        self.assertEqual(report.scanned_sources, 1)
        self.assertEqual(report.failed_sources, 0)
        self.assertEqual(report.new_lines, 2)
        self.assertEqual(report.processed_events, 2)
        self.assertTrue(report.caught_up)
        self.assertTrue(report.logs_ready)

        before = self.connection.total_changes

        report = cycle.run_cycle()

        self.assertEqual(report.new_lines, 0)
        self.assertEqual(report.processed_events, 0)
        self.assertTrue(report.logs_ready)

        self.assertEqual(
            self.connection.total_changes,
            before,
        )

    def test_backlog_blocks_qualification(self):

        self.log_path.write_bytes(b"a\nb\nc\n")

        cycle = self.create_cycle(batch_limit=2)

        report = cycle.run_cycle()

        self.assertEqual(report.new_lines, 3)
        self.assertEqual(report.processed_events, 2)
        self.assertFalse(report.caught_up)
        self.assertFalse(report.logs_ready)

        report = cycle.run_cycle()

        self.assertEqual(report.new_lines, 0)
        self.assertEqual(report.processed_events, 1)
        self.assertTrue(report.caught_up)
        self.assertTrue(report.logs_ready)

    def test_missing_active_log_and_recovery(self):

        cycle = self.create_cycle()

        report = cycle.run_cycle()

        self.assertEqual(report.scanned_sources, 0)
        self.assertEqual(report.failed_sources, 1)
        self.assertFalse(report.logs_ready)

        self.log_path.write_bytes(b"recovered\n")

        report = cycle.run_cycle()

        self.assertEqual(report.scanned_sources, 1)
        self.assertEqual(report.failed_sources, 0)
        self.assertTrue(report.logs_ready)

    def test_inaccessible_archive_blocks_qualification(self):

        self.log_path.write_bytes(b"active\n")

        archive = self.root / "vsftpd.log.1"
        archive.write_bytes(b"archive\n")

        cycle = self.create_cycle()

        def simulated_ingestion(connection, path):

            if path == archive:
                raise PermissionError("Test access denied")

            return ingest_log_path(connection, path)

        with patch(
            "src.wildlife_station.ingestion.log_scanner.ingest_log_path",
            side_effect=simulated_ingestion,
        ):

            report = cycle.run_cycle()

        self.assertEqual(report.scanned_sources, 1)
        self.assertEqual(report.failed_sources, 1)
        self.assertEqual(report.processed_events, 1)
        self.assertFalse(report.logs_ready)

        report = cycle.run_cycle()

        self.assertEqual(report.scanned_sources, 2)
        self.assertEqual(report.failed_sources, 0)
        self.assertTrue(report.logs_ready)

    def test_unsupported_archive_blocks_qualification(self):

        self.log_path.touch()

        archive = self.root / "vsftpd.log.1.gz"
        archive.touch()

        cycle = self.create_cycle()

        report = cycle.run_cycle()

        self.assertEqual(report.scanned_sources, 1)
        self.assertEqual(report.failed_sources, 1)
        self.assertFalse(report.logs_ready)

        archive.unlink()

        report = cycle.run_cycle()

        self.assertTrue(report.logs_ready)

    def test_database_error_propagates(self):

        self.log_path.touch()

        cycle = self.create_cycle()

        with patch(
            "src.wildlife_station.ingestion.log_cycle.scan_logs",
            side_effect=sqlite3.OperationalError(
                "Database failure"
            ),
        ):

            with self.assertRaises(sqlite3.OperationalError):
                cycle.run_cycle()

    def test_invalid_batch_limit(self):

        for value in (0, -1, True, 1.5, None):

            with self.subTest(value=value):

                with self.assertRaises(ValueError):
                    self.create_cycle(batch_limit=value)


if __name__ == "__main__":
    unittest.main()