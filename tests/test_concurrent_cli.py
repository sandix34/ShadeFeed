import io
import signal
import unittest

from pathlib import Path
from tempfile import TemporaryDirectory
from contextlib import closing, redirect_stderr
from unittest.mock import Mock, patch

from src.wildlife_station.ingestion.sqlite_store import (
    connect_database,
)

from src.wildlife_station.ingestion.concurrent_cli import (
    configure_database,
    exclusive_database_lock,
    main,
)


MODULE = "src.wildlife_station.ingestion.concurrent_cli"


class TestConcurrentCLI(unittest.TestCase):

    def setUp(self):

        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)

        self.root = Path(directory.name)

        self.db = self.root / "ingestion.db"
        self.log = self.root / "vsftpd.log"

        self.log.touch()

        self.incoming = self.root / "incoming"
        self.incoming.mkdir()

        self.args = [
            "--db", str(self.db),
            "--log", str(self.log),
            "--incoming-root", str(self.incoming),
        ]

    def test_database_configuration(self):

        with closing(connect_database(self.db)) as conn:

            configure_database(conn)

            self.assertEqual(
                conn.execute(
                    "PRAGMA journal_mode"
                ).fetchone()[0],
                "wal",
            )

            self.assertEqual(
                conn.execute(
                    "PRAGMA synchronous"
                ).fetchone()[0],
                2,
            )

            self.assertEqual(
                conn.execute(
                    "PRAGMA busy_timeout"
                ).fetchone()[0],
                5000,
            )

    def test_database_without_wal_is_rejected(self):

        with closing(connect_database(":memory:")) as conn:

            with self.assertRaises(RuntimeError):
                configure_database(conn)

    def test_exclusive_lock_and_release(self):

        with exclusive_database_lock(self.db):

            with self.assertRaises(RuntimeError):

                with exclusive_database_lock(self.db):
                    self.fail("Duplicate lock acquired")

        with exclusive_database_lock(self.db):
            pass

    def test_invalid_arguments(self):

        invalid = [
            ("--interval", "0"),
            ("--interval", "nan"),
            ("--transfer-timeout", "-1"),
            ("--transfer-batch-limit", "0"),
            ("--stability-seconds", "0"),
            ("--max-jobs", "0"),
            ("--incoming-root", "relative/path"),
            ("--transfer-directory", "../incoming"),
            ("--ftp-username", ""),
        ]

        for flag, value in invalid:

            with self.subTest(flag=flag, value=value):

                with redirect_stderr(io.StringIO()):

                    with self.assertRaises(SystemExit) as error:

                        main(
                            self.args + [flag, value]
                        )

                self.assertEqual(error.exception.code, 2)

    def test_cli_wiring_and_worker_context(self):

        worker = Mock()
        coordinator = Mock()

        coordinator.run.return_value = 3

        def create_worker(engine_context):

            with engine_context() as engine:

                self.assertEqual(
                    engine.root,
                    self.incoming,
                )

                self.assertEqual(engine.max_jobs, 1)
                self.assertEqual(engine.max_deep_decodes, 1)

                self.assertEqual(
                    engine.connection.execute(
                        "PRAGMA journal_mode"
                    ).fetchone()[0],
                    "wal",
                )

            return worker

        with patch(
            MODULE + ".QualificationWorker",
            side_effect=create_worker,
        ):

            with patch(
                MODULE + ".ConcurrentIngestionCoordinator",
                return_value=coordinator,
            ):

                result = main(
                    self.args + ["--interval", "2"]
                )

        self.assertEqual(result, 0)

        coordinator.run.assert_called_once()

        self.assertEqual(
            coordinator.run.call_args.kwargs["interval"],
            2.0,
        )

        with closing(connect_database(self.db)) as conn:

            self.assertEqual(
                conn.execute(
                    "PRAGMA integrity_check"
                ).fetchone()[0],
                "ok",
            )

    def test_cli_rejects_locked_database(self):

        with exclusive_database_lock(self.db):

            with self.assertLogs(MODULE, level="ERROR"):

                result = main(self.args)

        self.assertEqual(result, 1)

    def test_failure_restores_signal_handlers(self):

        original_int = signal.getsignal(signal.SIGINT)
        original_term = signal.getsignal(signal.SIGTERM)

        coordinator = Mock()

        coordinator.run.side_effect = (
            RuntimeError("Simulated failure")
        )

        with patch(
            MODULE + ".ConcurrentIngestionCoordinator",
            return_value=coordinator,
        ):

            with self.assertLogs(MODULE, level="ERROR"):

                result = main(self.args)

        self.assertEqual(result, 1)

        self.assertEqual(
            signal.getsignal(signal.SIGINT),
            original_int,
        )

        self.assertEqual(
            signal.getsignal(signal.SIGTERM),
            original_term,
        )

    def test_missing_database_directory(self):

        invalid_db = (
            self.root / "missing" / "ingestion.db"
        )

        with self.assertLogs(MODULE, level="ERROR"):

            result = main(
                self.args + ["--db", str(invalid_db)]
            )

        self.assertEqual(result, 1)


if __name__ == "__main__":
    unittest.main()