"""Unit tests for deep media decoding."""

import os
import subprocess
import unittest

from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from src.wildlife_station.ingestion.media_decode import (
    DecodeStatus,
    decode_media,
)


class TestMediaDecode(unittest.TestCase):

    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)

        self.path = Path(self.temp.name) / "video.mp4"
        self.path.write_bytes(b"test video data")

        patcher = patch(
            "src.wildlife_station.ingestion.media_decode.subprocess.run"
        )

        self.run = patcher.start()
        self.addCleanup(patcher.stop)

    def mock_decode(self, returncode=0, stderr=""):
        self.run.return_value = subprocess.CompletedProcess(
            args=["ffmpeg"],
            returncode=returncode,
            stdout="",
            stderr=stderr,
        )

    def test_successful_decode(self):
        self.mock_decode()

        result = decode_media(self.path)

        self.assertEqual(result.status, DecodeStatus.OK)
        self.assertGreaterEqual(result.elapsed_seconds, 0)
        self.assertIsNotNone(result.snapshot)
        self.assertIsNone(result.error)

        kwargs = self.run.call_args.kwargs
        self.assertEqual(kwargs["timeout"], 180)

    def test_failed_decode(self):
        self.mock_decode(
            returncode=1,
            stderr="Corrupt video frame",
        )

        result = decode_media(self.path)

        self.assertEqual(
            result.status,
            DecodeStatus.DECODE_FAILED,
        )
        self.assertIn("Corrupt video frame", result.error)

    def test_nonzero_exit_without_message(self):
        self.mock_decode(returncode=1)

        result = decode_media(self.path)

        self.assertEqual(
            result.status,
            DecodeStatus.DECODE_FAILED,
        )
        self.assertIn("exit code 1", result.error)

    def test_error_with_zero_exit(self):
        self.mock_decode(
            returncode=0,
            stderr="Decoding error",
        )

        result = decode_media(self.path)

        self.assertEqual(
            result.status,
            DecodeStatus.DECODE_FAILED,
        )

    def test_timeout(self):
        self.run.side_effect = subprocess.TimeoutExpired(
            cmd=["ffmpeg"],
            timeout=180,
        )

        result = decode_media(self.path)

        self.assertEqual(result.status, DecodeStatus.TIMEOUT)

    def test_missing_ffmpeg(self):
        self.run.side_effect = FileNotFoundError("ffmpeg")

        result = decode_media(self.path)

        self.assertEqual(result.status, DecodeStatus.TOOL_ERROR)

    def test_empty_file(self):
        self.path.write_bytes(b"")

        result = decode_media(self.path)

        self.assertEqual(result.status, DecodeStatus.FILE_ERROR)
        self.run.assert_not_called()

    def test_missing_file(self):
        self.path.unlink()

        result = decode_media(self.path)

        self.assertEqual(result.status, DecodeStatus.FILE_ERROR)
        self.run.assert_not_called()

    def test_directory_rejected(self):
        directory = self.path.parent / "directory.mp4"
        directory.mkdir()

        result = decode_media(directory)

        self.assertEqual(result.status, DecodeStatus.FILE_ERROR)
        self.run.assert_not_called()

    def test_symbolic_link_rejected(self):
        link = self.path.parent / "link.mp4"
        link.symlink_to(self.path)

        result = decode_media(link)

        self.assertEqual(result.status, DecodeStatus.FILE_ERROR)
        self.run.assert_not_called()

    def test_file_modified_during_decode(self):
        def modify_file(*args, **kwargs):

            with self.path.open("ab") as stream:
                stream.write(b"more data")

            return subprocess.CompletedProcess(
                args=args[0],
                returncode=0,
                stdout="",
                stderr="",
            )

        self.run.side_effect = modify_file

        result = decode_media(self.path)

        self.assertEqual(result.status, DecodeStatus.CHANGED)

    def test_file_replaced_during_decode(self):
        def replace_file(*args, **kwargs):

            replacement = self.path.parent / "replacement.mp4"
            replacement.write_bytes(b"x" * self.path.stat().st_size)
            replacement.replace(self.path)

            return subprocess.CompletedProcess(
                args=args[0],
                returncode=0,
                stdout="",
                stderr="",
            )

        self.run.side_effect = replace_file

        result = decode_media(self.path)

        self.assertEqual(result.status, DecodeStatus.CHANGED)

    def test_file_removed_during_decode(self):
        def remove_file(*args, **kwargs):

            self.path.unlink()

            return subprocess.CompletedProcess(
                args=args[0],
                returncode=0,
                stdout="",
                stderr="",
            )

        self.run.side_effect = remove_file

        result = decode_media(self.path)

        self.assertEqual(result.status, DecodeStatus.CHANGED)

    def test_invalid_timeout(self):
        for timeout in (0, -1, float("nan"), float("inf")):
            with self.subTest(timeout=timeout):
                with self.assertRaises(ValueError):
                    decode_media(self.path, timeout=timeout)

    def test_descriptor_closed_after_decode(self):
        descriptors = []

        def verify_descriptor(*args, **kwargs):

            fd = kwargs["pass_fds"][0]
            descriptors.append(fd)

            self.assertEqual(
                os.fstat(fd).st_ino,
                self.path.stat().st_ino,
            )

            return subprocess.CompletedProcess(
                args=args[0],
                returncode=0,
                stdout="",
                stderr="",
            )

        self.run.side_effect = verify_descriptor

        result = decode_media(self.path)

        self.assertEqual(result.status, DecodeStatus.OK)

        with self.assertRaises(OSError):
            os.fstat(descriptors[0])

    def test_preserves_video_timing(self):
        self.mock_decode()

        result = decode_media(self.path)

        self.assertEqual(result.status, DecodeStatus.OK)

        command = self.run.call_args.args[0]

        fps_index = command.index("-fps_mode:v")
        self.assertEqual(
            command[fps_index + 1],
            "passthrough",
        )

        timebase_index = command.index("-enc_time_base:v")
        self.assertEqual(
            command[timebase_index + 1],
            "demux",
        )


if __name__ == "__main__":
    unittest.main()