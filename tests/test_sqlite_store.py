"""Unit tests for the ShadeFeed SQLite ingestion store."""

import sqlite3
import unittest

from pathlib import Path
from tempfile import TemporaryDirectory

from src.wildlife_station.ingestion.sqlite_store import (
    connect_database,
    initialize_database,
    register_source,
    get_checkpoint,
    _update_checkpoint,
    store_event,
)

from src.wildlife_station.ingestion.log_parser import parse_line


class SQLiteStoreTests(unittest.TestCase):

    def setUp(self):
        self.connection = connect_database(":memory:")
        initialize_database(self.connection)

        self.source_id = register_source(
            self.connection, 1, 4893, 1,
            "/var/log/vsftpd.log"
        )

        self.header = (
            'Sun Dec 13 13:45:43 2026 '
            '[pid 1247] [umbra_ftp] '
        )

        self.line = (
            self.header
            + 'OK UPLOAD: Client "192.0.2.10", '
            + '"/incoming/test.mp4", '
            + '1024 bytes, 856.69Kbyte/sec\n'
        )

        self.size = len(self.line.encode("utf-8"))

    def tearDown(self):
        self.connection.close()

    def event_count(self):
        return self.connection.execute(
            "SELECT COUNT(*) FROM log_events"
        ).fetchone()[0]

    def store_line(self, line, offset=0):
        next_offset = offset + len(line.encode("utf-8"))

        store_event(
            self.connection,
            self.source_id,
            offset,
            next_offset,
            line,
            parse_line(line),
        )

        return next_offset

    def test_foreign_keys_enabled(self):
        result = self.connection.execute(
            "PRAGMA foreign_keys"
        ).fetchone()[0]

        self.assertEqual(result, 1)

    def test_schema_creation(self):
        tables = self.connection.execute(
            "SELECT name FROM sqlite_master "
            "WHERE type='table'"
        ).fetchall()

        self.assertEqual(
            {row[0] for row in tables},
            {
                "log_sources",
                "log_events",
                "log_checkpoints",
            },
        )

    def test_schema_idempotence(self):
        initialize_database(self.connection)
        initialize_database(self.connection)

        result = self.connection.execute(
            "PRAGMA integrity_check"
        ).fetchone()[0]

        self.assertEqual(result, "ok")

    def test_source_registration(self):
        row = self.connection.execute(
            "SELECT device, inode, generation, path "
            "FROM log_sources WHERE id = ?",
            (self.source_id,),
        ).fetchone()

        self.assertEqual(
            row, (1, 4893, 1, "/var/log/vsftpd.log")
        )

    def test_duplicate_source(self):
        duplicate = register_source(
            self.connection, 1, 4893, 1,
            "/var/log/vsftpd.log"
        )

        self.assertEqual(duplicate, self.source_id)

        count = self.connection.execute(
            "SELECT COUNT(*) FROM log_sources"
        ).fetchone()[0]

        self.assertEqual(count, 1)

    def test_source_rotation(self):
        rotated = register_source(
            self.connection, 1, 4893, 1,
            "/var/log/vsftpd.log.1"
        )

        new_source = register_source(
            self.connection, 1, 1699, 1,
            "/var/log/vsftpd.log"
        )

        self.assertEqual(rotated, self.source_id)
        self.assertNotEqual(new_source, self.source_id)

        path = self.connection.execute(
            "SELECT path FROM log_sources WHERE id = ?",
            (rotated,),
        ).fetchone()[0]

        self.assertEqual(path, "/var/log/vsftpd.log.1")

    def test_inode_reuse_new_generation(self):
        new_source = register_source(
            self.connection, 1, 4893, 2,
            "/var/log/vsftpd.log"
        )

        self.assertNotEqual(new_source, self.source_id)

    def test_same_inode_different_device(self):
        new_source = register_source(
            self.connection, 2, 4893, 1,
            "/var/log/vsftpd.log"
        )

        self.assertNotEqual(new_source, self.source_id)

    def test_initial_checkpoint(self):
        self.assertEqual(
            get_checkpoint(self.connection, self.source_id),
            0,
        )

    def test_checkpoint_progression(self):
        cases = [
            (2048, 2048),
            (4096, 4096),
            (1024, 4096),
            (4096, 4096),
            (8192, 8192),
        ]

        for requested, expected in cases:
            with self.subTest(offset=requested):
                with self.connection:
                    _update_checkpoint(
                        self.connection,
                        self.source_id,
                        requested,
                    )

                self.assertEqual(
                    get_checkpoint(
                        self.connection, self.source_id
                    ),
                    expected,
                )

    def test_store_upload(self):
        self.store_line(self.line)

        row = self.connection.execute("""
            SELECT event_type, status, bytes_received,
                   speed, raw_line
            FROM log_events
        """).fetchone()

        self.assertEqual(
            row,
            ("UPLOAD", "OK", 1024, 856.69, self.line),
        )

        self.assertEqual(
            get_checkpoint(self.connection, self.source_id),
            self.size,
        )

    def test_replay_idempotence(self):
        self.store_line(self.line)
        self.store_line(self.line)

        self.assertEqual(self.event_count(), 1)

        self.assertEqual(
            get_checkpoint(self.connection, self.source_id),
            self.size,
        )

    def test_identical_lines_different_offsets(self):
        offset = self.store_line(self.line)
        self.store_line(self.line, offset)

        self.assertEqual(self.event_count(), 2)

        self.assertEqual(
            get_checkpoint(self.connection, self.source_id),
            self.size * 2,
        )

    def test_conflicting_content(self):
        self.store_line(self.line)

        modified = self.line.replace("1024", "2048")

        with self.assertRaises(ValueError):
            self.store_line(modified)

        self.assertEqual(self.event_count(), 1)

        raw = self.connection.execute(
            "SELECT raw_line FROM log_events"
        ).fetchone()[0]

        self.assertEqual(raw, self.line)

        self.assertEqual(
            get_checkpoint(self.connection, self.source_id),
            self.size,
        )

    def test_gap_rejected(self):
        with self.assertRaises(ValueError):
            self.store_line(self.line, 500)

        self.assertEqual(self.event_count(), 0)

        self.assertEqual(
            get_checkpoint(self.connection, self.source_id),
            0,
        )

    def test_overlap_rejected(self):
        self.store_line(self.line)

        with self.assertRaises(ValueError):
            self.store_line(self.line, self.size // 2)

        self.assertEqual(self.event_count(), 1)

        self.assertEqual(
            get_checkpoint(self.connection, self.source_id),
            self.size,
        )

    def test_negative_offset_rejected(self):
        with self.assertRaises(ValueError):
            self.store_line(self.line, -1)

        self.assertEqual(self.event_count(), 0)

    def test_invalid_next_offset_rejected(self):
        with self.assertRaises(ValueError):
            store_event(
                self.connection,
                self.source_id,
                0,
                0,
                self.line,
                parse_line(self.line),
            )

        self.assertEqual(self.event_count(), 0)

    def test_utf8_byte_length(self):
        line = self.line.replace("test.mp4", "mésange.mp4")

        characters = len(line)
        byte_length = len(line.encode("utf-8"))

        self.assertGreater(byte_length, characters)

        with self.assertRaises(ValueError):
            store_event(
                self.connection,
                self.source_id,
                0,
                characters,
                line,
                parse_line(line),
            )

        self.assertEqual(self.event_count(), 0)

        self.store_line(line)

        self.assertEqual(self.event_count(), 1)

        self.assertEqual(
            get_checkpoint(self.connection, self.source_id),
            byte_length,
        )

    def test_unparsed_line_preserved(self):
        line = (
            self.header
            + 'FTP command: Client "192.0.2.10", '
            + '"CWD incoming"\n'
        )

        self.assertIsNone(parse_line(line))

        offset = self.store_line(line)

        row = self.connection.execute(
            "SELECT event_type, raw_line FROM log_events"
        ).fetchone()

        self.assertEqual(row, ("UNPARSED", line))

        self.assertEqual(
            get_checkpoint(self.connection, self.source_id),
            offset,
        )

    def test_mixed_event_sequence(self):
        lines = [
            self.header
            + 'FTP command: Client "192.0.2.10", '
            + '"STOR test.mp4"\n',

            self.header
            + 'FTP command: Client "192.0.2.10", '
            + '"CWD incoming"\n',

            self.line,
        ]

        offset = 0

        for line in lines:
            offset = self.store_line(line, offset)

        rows = self.connection.execute(
            "SELECT event_type FROM log_events "
            "ORDER BY byte_offset"
        ).fetchall()

        self.assertEqual(
            [row[0] for row in rows],
            ["STOR", "UNPARSED", "UPLOAD"],
        )

        self.assertEqual(
            get_checkpoint(self.connection, self.source_id),
            offset,
        )

    def test_unknown_source_rejected(self):
        with self.assertRaises(sqlite3.IntegrityError):
            store_event(
                self.connection,
                999999,
                0,
                self.size,
                self.line,
                parse_line(self.line),
            )

        self.assertEqual(self.event_count(), 0)

    def test_atomic_rollback(self):
        self.connection.execute("""
            CREATE TRIGGER simulate_failure
            BEFORE INSERT ON log_checkpoints
            BEGIN
                SELECT RAISE(ABORT, 'Simulated failure');
            END
        """)

        with self.assertRaises(sqlite3.IntegrityError):
            self.store_line(self.line)

        self.assertEqual(self.event_count(), 0)

        self.assertEqual(
            get_checkpoint(self.connection, self.source_id),
            0,
        )

        self.connection.execute(
            "DROP TRIGGER simulate_failure"
        )

        self.store_line(self.line)

        self.assertEqual(self.event_count(), 1)

    def test_disk_persistence(self):
        with TemporaryDirectory() as directory:
            db_path = Path(directory) / "test.sqlite3"

            connection = connect_database(db_path)

            try:
                initialize_database(connection)

                source_id = register_source(
                    connection, 1, 4893, 1,
                    "/var/log/vsftpd.log"
                )

                store_event(
                    connection,
                    source_id,
                    0,
                    self.size,
                    self.line,
                    parse_line(self.line),
                )
            finally:
                connection.close()

            connection = connect_database(db_path)

            try:
                count = connection.execute(
                    "SELECT COUNT(*) FROM log_events"
                ).fetchone()[0]

                self.assertEqual(count, 1)

                self.assertEqual(
                    get_checkpoint(connection, source_id),
                    self.size,
                )

                raw = connection.execute(
                    "SELECT raw_line FROM log_events"
                ).fetchone()[0]

                self.assertEqual(raw, self.line)

            finally:
                connection.close()


if __name__ == "__main__":
    unittest.main()
