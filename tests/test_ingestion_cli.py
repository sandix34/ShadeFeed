import sqlite3
import subprocess
import sys
import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from src.wildlife_station.ingestion.ingestion_cli import StopRequest


class TestIngestionCLI(unittest.TestCase):

    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)

        self.directory = Path(directory.name)
        self.db_path = self.directory / "ingestion.db"
        self.log_path = self.directory / "vsftpd.log"

    def run_cli(self, *args):
        return subprocess.run(
            [
                sys.executable,
                "-m",
                "src.wildlife_station.ingestion.ingestion_cli",
                *args,
            ],
            capture_output=True,
            text=True,
            timeout=10,
        )

    def test_help(self):
        result = self.run_cli("--help")

        self.assertEqual(result.returncode, 0)
        self.assertIn("--db", result.stdout)

    def test_missing_database_argument(self):
        result = self.run_cli("--once")

        self.assertEqual(result.returncode, 2)

    def test_invalid_interval(self):
        for interval in ("0", "-1", "nan", "inf"):
            with self.subTest(interval=interval):
                result = self.run_cli(
                    "--db", str(self.db_path),
                    f"--interval={interval}",
                    "--once",
                )

                self.assertEqual(result.returncode, 2)
                self.assertFalse(self.db_path.exists())

    def test_once_and_persistent_resume(self):
        self.log_path.write_bytes(b"first\n")

        args = (
            "--db", str(self.db_path),
            "--log", str(self.log_path),
            "--once",
        )

        first = self.run_cli(*args)
        second = self.run_cli(*args)

        self.assertEqual(first.returncode, 0)
        self.assertEqual(second.returncode, 0)

        with closing(sqlite3.connect(self.db_path)) as connection:
            count = connection.execute(
                "SELECT COUNT(*) FROM log_events"
            ).fetchone()[0]

            self.assertEqual(count, 1)

    def test_database_failure(self):
        invalid_path = self.directory / "missing" / "test.db"

        result = self.run_cli(
            "--db", str(invalid_path),
            "--once",
        )

        self.assertEqual(result.returncode, 1)
        self.assertIn("Ingestion failed", result.stderr)

    def test_stop_request(self):
        stop = StopRequest()

        self.assertFalse(stop.is_set())

        with patch(
            "src.wildlife_station.ingestion.ingestion_cli.time.sleep"
        ) as sleep:
            stop.wait(5)
            sleep.assert_called_once_with(5)

            stop.request_stop(None, None)
            self.assertTrue(stop.is_set())

            stop.wait(5)
            sleep.assert_called_once_with(5)