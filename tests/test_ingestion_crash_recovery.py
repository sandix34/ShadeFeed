import signal
import subprocess
import sys
import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from src.wildlife_station.ingestion.sqlite_store import (
    connect_database,
    initialize_database,
    get_checkpoint,
)
from src.wildlife_station.ingestion.log_reader import ingest_log_path


@unittest.skipUnless(hasattr(signal, "SIGKILL"), "Requires SIGKILL")
class TestIngestionCrashRecovery(unittest.TestCase):

    def test_kill_before_checkpoint_commit(self):
        with TemporaryDirectory() as directory:
            db_path = Path(directory) / "test.db"
            log_path = Path(directory) / "test.log"

            log_path.write_bytes(b"first\n")

            with closing(connect_database(db_path)) as connection:
                initialize_database(connection)

                source_id, _ = ingest_log_path(
                    connection, log_path
                )

            with log_path.open("ab") as log_file:
                log_file.write(b"second\n")

            child_code = """
import os
import signal
import sys

from src.wildlife_station.ingestion import sqlite_store
from src.wildlife_station.ingestion.log_reader import ingest_log_path

def crash_before_checkpoint(*args):
    print("AFTER_EVENT_INSERT", flush=True)
    os.kill(os.getpid(), signal.SIGKILL)

sqlite_store._update_checkpoint = crash_before_checkpoint

connection = sqlite_store.connect_database(sys.argv[1])
ingest_log_path(connection, sys.argv[2])
"""

            result = subprocess.run(
                [sys.executable, "-c", child_code,
                 str(db_path), str(log_path)],
                capture_output=True,
                text=True,
                timeout=10,
            )

            self.assertEqual(result.returncode, -signal.SIGKILL)
            self.assertIn("AFTER_EVENT_INSERT", result.stdout)

            with closing(connect_database(db_path)) as connection:
                self.assertEqual(
                    connection.execute(
                        "PRAGMA integrity_check"
                    ).fetchone()[0],
                    "ok",
                )

                self.assertEqual(
                    get_checkpoint(connection, source_id), 6
                )

                self.assertEqual(
                    connection.execute(
                        "SELECT COUNT(*) FROM log_events"
                    ).fetchone()[0],
                    1,
                )

                self.assertEqual(
                    ingest_log_path(connection, log_path),
                    (source_id, 1),
                )

                self.assertEqual(
                    get_checkpoint(connection, source_id), 13
                )

                rows = connection.execute("""
                    SELECT raw_line
                    FROM log_events
                    ORDER BY byte_offset
                """).fetchall()

                self.assertEqual(
                    rows, [("first\n",), ("second\n",)]
                )