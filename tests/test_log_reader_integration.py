import unittest
from io import BytesIO

from src.wildlife_station.ingestion.log_reader import ingest_log
from src.wildlife_station.ingestion.sqlite_store import (
    connect_database,
    initialize_database,
    register_source,
    get_checkpoint,
)


class TestLogReaderIntegration(unittest.TestCase):

    def setUp(self):
        self.connection = connect_database(":memory:")
        initialize_database(self.connection)

        self.source_id = register_source(
            self.connection, 1, 100, 1, "test.log"
        )

    def tearDown(self):
        self.connection.close()

    def test_partial_line_then_completion(self):
        log_file = BytesIO(b"first\npartial")

        self.assertEqual(
            ingest_log(self.connection, self.source_id, log_file),
            1,
        )

        self.assertEqual(
            get_checkpoint(self.connection, self.source_id),
            6,
        )

        log_file.seek(0, 2)
        log_file.write(b"\n")

        self.assertEqual(
            ingest_log(self.connection, self.source_id, log_file),
            1,
        )

        self.assertEqual(
            get_checkpoint(self.connection, self.source_id),
            14,
        )

    def test_parsed_upload(self):
        raw_line = (
            b'Sun Dec 20 13:30:00 2026 [pid 1234] [camera] '
            b'OK UPLOAD: Client "192.0.2.1", '
            b'"/incoming/video.mp4", '
            b'50000000 bytes, 850.25Kbyte/sec\n'
        )

        log_file = BytesIO(raw_line)

        self.assertEqual(
            ingest_log(self.connection, self.source_id, log_file),
            1,
        )

        result = self.connection.execute("""
            SELECT event_type, status, bytes_received
            FROM log_events
        """).fetchone()

        self.assertEqual(
            result,
            ("UPLOAD", "OK", 50000000),
        )
    def test_no_duplicates(self):
        log_file = BytesIO(b"first\nsecond\n")

        self.assertEqual(
            ingest_log(self.connection, self.source_id, log_file), 2
        )
        self.assertEqual(
            ingest_log(self.connection, self.source_id, log_file), 0
        )

        result = self.connection.execute(
            "SELECT COUNT(*) FROM log_events"
        ).fetchone()[0]

        self.assertEqual(result, 2)

    def test_utf8_byte_offsets(self):
        raw_line = "café\n".encode("utf-8")
        log_file = BytesIO(raw_line)

        ingest_log(self.connection, self.source_id, log_file)

        self.assertEqual(
            get_checkpoint(self.connection, self.source_id), 6
        )

        result = self.connection.execute(
            "SELECT raw_line, event_type FROM log_events"
        ).fetchone()

        self.assertEqual(result, ("café\n", "UNPARSED"))

    def test_invalid_utf8(self):
        log_file = BytesIO(b"first\n\xff\nthird\n")

        with self.assertRaises(UnicodeDecodeError):
            ingest_log(self.connection, self.source_id, log_file)

        self.assertEqual(
            get_checkpoint(self.connection, self.source_id), 6
        )

    def test_oversized_line_preserves_checkpoint(self):
        log_file = BytesIO(
            b"first\n" + b"x" * 65536 + b"\n"
        )

        with self.assertRaises(ValueError):
            ingest_log(self.connection, self.source_id, log_file)

        self.assertEqual(
            get_checkpoint(self.connection, self.source_id), 6
        )

    def test_failed_upload(self):
        raw_line = (
            b'Sun Dec 20 13:30:00 2026 [pid 1234] [camera] '
            b'FAIL UPLOAD: Client "192.0.2.1", '
            b'"/incoming/video.mp4", '
            b'12345 bytes, 10.25Kbyte/sec\n'
        )

        log_file = BytesIO(raw_line)
        ingest_log(self.connection, self.source_id, log_file)

        result = self.connection.execute("""
            SELECT event_type, status, bytes_received
            FROM log_events
        """).fetchone()

        self.assertEqual(result, ("UPLOAD", "FAIL", 12345))

    def test_resume_after_database_reopen(self):
        from tempfile import TemporaryDirectory
        from pathlib import Path
        from contextlib import closing

        with TemporaryDirectory() as directory:
            db_path = Path(directory) / "test.db"
            log_path = Path(directory) / "test.log"

            log_path.write_bytes(b"first\n")

            with closing(connect_database(db_path)) as connection:
                initialize_database(connection)

                source_id = register_source(
                    connection, 1, 200, 1, str(log_path)
                )

                with log_path.open("rb") as log_file:
                    self.assertEqual(
                        ingest_log(connection, source_id, log_file), 1
                    )

            with log_path.open("ab") as log_file:
                log_file.write(b"second\n")

            with closing(connect_database(db_path)) as connection:
                with log_path.open("rb") as log_file:
                    self.assertEqual(
                        ingest_log(connection, source_id, log_file), 1
                    )

                self.assertEqual(
                    get_checkpoint(connection, source_id), 13
                )

                result = connection.execute(
                    "SELECT COUNT(*) FROM log_events"
                ).fetchone()[0]

                self.assertEqual(result, 2)
    def test_truncated_log(self):
        log_file = BytesIO(b"first\nsecond\n")

        ingest_log(
            self.connection, self.source_id, log_file
        )

        truncated_log = BytesIO(b"first\n")

        with self.assertRaisesRegex(ValueError, "smaller"):
            ingest_log(
                self.connection, self.source_id, truncated_log
            )

        self.assertEqual(
            get_checkpoint(self.connection, self.source_id),
            13,
        )

    def test_log_anchor_mismatch(self):
        log_file = BytesIO(b"first\nsecond\n")
        ingest_log(self.connection, self.source_id, log_file)

        for content in (
            b"first\nxxxxxx\n",
            b"first\nxxxxxx\nthird\n",
        ):
            with self.subTest(content=content):
                replacement = BytesIO(content)

                with self.assertRaisesRegex(ValueError, "mismatch"):
                    ingest_log(
                        self.connection, self.source_id, replacement
                    )

                self.assertEqual(
                    get_checkpoint(self.connection, self.source_id),
                    13,
                )

    def test_missing_log_anchor(self):
        log_file = BytesIO(b"first\n")
        ingest_log(self.connection, self.source_id, log_file)

        with self.connection:
            self.connection.execute(
                "DELETE FROM log_events WHERE source_id = ?",
                (self.source_id,),
            )

        with self.assertRaisesRegex(ValueError, "Missing log anchor"):
            ingest_log(self.connection, self.source_id, log_file)

    def test_inconsistent_log_anchor(self):
        log_file = BytesIO(b"first\n")
        ingest_log(self.connection, self.source_id, log_file)

        with self.connection:
            self.connection.execute("""
                UPDATE log_checkpoints
                SET next_offset = 5
                WHERE source_id = ?
            """, (self.source_id,))

        with self.assertRaisesRegex(ValueError, "Inconsistent"):
            ingest_log(self.connection, self.source_id, log_file)

    def test_utf8_log_anchor(self):
        log_file = BytesIO("café\n".encode("utf-8"))
        ingest_log(self.connection, self.source_id, log_file)

        log_file.seek(0, 2)
        log_file.write(b"second\n")

        self.assertEqual(
            ingest_log(self.connection, self.source_id, log_file), 1
        )

        self.assertEqual(
            get_checkpoint(self.connection, self.source_id), 13
        )