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


    def transfer_args(self):
        return (
            "--db", str(self.db_path),
            "--log", str(self.log_path),
            "--transfer-directory", "/incoming",
        )

    def stor_line(self):
        return (
            'Sun Dec 13 13:44:46 2026 '
            '[pid 1247] [umbra_ftp] '
            'FTP command: Client "192.0.2.10", '
            '"STOR test.mp4"\n'
        )

    def upload_line(self, status="OK"):
        return (
            'Sun Dec 13 13:45:43 2026 '
            '[pid 1247] [umbra_ftp] '
            f'{status} UPLOAD: Client "192.0.2.10", '
            '"/incoming/test.mp4", 50516144 bytes, '
            '856.69Kbyte/sec\n'
        )

    def test_log_only_mode(self):
        self.log_path.write_text(self.stor_line())

        result = self.run_cli(
            "--db", str(self.db_path),
            "--log", str(self.log_path),
            "--once",
        )

        self.assertEqual(result.returncode, 0)

        with closing(sqlite3.connect(self.db_path)) as connection:
            table = connection.execute("""
                SELECT name FROM sqlite_master
                WHERE type = 'table'
                  AND name = 'transfer_attempts'
            """).fetchone()

            self.assertIsNone(table)

    def test_transfer_resume_between_processes(self):
        self.log_path.write_text(self.stor_line())

        first = self.run_cli(
            *self.transfer_args(), "--once"
        )

        self.assertEqual(first.returncode, 0, first.stderr)

        with closing(sqlite3.connect(self.db_path)) as connection:
            state = connection.execute("""
                SELECT state FROM transfer_attempts
            """).fetchone()

            self.assertEqual(state, ("IN_PROGRESS",))

        with self.log_path.open("a") as log:
            log.write(self.upload_line())

        second = self.run_cli(
            *self.transfer_args(), "--once"
        )

        self.assertEqual(second.returncode, 0, second.stderr)

        with closing(sqlite3.connect(self.db_path)) as connection:
            rows = connection.execute("""
                SELECT state, start_event_id, outcome_event_id
                FROM transfer_attempts
            """).fetchall()

            self.assertEqual(rows, [("SUCCESS", 1, 2)])

    def test_transfer_batch_limit(self):
        self.log_path.write_text(
            self.stor_line() + self.upload_line()
        )

        args = (
            *self.transfer_args(),
            "--transfer-batch-limit", "1",
            "--once",
        )

        first = self.run_cli(*args)
        self.assertEqual(first.returncode, 0, first.stderr)

        with closing(sqlite3.connect(self.db_path)) as connection:
            cursor = connection.execute("""
                SELECT last_event_id FROM transfer_cursor
            """).fetchone()[0]

            self.assertEqual(cursor, 1)

        second = self.run_cli(*args)
        self.assertEqual(second.returncode, 0, second.stderr)

        with closing(sqlite3.connect(self.db_path)) as connection:
            result = connection.execute("""
                SELECT state FROM transfer_attempts
            """).fetchone()

            self.assertEqual(result, ("SUCCESS",))

    def test_invalid_transfer_options(self):
        cases = [
            ("--transfer-timeout", "0"),
            ("--transfer-timeout", "-1"),
            ("--transfer-timeout", "nan"),
            ("--transfer-timeout", "inf"),
            ("--transfer-batch-limit", "0"),
            ("--transfer-directory", "incoming"),
            ("--transfer-directory", "/incoming/../other"),
        ]

        for flag, value in cases:
            with self.subTest(flag=flag, value=value):
                result = self.run_cli(
                    "--db", str(self.db_path),
                    "--log", str(self.log_path),
                    flag, value,
                    "--once",
                )

                self.assertEqual(result.returncode, 2)
                self.assertFalse(self.db_path.exists())

    def test_transfer_directory_change(self):
        self.log_path.write_text(self.stor_line())

        first = self.run_cli(
            *self.transfer_args(), "--once"
        )

        self.assertEqual(first.returncode, 0, first.stderr)

        second = self.run_cli(
            "--db", str(self.db_path),
            "--log", str(self.log_path),
            "--transfer-directory", "/other",
            "--once",
        )

        self.assertEqual(second.returncode, 1)
        self.assertIn("Ingestion failed", second.stderr)

    def test_failed_transfer_cli(self):
        self.log_path.write_text(
            self.stor_line() + self.upload_line("FAIL")
        )

        result = self.run_cli(
            *self.transfer_args(), "--once"
        )

        self.assertEqual(result.returncode, 0, result.stderr)

        with closing(sqlite3.connect(self.db_path)) as connection:
            row = connection.execute("""
                SELECT state FROM transfer_attempts
            """).fetchone()

            self.assertEqual(row, ("FAILED",))

    def test_unmatched_upload_cli(self):
        self.log_path.write_text(self.upload_line())

        result = self.run_cli(
            *self.transfer_args(), "--once"
        )

        self.assertEqual(result.returncode, 0, result.stderr)

        with closing(sqlite3.connect(self.db_path)) as connection:
            row = connection.execute("""
                SELECT reason FROM unmatched_outcomes
            """).fetchone()

            self.assertEqual(row, ("No matching STOR",))

    @unittest.skipUnless(
        sys.platform.startswith("linux"), "Requires Linux"
    )
    def test_live_expiry_and_late_success(self):

        self.log_path.touch()

        initialized = self.run_cli(
            *self.transfer_args(), "--once"
        )

        self.assertEqual(
            initialized.returncode, 0, initialized.stderr
        )

        self.log_path.write_text(self.stor_line())

        process = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "src.wildlife_station.ingestion.ingestion_cli",
                *self.transfer_args(),
                "--interval", "0.05",
                "--transfer-timeout", "0.3",
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )

        try:
            with closing(sqlite3.connect(self.db_path)) as connection:

                def wait_for_state(expected):
                    deadline = time.monotonic() + 5

                    while time.monotonic() < deadline:
                        self.assertIsNone(process.poll())

                        row = connection.execute("""
                            SELECT state
                            FROM transfer_attempts
                        """).fetchone()

                        if row == (expected,):
                            return

                        time.sleep(0.05)

                    self.fail(
                        f"Timed out waiting for {expected}"
                    )

                wait_for_state("UNKNOWN")

                with self.log_path.open("a") as log:
                    log.write(self.upload_line())

                wait_for_state("SUCCESS")

                count = connection.execute("""
                    SELECT COUNT(*) FROM transfer_attempts
                """).fetchone()[0]

                self.assertEqual(count, 1)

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
