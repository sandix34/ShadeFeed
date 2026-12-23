
"""Unit tests for FTPS file path resolution."""

import unittest
from pathlib import Path

from src.wildlife_station.ingestion.file_resolver import (
    DEFAULT_INCOMING_ROOT,
    resolve_upload_path,
    resolve_stor_filename,
    is_video_candidate,
)


class TestFileResolver(unittest.TestCase):

    def test_default_upload_path(self):
        result = resolve_upload_path("/incoming/video.mp4")

        self.assertEqual(
            result,
            DEFAULT_INCOMING_ROOT / "video.mp4",
        )

    def test_custom_directories(self):
        result = resolve_upload_path(
            "/recordings/video.mp4",
            incoming_root="/storage/videos",
            ftp_directory="/recordings",
        )

        self.assertEqual(
            result,
            Path("/storage/videos/video.mp4"),
        )

    def test_relative_upload_path(self):
        with self.assertRaises(ValueError):
            resolve_upload_path("video.mp4")

    def test_outside_upload_directory(self):
        with self.assertRaises(ValueError):
            resolve_upload_path("/other/video.mp4")

    def test_nested_directory(self):
        with self.assertRaises(ValueError):
            resolve_upload_path(
                "/incoming/subfolder/video.mp4"
            )

    def test_path_traversal(self):
        with self.assertRaises(ValueError):
            resolve_upload_path(
                "/incoming/../video.mp4"
            )

    def test_non_canonical_paths(self):
        paths = [
            "/incoming//video.mp4",
            "/incoming/./video.mp4",
            "/incoming/video.mp4/",
            "//incoming/video.mp4",
        ]

        for path in paths:
            with self.subTest(path=path):
                with self.assertRaises(ValueError):
                    resolve_upload_path(path)

    def test_invalid_upload_values(self):
        values = (
            None,
            "",
            123,
            "/incoming/video\x00.mp4",
        )

        for value in values:
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    resolve_upload_path(value)

    def test_root_is_not_a_file(self):
        with self.assertRaises(ValueError):
            resolve_upload_path(
                "/",
                ftp_directory="/",
            )

    def test_invalid_directory_configuration(self):
        cases = [
            ("storage/videos", "/incoming"),
            ("/storage/../videos", "/incoming"),
            ("/storage/videos", "incoming"),
            ("/storage/videos", "/incoming/../other"),
        ]

        for local_root, ftp_root in cases:
            with self.subTest(
                local_root=local_root,
                ftp_root=ftp_root,
            ):
                with self.assertRaises(ValueError):
                    resolve_upload_path(
                        "/incoming/video.mp4",
                        incoming_root=local_root,
                        ftp_directory=ftp_root,
                    )

    def test_stor_filename(self):
        self.assertEqual(
            resolve_stor_filename("video.mp4"),
            DEFAULT_INCOMING_ROOT / "video.mp4",
        )

    def test_stor_absolute_path(self):
        self.assertEqual(
            resolve_stor_filename("/incoming/video.mp4"),
            DEFAULT_INCOMING_ROOT / "video.mp4",
        )

    def test_invalid_stor_filenames(self):
        filenames = [
            None,
            "",
            ".",
            "..",
            "../video.mp4",
            "subfolder/video.mp4",
            "/other/video.mp4",
            "video\x00.mp4",
        ]

        for filename in filenames:
            with self.subTest(filename=filename):
                with self.assertRaises(ValueError):
                    resolve_stor_filename(filename)

    def test_video_candidate(self):
        self.assertTrue(is_video_candidate("video.mp4"))
        self.assertTrue(is_video_candidate("video.MP4"))
        self.assertFalse(is_video_candidate("test.txt"))
        self.assertFalse(is_video_candidate("video.mp4.txt"))
        self.assertFalse(is_video_candidate("video.avi"))


if __name__ == "__main__":
    unittest.main()
