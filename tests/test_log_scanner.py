import sqlite3
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from src.wildlife_station.ingestion.log_scanner import (
    discover_log_paths,
    scan_logs,
)
from src.wildlife_station.ingestion.log_reader import ingest_log_path
from src.wildlife_station.ingestion.sqlite_store import (
    connect_database,
    initialize_database,
)


class TestLogScanner(unittest.TestCase):

    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)

        self.directory = Path(directory.name)
        self.log_path = self.directory / "vsftpd.log"

        self.connection = connect_database(":memory:")
        self.addCleanup(self.connection.close)
        initialize_database(self.connection)

    def test_archive_discovery(self):
        for name in (
            "vsftpd.log",
            "vsftpd.log.1",
            "vsftpd.log.2",
            "vsftpd.log.10",
            "vsftpd.log.3.gz",
            "other.log",
        ):
            (self.directory / name).touch()

        paths, unsupported = discover_log_paths(self.log_path)

        self.assertEqual(
            [path.name for path in paths],
            [
                "vsftpd.log.10",
                "vsftpd.log.2",
                "vsftpd.log.1",
                "vsftpd.log",
            ],
        )

        self.assertEqual(
            [path.name for path in unsupported],
            ["vsftpd.log.3.gz"],
        )

    def test_scan_and_replay(self):
        self.log_path.write_bytes(b"active\n")
        archive = self.directory / "vsftpd.log.1"
        archive.write_bytes(b"archive\n")

        results = scan_logs(self.connection, self.log_path)

        self.assertEqual(
            [result["processed"] for result in results],
            [1, 1],
        )

        results = scan_logs(self.connection, self.log_path)

        self.assertEqual(
            [result["processed"] for result in results],
            [0, 0],
        )

    def test_missing_active_log(self):
        archive = self.directory / "vsftpd.log.1"
        archive.write_bytes(b"archive\n")

        results = scan_logs(self.connection, self.log_path)

        self.assertEqual(results[0]["status"], "SCANNED")
        self.assertEqual(results[1]["status"], "ERROR")
        self.assertIn("FileNotFoundError", results[1]["error"])

    def test_inaccessible_archive(self):
        archive = self.directory / "vsftpd.log.1"
        archive.touch()
        self.log_path.write_bytes(b"active\n")

        def simulated_ingestion(connection, path):
            if path == archive:
                raise PermissionError("Test access denied")
            return ingest_log_path(connection, path)

        with patch(
            "src.wildlife_station.ingestion.log_scanner.ingest_log_path",
            side_effect=simulated_ingestion,
        ):
            results = scan_logs(self.connection, self.log_path)

        self.assertEqual(results[0]["status"], "ERROR")
        self.assertEqual(results[1]["status"], "SCANNED")
        self.assertEqual(results[1]["processed"], 1)

    def test_invalid_encoding_isolation(self):
        archive = self.directory / "vsftpd.log.1"
        archive.write_bytes(b"first\n\xff\n")

        self.log_path.write_bytes(b"active\n")

        results = scan_logs(self.connection, self.log_path)

        self.assertEqual(results[0]["status"], "ERROR")
        self.assertIsNone(results[0]["processed"])
        self.assertEqual(results[1]["status"], "SCANNED")

        count = self.connection.execute(
            "SELECT COUNT(*) FROM log_events"
        ).fetchone()[0]

        self.assertEqual(count, 2)

    def test_unsupported_archive(self):
        self.log_path.touch()
        (self.directory / "vsftpd.log.1.gz").touch()

        results = scan_logs(self.connection, self.log_path)

        self.assertEqual(results[0]["status"], "SCANNED")
        self.assertEqual(results[1]["status"], "UNSUPPORTED")

    def test_database_error_propagates(self):
        self.log_path.touch()

        with patch(
            "src.wildlife_station.ingestion.log_scanner.ingest_log_path",
            side_effect=sqlite3.OperationalError("Database failure"),
        ):
            with self.assertRaises(sqlite3.OperationalError):
                scan_logs(self.connection, self.log_path)

    def test_idle_scan_without_database_changes(self):
        self.log_path.write_bytes(b"active\n")
        archive = self.directory / "vsftpd.log.1"
        archive.write_bytes(b"archive\n")

        scan_logs(self.connection, self.log_path)

        before = self.connection.total_changes

        scan_logs(self.connection, self.log_path)

        self.assertEqual(
            self.connection.total_changes,
            before,
        )