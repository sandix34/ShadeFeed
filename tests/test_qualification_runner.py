"""Integration tests for qualification execution."""

import unittest

from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from src.wildlife_station.ingestion.file_snapshot import (
    inspect_file,
)

from src.wildlife_station.ingestion.media_probe import (
    ProbeStatus,
    ProbeResult,
    MediaMetadata,
)

from src.wildlife_station.ingestion.media_decode import (
    DecodeStatus,
    DecodeResult,
)

from src.wildlife_station.ingestion.qualification_policy import (
    QualificationAction,
    QualificationPlan,
)

from src.wildlife_station.ingestion.qualification_runner import (
    QualificationStatus,
    run_qualification,
)


class TestQualificationRunner(unittest.TestCase):

    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)

        self.path = Path(self.temp.name) / "video.mp4"
        self.path.write_bytes(b"test video")

        self.snapshot = inspect_file(self.path)

        self.metadata = MediaMetadata(
            video_codec="hevc",
            width=3840,
            height=2160,
            duration_seconds=60.0,
            frame_rate=25.0,
            audio_codecs=("aac",),
        )

        probe_patcher = patch(
            "src.wildlife_station.ingestion."
            "qualification_runner.probe_media"
        )

        decode_patcher = patch(
            "src.wildlife_station.ingestion."
            "qualification_runner.decode_media"
        )

        self.probe = probe_patcher.start()
        self.decode = decode_patcher.start()

        self.addCleanup(probe_patcher.stop)
        self.addCleanup(decode_patcher.stop)

        self.probe.return_value = ProbeResult(
            status=ProbeStatus.OK,
            metadata=self.metadata,
            snapshot=self.snapshot,
        )

        self.decode.return_value = DecodeResult(
            status=DecodeStatus.OK,
            elapsed_seconds=30.0,
            snapshot=self.snapshot,
        )

    def execute(self, action):
        plan = QualificationPlan(action, "Test plan")

        return run_qualification(
            self.path,
            plan,
            self.snapshot,
        )

    def test_wait_does_not_run_tools(self):
        result = self.execute(QualificationAction.WAIT)

        self.assertEqual(result.status, QualificationStatus.WAIT)
        self.probe.assert_not_called()
        self.decode.assert_not_called()

    def test_review_does_not_run_tools(self):
        result = self.execute(QualificationAction.REVIEW)

        self.assertEqual(result.status, QualificationStatus.REVIEW)
        self.probe.assert_not_called()
        self.decode.assert_not_called()

    def test_missing_snapshot(self):
        plan = QualificationPlan(
            QualificationAction.PROBE,
            "Test plan",
        )

        result = run_qualification(self.path, plan, None)

        self.assertEqual(result.status, QualificationStatus.REVIEW)
        self.probe.assert_not_called()

    def test_missing_file(self):
        self.path.unlink()

        result = self.execute(QualificationAction.PROBE)

        self.assertEqual(result.status, QualificationStatus.RETRY)
        self.probe.assert_not_called()

    def test_changed_before_qualification(self):
        self.path.write_bytes(b"modified video data")

        result = self.execute(QualificationAction.PROBE)

        self.assertEqual(result.status, QualificationStatus.RETRY)
        self.probe.assert_not_called()

    def test_empty_file(self):
        self.path.write_bytes(b"")
        self.snapshot = inspect_file(self.path)

        result = self.execute(QualificationAction.PROBE)

        self.assertEqual(result.status, QualificationStatus.REVIEW)
        self.probe.assert_not_called()

    def test_probe_only(self):
        result = self.execute(QualificationAction.PROBE)

        self.assertEqual(
            result.status,
            QualificationStatus.METADATA_OK,
        )

        self.assertEqual(result.probe.metadata, self.metadata)
        self.probe.assert_called_once_with(self.path)
        self.decode.assert_not_called()

    def test_deep_qualification(self):
        result = self.execute(
            QualificationAction.PROBE_AND_DECODE,
        )

        self.assertEqual(
            result.status,
            QualificationStatus.DECODE_OK,
        )

        self.probe.assert_called_once_with(self.path)
        self.decode.assert_called_once_with(self.path)

    def test_probe_failure_requires_review(self):
        for status in (
            ProbeStatus.PROBE_FAILED,
            ProbeStatus.INVALID_METADATA,
        ):
            with self.subTest(status=status):

                self.probe.return_value = ProbeResult(
                    status=status,
                    snapshot=self.snapshot,
                )

                result = self.execute(
                    QualificationAction.PROBE_AND_DECODE,
                )

                self.assertEqual(
                    result.status,
                    QualificationStatus.REVIEW,
                )

                self.decode.assert_not_called()

    def test_probe_retry_conditions(self):
        for status in (
            ProbeStatus.TIMEOUT,
            ProbeStatus.TOOL_ERROR,
            ProbeStatus.FILE_ERROR,
            ProbeStatus.CHANGED,
        ):
            with self.subTest(status=status):

                self.probe.return_value = ProbeResult(
                    status=status,
                )

                result = self.execute(
                    QualificationAction.PROBE_AND_DECODE,
                )

                self.assertEqual(
                    result.status,
                    QualificationStatus.RETRY,
                )

                self.decode.assert_not_called()

    def test_probe_snapshot_mismatch(self):
        self.probe.return_value = ProbeResult(
            status=ProbeStatus.OK,
            metadata=self.metadata,
            snapshot=None,
        )

        result = self.execute(
            QualificationAction.PROBE_AND_DECODE,
        )

        self.assertEqual(result.status, QualificationStatus.RETRY)
        self.decode.assert_not_called()

    def test_decode_failure_requires_review(self):
        self.decode.return_value = DecodeResult(
            status=DecodeStatus.DECODE_FAILED,
            error="Corrupt video frame",
            snapshot=self.snapshot,
        )

        result = self.execute(
            QualificationAction.PROBE_AND_DECODE,
        )

        self.assertEqual(
            result.status,
            QualificationStatus.REVIEW,
        )

    def test_decode_retry_conditions(self):
        for status in (
            DecodeStatus.TIMEOUT,
            DecodeStatus.TOOL_ERROR,
            DecodeStatus.FILE_ERROR,
            DecodeStatus.CHANGED,
        ):
            with self.subTest(status=status):

                self.decode.return_value = DecodeResult(
                    status=status,
                )

                result = self.execute(
                    QualificationAction.PROBE_AND_DECODE,
                )

                self.assertEqual(
                    result.status,
                    QualificationStatus.RETRY,
                )

    def test_decode_snapshot_mismatch(self):
        self.decode.return_value = DecodeResult(
            status=DecodeStatus.OK,
            snapshot=None,
        )

        result = self.execute(
            QualificationAction.PROBE_AND_DECODE,
        )

        self.assertEqual(
            result.status,
            QualificationStatus.RETRY,
        )

    def test_invalid_action(self):
        plan = QualificationPlan(
            "INVALID",
            "Invalid action",
        )

        with self.assertRaises(ValueError):
            run_qualification(
                self.path,
                plan,
                self.snapshot,
            )

    def test_success_without_metadata(self):
        self.probe.return_value = ProbeResult(
            status=ProbeStatus.OK,
            metadata=None,
            snapshot=self.snapshot,
        )

        result = self.execute(
            QualificationAction.PROBE_AND_DECODE,
        )

        self.assertEqual(
            result.status,
            QualificationStatus.REVIEW,
        )

        self.decode.assert_not_called()


if __name__ == "__main__":
    unittest.main()