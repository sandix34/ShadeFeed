"""Unit tests for physical file inspection."""

import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from src.wildlife_station.ingestion.file_snapshot import (
    FileSnapshot,
    FileChangedError,
    inspect_file,
    same_snapshot,
)


class TestFileSnapshot(unittest.TestCase):

    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)

        self.directory = Path(self.temp.name)
        self.path = self.directory / "video.mp4"

    def test_regular_file(self):
        self.path.write_bytes(b"video data")

        snapshot = inspect_file(self.path)
        info = self.path.stat()

        self.assertIsInstance(snapshot, FileSnapshot)
        self.assertEqual(snapshot.size, 10)
        self.assertEqual(snapshot.inode, info.st_ino)
        self.assertEqual(snapshot.device, info.st_dev)
        self.assertEqual(snapshot.mtime_ns, info.st_mtime_ns)
        self.assertEqual(snapshot.ctime_ns, info.st_ctime_ns)
        self.assertFalse(snapshot.is_empty)

    def test_empty_file(self):
        self.path.touch()

        snapshot = inspect_file(self.path)

        self.assertEqual(snapshot.size, 0)
        self.assertTrue(snapshot.is_empty)

    def test_missing_file(self):
        with self.assertRaises(FileNotFoundError):
            inspect_file(self.path)

    def test_directory_rejected(self):
        self.path.mkdir()

        with self.assertRaises(ValueError):
            inspect_file(self.path)

    def test_symbolic_link_rejected(self):
        target = self.directory / "target.mp4"
        target.write_bytes(b"video")

        self.path.symlink_to(target)

        with self.assertRaises(ValueError):
            inspect_file(self.path)

    def test_dangling_symbolic_link_rejected(self):
        target = self.directory / "missing.mp4"
        self.path.symlink_to(target)

        with self.assertRaises(ValueError):
            inspect_file(self.path)

    @unittest.skipUnless(
        hasattr(os, "mkfifo"),
        "FIFO requires POSIX"
    )
    def test_fifo_rejected(self):
        os.mkfifo(self.path)

        with self.assertRaises(ValueError):
            inspect_file(self.path)

    def test_unchanged_file(self):
        self.path.write_bytes(b"video")

        first = inspect_file(self.path)
        second = inspect_file(self.path)

        self.assertTrue(same_snapshot(first, second))

    def test_file_size_changed(self):
        self.path.write_bytes(b"video")

        first = inspect_file(self.path)

        with self.path.open("ab") as stream:
            stream.write(b"more data")

        second = inspect_file(self.path)

        self.assertFalse(same_snapshot(first, second))
        self.assertNotEqual(first.size, second.size)

    def test_file_replaced_same_size(self):
        self.path.write_bytes(b"video")

        first = inspect_file(self.path)

        replacement = self.directory / "replacement.mp4"
        replacement.write_bytes(b"other")
        replacement.replace(self.path)

        second = inspect_file(self.path)

        self.assertEqual(first.size, second.size)
        self.assertNotEqual(first.inode, second.inode)
        self.assertFalse(same_snapshot(first, second))

    def test_modified_during_inspection(self):
        self.path.write_bytes(b"video")

        real_fstat = os.fstat

        def modify_file(fd):
            info = real_fstat(fd)

            with self.path.open("ab") as stream:
                stream.write(b"more data")

            return info

        with patch(
            "src.wildlife_station.ingestion.file_snapshot.os.fstat",
            side_effect=modify_file,
        ):
            with self.assertRaises(FileChangedError):
                inspect_file(self.path)


if __name__ == "__main__":
    unittest.main()