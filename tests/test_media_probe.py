"""Unit tests for FFprobe media inspection."""

import json
import os
import subprocess
import unittest

from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from src.wildlife_station.ingestion.media_probe import (
    MediaMetadata,
    ProbeStatus,
    parse_frame_rate,
    parse_metadata,
    probe_media,
)


def sample_metadata():
    return {
        "streams": [
            {
                "codec_type": "video",
                "codec_name": "hevc",
                "width": 3840,
                "height": 2160,
                "avg_frame_rate": "25/1",
            },
            {
                "codec_type": "audio",
                "codec_name": "aac",
            },
        ],
        "format": {
            "duration": "60.0",
            "size": "50000000",
        },
    }


class TestMediaMetadata(unittest.TestCase):

    def test_valid_metadata(self):
        result = parse_metadata(sample_metadata())

        self.assertIsInstance(result, MediaMetadata)
        self.assertEqual(result.video_codec, "hevc")
        self.assertEqual(result.width, 3840)
        self.assertEqual(result.height, 2160)
        self.assertEqual(result.duration_seconds, 60.0)
        self.assertEqual(result.frame_rate, 25.0)
        self.assertEqual(result.audio_codecs, ("aac",))

    def test_video_without_audio(self):
        data = sample_metadata()
        data["streams"].pop()

        result = parse_metadata(data)

        self.assertEqual(result.audio_codecs, ())

    def test_no_video_stream(self):
        data = sample_metadata()
        data["streams"].pop(0)

        with self.assertRaises(ValueError):
            parse_metadata(data)

    def test_attached_picture_not_video(self):
        data = sample_metadata()
        data["streams"][0]["disposition"] = {
            "attached_pic": 1
        }

        with self.assertRaises(ValueError):
            parse_metadata(data)

    def test_invalid_dimensions(self):
        for field in ("width", "height"):
            for value in (0, -1, "3840", True):
                with self.subTest(field=field, value=value):
                    data = sample_metadata()
                    data["streams"][0][field] = value

                    with self.assertRaises(ValueError):
                        parse_metadata(data)

    def test_invalid_duration(self):
        for duration in ("0", "-1", "nan", "inf", "N/A"):
            with self.subTest(duration=duration):
                data = sample_metadata()
                data["format"]["duration"] = duration

                with self.assertRaises(ValueError):
                    parse_metadata(data)

    def test_invalid_codec(self):
        data = sample_metadata()
        data["streams"][0]["codec_name"] = ""

        with self.assertRaises(ValueError):
            parse_metadata(data)

    def test_frame_rates(self):
        self.assertEqual(parse_frame_rate("25/1"), 25.0)

        self.assertAlmostEqual(
            parse_frame_rate("30000/1001"),
            29.97002997,
        )

        for value in ("0/0", "0/1", "-25/1", "N/A", None):
            with self.subTest(value=value):
                self.assertIsNone(parse_frame_rate(value))


class TestMediaProbe(unittest.TestCase):

    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)

        self.path = Path(self.temp.name) / "video.mp4"
        self.path.write_bytes(b"test video data")

        patcher = patch(
            "src.wildlife_station.ingestion.media_probe.subprocess.run"
        )

        self.run = patcher.start()
        self.addCleanup(patcher.stop)

    def mock_success(self):
        self.run.return_value = subprocess.CompletedProcess(
            args=["ffprobe"],
            returncode=0,
            stdout=json.dumps(sample_metadata()),
            stderr="",
        )

    def test_successful_probe(self):
        self.mock_success()

        result = probe_media(self.path)

        self.assertEqual(result.status, ProbeStatus.OK)
        self.assertEqual(result.metadata.video_codec, "hevc")
        self.assertIsNotNone(result.snapshot)

        self.run.assert_called_once()

    def test_probe_nonzero_exit(self):
        self.run.return_value = subprocess.CompletedProcess(
            args=["ffprobe"],
            returncode=1,
            stdout="",
            stderr="Invalid data",
        )

        result = probe_media(self.path)

        self.assertEqual(result.status, ProbeStatus.PROBE_FAILED)
        self.assertIsNone(result.metadata)

    def test_probe_reports_error_with_zero_exit(self):
        self.mock_success()
        self.run.return_value.stderr = "Decoding error"

        result = probe_media(self.path)

        self.assertEqual(result.status, ProbeStatus.PROBE_FAILED)

    def test_invalid_json(self):
        self.mock_success()
        self.run.return_value.stdout = "not json"

        result = probe_media(self.path)

        self.assertEqual(
            result.status,
            ProbeStatus.INVALID_METADATA,
        )

    def test_timeout(self):
        self.run.side_effect = subprocess.TimeoutExpired(
            cmd=["ffprobe"],
            timeout=15,
        )

        result = probe_media(self.path)

        self.assertEqual(result.status, ProbeStatus.TIMEOUT)

    def test_missing_ffprobe(self):
        self.run.side_effect = FileNotFoundError("ffprobe")

        result = probe_media(self.path)

        self.assertEqual(result.status, ProbeStatus.TOOL_ERROR)

    def test_empty_file(self):
        self.path.write_bytes(b"")

        result = probe_media(self.path)

        self.assertEqual(result.status, ProbeStatus.FILE_ERROR)
        self.run.assert_not_called()

    def test_missing_file(self):
        self.path.unlink()

        result = probe_media(self.path)

        self.assertEqual(result.status, ProbeStatus.FILE_ERROR)
        self.run.assert_not_called()

    def test_symbolic_link(self):
        link = self.path.parent / "link.mp4"
        link.symlink_to(self.path)

        result = probe_media(link)

        self.assertEqual(result.status, ProbeStatus.FILE_ERROR)
        self.run.assert_not_called()

    def test_file_changes_during_probe(self):
        def modify_file(*args, **kwargs):

            with self.path.open("ab") as stream:
                stream.write(b"more data")

            return subprocess.CompletedProcess(
                args=args[0],
                returncode=0,
                stdout=json.dumps(sample_metadata()),
                stderr="",
            )

        self.run.side_effect = modify_file

        result = probe_media(self.path)

        self.assertEqual(result.status, ProbeStatus.CHANGED)

    def test_invalid_timeout(self):
        for timeout in (0, -1, float("nan"), float("inf")):
            with self.subTest(timeout=timeout):
                with self.assertRaises(ValueError):
                    probe_media(self.path, timeout=timeout)

    def test_file_descriptor_is_open(self):
        def verify_descriptor(*args, **kwargs):

            fd = kwargs["pass_fds"][0]

            self.assertEqual(
                os.fstat(fd).st_ino,
                self.path.stat().st_ino,
            )

            return subprocess.CompletedProcess(
                args=args[0],
                returncode=0,
                stdout=json.dumps(sample_metadata()),
                stderr="",
            )

        self.run.side_effect = verify_descriptor

        result = probe_media(self.path)

        self.assertEqual(result.status, ProbeStatus.OK)


if __name__ == "__main__":
    unittest.main()