import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from src.wildlife_station.ingestion.log_reader import ingest_log_path
from src.wildlife_station.ingestion.sqlite_store import (
    connect_database,
    initialize_database,
    register_source,
    get_checkpoint,
)


class TestLogSourceIntegration(unittest.TestCase):

    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)

        self.log_path = Path(directory.name) / "vsftpd.log"

        self.connection = connect_database(":memory:")
        self.addCleanup(self.connection.close)
        initialize_database(self.connection)

    def test_new_source(self):
        self.log_path.write_bytes(b"first\n")
        info = self.log_path.stat()

        source_id, processed = ingest_log_path(
            self.connection, self.log_path
        )

        self.assertEqual(processed, 1)

        result = self.connection.execute("""
            SELECT device, inode, generation, path
            FROM log_sources
            WHERE id = ?
        """, (source_id,)).fetchone()

        self.assertEqual(
            result,
            (info.st_dev, info.st_ino, 1, str(self.log_path)),
        )

    def test_rotation_and_late_write(self):
        self.log_path.write_bytes(b"first\n")

        old_id, processed = ingest_log_path(
            self.connection, self.log_path
        )
        self.assertEqual(processed, 1)

        archive = self.log_path.with_suffix(".log.1")
        self.log_path.rename(archive)

        self.log_path.write_bytes(b"third\n")

        new_id, processed = ingest_log_path(
            self.connection, self.log_path
        )

        self.assertNotEqual(old_id, new_id)
        self.assertEqual(processed, 1)

        with archive.open("ab") as log_file:
            log_file.write(b"second\n")

        archive_id, processed = ingest_log_path(
            self.connection, archive
        )

        self.assertEqual(archive_id, old_id)
        self.assertEqual(processed, 1)

        self.assertEqual(
            get_checkpoint(self.connection, old_id), 13
        )
        self.assertEqual(
            get_checkpoint(self.connection, new_id), 6
        )

        self.assertEqual(
            ingest_log_path(self.connection, archive),
            (old_id, 0),
        )

        result = self.connection.execute("""
            SELECT path FROM log_sources WHERE id = ?
        """, (old_id,)).fetchone()[0]

        self.assertEqual(result, str(archive))

    def test_same_inode_rewrite(self):
        self.log_path.write_bytes(b"first\n")

        source_id, _ = ingest_log_path(
            self.connection, self.log_path
        )

        self.log_path.write_bytes(b"other\n")

        with self.assertRaisesRegex(ValueError, "mismatch"):
            ingest_log_path(self.connection, self.log_path)

        self.assertEqual(
            get_checkpoint(self.connection, source_id), 6
        )

    def test_missing_path(self):
        with self.assertRaises(FileNotFoundError):
            ingest_log_path(self.connection, self.log_path)

    def test_access_denied(self):
        with patch("builtins.open", side_effect=PermissionError):
            with self.assertRaises(PermissionError):
                ingest_log_path(self.connection, self.log_path)

    def test_latest_generation(self):
        self.log_path.write_bytes(b"first\n")
        info = self.log_path.stat()

        register_source(
            self.connection,
            info.st_dev, info.st_ino, 1, str(self.log_path)
        )

        latest_id = register_source(
            self.connection,
            info.st_dev, info.st_ino, 2, str(self.log_path)
        )

        self.assertEqual(
            ingest_log_path(self.connection, self.log_path),
            (latest_id, 1),
        )

    def test_empty_log(self):
        self.log_path.write_bytes(b"")

        source_id, processed = ingest_log_path(
            self.connection, self.log_path
        )

        self.assertEqual(processed, 0)

        self.log_path.write_bytes(b"first\n")

        self.assertEqual(
            ingest_log_path(self.connection, self.log_path),
            (source_id, 1),
        )