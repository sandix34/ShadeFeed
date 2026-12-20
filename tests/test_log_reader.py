import unittest
from io import BytesIO

from src.wildlife_station.ingestion.log_reader import (
    iter_complete_lines,
)


class TestLogReader(unittest.TestCase):

    def test_complete_lines(self):
        log_file = BytesIO(b"first\nsecond\n")

        self.assertEqual(
            list(iter_complete_lines(log_file)),
            [(0, 6, b"first\n"), (6, 13, b"second\n")],
        )

    def test_partial_line(self):
        log_file = BytesIO(b"first\npartial")

        self.assertEqual(
            list(iter_complete_lines(log_file)),
            [(0, 6, b"first\n")],
        )

    def test_resume_from_offset(self):
        log_file = BytesIO(b"first\nsecond\n")

        self.assertEqual(
            list(iter_complete_lines(log_file, 6)),
            [(6, 13, b"second\n")],
        )

    def test_empty_file(self):
        log_file = BytesIO(b"")

        self.assertEqual(
            list(iter_complete_lines(log_file)),
            [],
        )
    def test_maximum_line_size(self):
        raw_line = b"x" * 65535 + b"\n"
        log_file = BytesIO(raw_line)

        self.assertEqual(
            list(iter_complete_lines(log_file)),
            [(0, 65536, raw_line)],
        )

    def test_oversized_line(self):
        log_file = BytesIO(b"x" * 65536 + b"\n")

        with self.assertRaises(ValueError):
            list(iter_complete_lines(log_file))