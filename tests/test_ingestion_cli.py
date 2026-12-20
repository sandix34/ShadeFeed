import time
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

    @unittest.skipUnless(
        sys.platform.startswith("linux"), "Requires Linux"
    )
    def test_rotation_during_monitoring(self):
        from src.wildlife_station.ingestion.sqlite_store import (
            connect_database,
            initialize_database,
        )

        self.log_path.write_bytes(b"first\n")

        with closing(connect_database(self.db_path)) as connection:
            initialize_database(connection)

        process = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "src.wildlife_station.ingestion.ingestion_cli",
                "--db", str(self.db_path),
                "--log", str(self.log_path),
                "--interval", "0.2",
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )

        try:
            with closing(sqlite3.connect(self.db_path)) as connection:

                def wait_for_count(expected):
                    deadline = time.monotonic() + 5

                    while time.monotonic() < deadline:
                        self.assertIsNone(process.poll())

                        count = connection.execute(
                            "SELECT COUNT(*) FROM log_events"
                        ).fetchone()[0]

                        if count >= expected:
                            return

                        time.sleep(0.05)

                    self.fail("Timed out waiting for log events")

                with self.log_path.open("ab") as old_writer:
                    wait_for_count(1)

                    archive = self.log_path.with_suffix(".log.1")
                    self.log_path.rename(archive)

                    self.log_path.write_bytes(b"third\n")
                    wait_for_count(2)

                    old_writer.write(b"second\n")
                    old_writer.flush()

                    wait_for_count(3)

        finally:
            if process.poll() is None:
                process.terminate()

            try:
                process.communicate(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.communicate()
                raise

        self.assertEqual(process.returncode, 0)

        with closing(sqlite3.connect(self.db_path)) as connection:
            rows = connection.execute("""
                SELECT s.path, e.raw_line
                FROM log_events AS e
                JOIN log_sources AS s ON e.source_id = s.id
                ORDER BY s.path, e.byte_offset
            """).fetchall()

            self.assertEqual(rows, [
                (str(self.log_path), "third\n"),
                (str(archive), "first\n"),
                (str(archive), "second\n"),
            ])

            self.assertEqual(
                connection.execute(
                    "SELECT COUNT(*) FROM log_sources"
                ).fetchone()[0],
                2,
            )