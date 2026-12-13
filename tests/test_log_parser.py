"""Unit tests for the vsftpd log parser."""

import unittest

from src.wildlife_station.ingestion.log_parser import (
    parse_header,
    parse_upload,
)


class LogParserTests(unittest.TestCase):

    def test_valid_header(self):
        line = (
            'Sun Dec 13 13:45:43 2026 '
            '[pid 1247] [umbra_ftp] '
            'OK UPLOAD: Client "192.0.2.10"'
        )

        expected = {
            "timestamp": "Sun Dec 13 13:45:43 2026",
            "pid": 1247,
            "username": "umbra_ftp",
            "message": 'OK UPLOAD: Client "192.0.2.10"'
        }

        self.assertEqual(parse_header(line), expected)

    def test_invalid_line(self):
        self.assertIsNone(parse_header("Invalid log line"))

    def test_empty_line(self):
        self.assertIsNone(parse_header(""))
    def test_upload_success(self):
        line = (
            'Sun Dec 13 13:45:43 2026 [pid 1247] [umbra_ftp] '
            'OK UPLOAD: Client "192.0.2.10", '
            '"/incoming/test.mp4", 50516144 bytes, '
            '856.69Kbyte/sec'
        )

        result = parse_upload(line)

        self.assertEqual(result["status"], "OK")
        self.assertEqual(result["pid"], 1247)
        self.assertEqual(result["client_ip"], "192.0.2.10")
        self.assertEqual(result["path"], "/incoming/test.mp4")
        self.assertEqual(result["bytes_received"], 50516144)
        self.assertEqual(result["speed"], 856.69)

    def test_upload_failure(self):
        line = (
            'Fri Dec 11 16:26:57 2026 [pid 4572] [umbra_ftp] '
            'FAIL UPLOAD: Client "192.0.2.10", '
            '"/incoming/test.mp4", 36562343 bytes, '
            '59.51Kbyte/sec'
        )

        result = parse_upload(line)

        self.assertEqual(result["status"], "FAIL")
        self.assertEqual(result["pid"], 4572)
        self.assertEqual(result["bytes_received"], 36562343)
        self.assertEqual(result["speed"], 59.51)

    def test_invalid_upload_speed(self):
        for speed in ["59..51", "abc"]:
            with self.subTest(speed=speed):
                line = (
                    'Sun Dec 13 13:45:43 2026 [pid 1247] [umbra_ftp] '
                    'OK UPLOAD: Client "192.0.2.10", '
                    '"/incoming/test.mp4", 50516144 bytes, '
                    f'{speed}Kbyte/sec'
                )

                self.assertIsNone(parse_upload(line))



if __name__ == "__main__":
    unittest.main()
