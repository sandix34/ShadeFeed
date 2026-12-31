"""Tests for the read-only recording inventory."""

import os
import tempfile
import unittest

from pathlib import Path
from unittest.mock import patch

from src.wildlife_station.ingestion.file_snapshot import (
    FileChangedError,
    inspect_file,
)
from src.wildlife_station.storage.recording_inventory import (
    scan_recordings,
)


MODULE = "src.wildlife_station.storage.recording_inventory"


class RecordingInventoryTests(unittest.TestCase):

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def test_empty_directory(self):
        report = scan_recordings(self.root)
        self.assertTrue(report.complete)
        self.assertEqual(len(report.entries), 0)
        self.assertEqual(report.total_bytes, 0)

    def test_regular_videos_and_ignored_file(self):
        (self.root / "b.MP4").write_bytes(b"12345")
        (self.root / "a.mp4").write_bytes(b"123")
        (self.root / "notes.txt").write_text("test")

        report = scan_recordings(self.root)

        self.assertTrue(report.complete)
        self.assertEqual(report.total_bytes, 8)
        self.assertEqual(report.ignored_entries, 1)
        self.assertEqual(
            [entry.path.name for entry in report.entries],
            ["a.mp4", "b.MP4"],
        )

    def test_empty_video_is_retained(self):
        (self.root / "empty.mp4").touch()
        report = scan_recordings(self.root)
        self.assertEqual(len(report.entries), 1)
        self.assertTrue(report.entries[0].snapshot.is_empty)

    def test_mp4_directory_is_rejected(self):
        (self.root / "folder.mp4").mkdir()
        report = scan_recordings(self.root)
        self.assertFalse(report.complete)
        self.assertEqual(
            report.issues[0].reason,
            "UNSUPPORTED_TYPE",
        )

    def test_symlink_is_rejected(self):
        original = self.root / "original.txt"
        original.write_bytes(b"original")
        (self.root / "link.mp4").symlink_to(original)

        report = scan_recordings(self.root)

        self.assertFalse(report.complete)
        self.assertEqual(len(report.entries), 0)
        self.assertEqual(
            report.issues[0].reason,
            "UNSUPPORTED_TYPE",
        )

    def test_relative_root_is_rejected(self):
        with self.assertRaises(ValueError):
            scan_recordings("incoming")

    def test_path_traversal_is_rejected(self):
        with self.assertRaises(ValueError):
            scan_recordings(self.root / "..")

    def test_missing_root_is_not_empty_inventory(self):
        with self.assertRaises(FileNotFoundError):
            scan_recordings(self.root / "missing")

    def test_root_file_is_rejected(self):
        path = self.root / "file"
        path.touch()
        with self.assertRaises(ValueError):
            scan_recordings(path)

    def test_root_symlink_is_rejected(self):
        target = self.root / "target"
        target.mkdir()
        link = self.root / "link"
        link.symlink_to(target, target_is_directory=True)

        with self.assertRaises(ValueError):
            scan_recordings(link)

    def test_disappearing_video(self):
        (self.root / "video.mp4").touch()

        with patch(
            MODULE + ".inspect_file",
            side_effect=FileNotFoundError,
        ):
            report = scan_recordings(self.root)

        self.assertFalse(report.complete)
        self.assertEqual(report.issues[0].reason, "MISSING")

    def test_changed_video(self):
        (self.root / "video.mp4").touch()

        with patch(
            MODULE + ".inspect_file",
            side_effect=FileChangedError("changed"),
        ):
            report = scan_recordings(self.root)

        self.assertFalse(report.complete)
        self.assertEqual(report.issues[0].reason, "CHANGED")

    def test_access_error(self):
        (self.root / "video.mp4").touch()

        with patch(
            MODULE + ".inspect_file",
            side_effect=PermissionError,
        ):
            report = scan_recordings(self.root)

        self.assertFalse(report.complete)
        self.assertEqual(
            report.issues[0].reason,
            "ACCESS_ERROR",
        )

    def test_directory_changes_during_scan(self):
        video = self.root / "video.mp4"
        video.write_bytes(b"video")
        before = self.root.stat()

        def changing_inspection(path):
            snapshot = inspect_file(path)
            (self.root / "new.txt").touch()
            os.utime(
                self.root,
                ns=(
                    before.st_atime_ns,
                    before.st_mtime_ns + 1_000_000_000,
                ),
            )
            return snapshot

        with patch(
            MODULE + ".inspect_file",
            side_effect=changing_inspection,
        ):
            report = scan_recordings(self.root)

        self.assertTrue(report.directory_changed)
        self.assertFalse(report.complete)

    def test_root_replacement_is_rejected(self):
        with tempfile.TemporaryDirectory() as other:
            before = self.root.lstat()
            after = Path(other).lstat()

            with patch.object(
                Path,
                "lstat",
                autospec=True,
                side_effect=[before, after],
            ):
                with self.assertRaises(RuntimeError):
                    scan_recordings(self.root)


if __name__ == "__main__":
    unittest.main()
