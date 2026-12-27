"""Tests for recording content identification."""

import hashlib
import os
import tempfile
import unittest

from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from src.wildlife_station.ingestion.file_snapshot import (
    FileChangedError,
    inspect_file,
)
from src.wildlife_station.storage.content_identity import (
    calculate_content_identity,
)


MODULE = "src.wildlife_station.storage.content_identity"


class ContentIdentityTests(unittest.TestCase):

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.path = self.root / "video.mp4"
        self.path.write_bytes(b"abc")
        self.snapshot = inspect_file(self.path)

    def test_known_sha256(self):
        result = calculate_content_identity(
            self.path, self.snapshot
        )
        self.assertEqual(
            result.sha256,
            "ba7816bf8f01cfea414140de5dae2223"
            "b00361a396177a9cb410ff61f20015ad",
        )
        self.assertEqual(result.snapshot, self.snapshot)
        self.assertEqual(self.path.read_bytes(), b"abc")
        self.assertEqual(inspect_file(self.path), self.snapshot)

    def test_multiple_chunks(self):
        with patch(MODULE + ".CHUNK_SIZE", 1):
            result = calculate_content_identity(
                self.path, self.snapshot
            )

        self.assertEqual(
            result.sha256,
            hashlib.sha256(b"abc").hexdigest(),
        )

    def test_identical_content_different_files(self):
        other = self.root / "copy.mp4"
        other.write_bytes(b"abc")

        first = calculate_content_identity(
            self.path, self.snapshot
        )
        second = calculate_content_identity(
            other, inspect_file(other)
        )

        self.assertEqual(first.sha256, second.sha256)
        self.assertNotEqual(first.snapshot, second.snapshot)

    def test_different_content_same_size(self):
        other = self.root / "other.mp4"
        other.write_bytes(b"xyz")

        first = calculate_content_identity(
            self.path, self.snapshot
        )
        second = calculate_content_identity(
            other, inspect_file(other)
        )

        self.assertNotEqual(first.sha256, second.sha256)

    def test_empty_file_is_rejected(self):
        self.path.write_bytes(b"")

        with self.assertRaises(ValueError):
            calculate_content_identity(
                self.path, inspect_file(self.path)
            )

    def test_relative_path_is_rejected(self):
        with self.assertRaises(ValueError):
            calculate_content_identity(
                "video.mp4", self.snapshot
            )

    def test_path_traversal_is_rejected(self):
        with self.assertRaises(ValueError):
            calculate_content_identity(
                self.root / ".." / "video.mp4",
                self.snapshot,
            )

    def test_missing_expected_snapshot(self):
        with self.assertRaises(ValueError):
            calculate_content_identity(self.path, None)

    def test_stale_snapshot_is_rejected(self):
        self.path.write_bytes(b"modified content")

        with self.assertRaises(FileChangedError):
            calculate_content_identity(
                self.path, self.snapshot
            )

    def test_symlink_is_rejected(self):
        link = self.root / "link.mp4"
        link.symlink_to(self.path)

        with self.assertRaises(ValueError):
            calculate_content_identity(link, self.snapshot)

    def test_missing_file(self):
        self.path.unlink()

        with self.assertRaises(FileNotFoundError):
            calculate_content_identity(
                self.path, self.snapshot
            )

    def test_truncation_during_read(self):
        with patch(MODULE + ".os.read", return_value=b""):
            with self.assertRaises(FileChangedError):
                calculate_content_identity(
                    self.path, self.snapshot
                )

    def test_growth_during_read(self):
        with patch(
            MODULE + ".os.read",
            side_effect=[b"abc", b"x"],
        ):
            with self.assertRaises(FileChangedError):
                calculate_content_identity(
                    self.path, self.snapshot
                )

    def test_descriptor_changed_before_read(self):
        changed = replace(
            self.snapshot, inode=self.snapshot.inode + 1
        )

        with patch(
            MODULE + "._descriptor_snapshot",
            return_value=changed,
        ):
            with self.assertRaises(FileChangedError):
                calculate_content_identity(
                    self.path, self.snapshot
                )

    def test_descriptor_changed_after_read(self):
        changed = replace(
            self.snapshot, mtime_ns=self.snapshot.mtime_ns + 1
        )

        with patch(
            MODULE + "._descriptor_snapshot",
            side_effect=[self.snapshot, changed],
        ):
            with self.assertRaises(FileChangedError):
                calculate_content_identity(
                    self.path, self.snapshot
                )

    def test_path_replaced_after_read(self):
        changed = replace(
            self.snapshot, inode=self.snapshot.inode + 1
        )

        with patch(
            MODULE + ".inspect_file",
            side_effect=[self.snapshot, changed],
        ):
            with self.assertRaises(FileChangedError):
                calculate_content_identity(
                    self.path, self.snapshot
                )

    def test_read_error_closes_descriptor(self):
        with patch(
            MODULE + ".os.read",
            side_effect=OSError("read failed"),
        ) as reader, patch(
            MODULE + ".os.close",
            wraps=os.close,
        ) as closer:

            with self.assertRaises(OSError):
                calculate_content_identity(
                    self.path, self.snapshot
                )

            fd = reader.call_args.args[0]
            closer.assert_any_call(fd)


if __name__ == "__main__":
    unittest.main()
