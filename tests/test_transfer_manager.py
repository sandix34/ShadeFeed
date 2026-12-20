import unittest

from src.wildlife_station.ingestion.transfer_manager import (
    TransferState,
    correlate_events,
    is_transfer_candidate,
    matches_filename,
)


def make_event(event_id, event_type, **overrides):
    """Build a synthetic stored log event."""
    event = {
        "id": event_id,
        "event_type": event_type,
        "source_id": 1,
        "byte_offset": event_id * 100,
        "pid": 1234,
        "username": "camera",
        "client_ip": "192.0.2.10",
        "filename": "video.mp4" if event_type == "STOR" else None,
        "path": "/incoming/video.mp4" if event_type == "UPLOAD" else None,
        "status": "OK" if event_type == "UPLOAD" else None,
    }

    event.update(overrides)
    return event


class TestTransferManager(unittest.TestCase):

    def correlate(self, *events):
        return correlate_events(events, "/incoming")

    def test_filename_matching(self):
        cases = [
            ("video.mp4", "/incoming/video.mp4", True),
            ("/incoming/video.mp4", "/incoming/video.mp4", True),
            ("video.mp4", "/other/video.mp4", False),
            ("video.mp4", "/incoming/other.mp4", False),
            ("video.mp4", "/incoming/../video.mp4", False),
            ("video.mp4", "/incoming/video.mp4/", False),
            (None, "/incoming/video.mp4", False),
        ]

        for filename, path, expected in cases:
            with self.subTest(filename=filename, path=path):
                self.assertEqual(
                    matches_filename(filename, path, "/incoming"),
                    expected,
                )

    def test_invalid_upload_directory(self):
        with self.assertRaises(ValueError):
            matches_filename(
                "video.mp4", "/incoming/video.mp4", "relative"
            )

    def test_candidate_context(self):
        start = make_event(1, "STOR")

        self.assertTrue(
            is_transfer_candidate(
                start, make_event(2, "UPLOAD"), "/incoming"
            )
        )

        for field, value in (
            ("pid", 9999),
            ("username", "other"),
            ("client_ip", "192.0.2.20"),
            ("source_id", 2),
            ("byte_offset", 50),
            ("status", "INVALID"),
        ):
            with self.subTest(field=field):
                outcome = make_event(2, "UPLOAD", **{field: value})
                self.assertFalse(
                    is_transfer_candidate(start, outcome, "/incoming")
                )

    def test_successful_transfer(self):
        attempts, unmatched = self.correlate(
            make_event(1, "STOR"),
            make_event(2, "UPLOAD"),
        )

        self.assertEqual(len(attempts), 1)
        self.assertEqual(attempts[0].state, TransferState.SUCCESS)
        self.assertEqual(attempts[0].outcome_event_id, 2)
        self.assertEqual(unmatched, [])

    def test_failed_transfer(self):
        attempts, unmatched = self.correlate(
            make_event(1, "STOR"),
            make_event(2, "UPLOAD", status="FAIL"),
        )

        self.assertEqual(attempts[0].state, TransferState.FAILED)
        self.assertEqual(attempts[0].outcome_event_id, 2)
        self.assertEqual(unmatched, [])

    def test_retry(self):
        attempts, unmatched = self.correlate(
            make_event(1, "STOR"),
            make_event(2, "UPLOAD", status="FAIL"),
            make_event(3, "STOR"),
            make_event(4, "UPLOAD"),
        )

        self.assertEqual(
            [attempt.state for attempt in attempts],
            [TransferState.FAILED, TransferState.SUCCESS],
        )
        self.assertEqual(unmatched, [])

    def test_pending_transfer(self):
        attempts, unmatched = self.correlate(
            make_event(1, "STOR"),
        )

        self.assertEqual(attempts[0].state, TransferState.IN_PROGRESS)
        self.assertIsNone(attempts[0].outcome_event_id)
        self.assertEqual(unmatched, [])

    def test_orphan_upload(self):
        attempts, unmatched = self.correlate(
            make_event(1, "UPLOAD"),
        )

        self.assertEqual(attempts, [])
        self.assertEqual(unmatched[0].event_id, 1)
        self.assertEqual(unmatched[0].reason, "No matching STOR")

    def test_ambiguous_transfer(self):
        attempts, unmatched = self.correlate(
            make_event(1, "STOR"),
            make_event(2, "STOR"),
            make_event(3, "UPLOAD"),
        )

        self.assertEqual(
            [attempt.state for attempt in attempts],
            [TransferState.UNKNOWN, TransferState.UNKNOWN],
        )

        self.assertEqual(unmatched[0].candidate_ids, (1, 2))

    def test_session_end_without_outcome(self):
        for code in (221, 421):
            with self.subTest(code=code):
                attempts, unmatched = self.correlate(
                    make_event(1, "STOR"),
                    make_event(2, "FTP_RESPONSE", response_code=code),
                )

                self.assertEqual(
                    attempts[0].state, TransferState.UNKNOWN
                )
                self.assertEqual(unmatched, [])

    def test_cross_source_events(self):
        attempts, unmatched = self.correlate(
            make_event(1, "STOR", source_id=1),
            make_event(2, "UPLOAD", source_id=2),
        )

        self.assertEqual(
            attempts[0].state, TransferState.IN_PROGRESS
        )
        self.assertEqual(unmatched[0].event_id, 2)

    def test_duplicate_input(self):
        start = make_event(1, "STOR")

        with self.assertRaisesRegex(ValueError, "Duplicate"):
            self.correlate(start, start)

        with self.assertRaisesRegex(ValueError, "Duplicate"):
            self.correlate(
                start,
                make_event(2, "UPLOAD", byte_offset=100),
            )

    def test_missing_context(self):
        attempts, unmatched = self.correlate(
            make_event(1, "STOR", username=None),
        )

        self.assertEqual(attempts[0].state, TransferState.UNKNOWN)
        self.assertEqual(unmatched, [])

    def test_shuffled_events(self):
        attempts, unmatched = self.correlate(
            make_event(2, "UPLOAD"),
            make_event(1, "STOR"),
        )

        self.assertEqual(attempts[0].state, TransferState.SUCCESS)
        self.assertEqual(unmatched, [])

    def test_repeated_outcome(self):
        attempts, unmatched = self.correlate(
            make_event(1, "STOR"),
            make_event(2, "UPLOAD"),
            make_event(3, "UPLOAD"),
        )

        self.assertEqual(len(attempts), 1)
        self.assertEqual(attempts[0].outcome_event_id, 2)
        self.assertEqual(unmatched[0].event_id, 3)