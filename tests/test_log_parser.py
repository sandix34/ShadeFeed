"""Unit tests for the vsftpd log parser."""

import unittest

from src.wildlife_station.ingestion.log_parser import (
    parse_header,
    parse_upload,
    parse_stor,
    parse_response,
    parse_line,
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

    def test_stor_valid(self):
        line = (
            'Sun Dec 13 13:44:46 2026 [pid 1247] [umbra_ftp] '
            'FTP command: Client "192.0.2.10", '
            '"STOR test.mp4"'
        )

        result = parse_stor(line)

        self.assertEqual(result["event"], "STOR")
        self.assertEqual(result["pid"], 1247)
        self.assertEqual(result["client_ip"], "192.0.2.10")
        self.assertEqual(result["filename"], "test.mp4")

    def test_stor_other_command(self):
        line = (
            'Sun Dec 13 13:44:46 2026 [pid 1247] [umbra_ftp] '
            'FTP command: Client "192.0.2.10", '
            '"CWD incoming"'
        )

        self.assertIsNone(parse_stor(line))

    def test_stor_missing_filename(self):
        line = (
            'Sun Dec 13 13:44:46 2026 [pid 1247] [umbra_ftp] '
            'FTP command: Client "192.0.2.10", '
            '"STOR "'
        )

        self.assertIsNone(parse_stor(line))

    def test_response_valid(self):
        cases = [
            (150, "Ok to send data."),
            (226, "Transfer complete."),
            (421, "Data timeout. Reconnect. Sorry."),
            (221, "Goodbye."),
        ]

        for code, message in cases:
            with self.subTest(code=code):
                line = (
                    'Sun Dec 13 13:45:43 2026 [pid 1247] [umbra_ftp] '
                    'FTP response: Client "192.0.2.10", '
                    f'"{code} {message}"'
                )

                result = parse_response(line)

                self.assertEqual(result["event"], "FTP_RESPONSE")
                self.assertEqual(result["pid"], 1247)
                self.assertEqual(result["response_code"], code)
                self.assertEqual(result["response_text"], message)

    def test_response_invalid_code(self):
        line = (
            'Sun Dec 13 13:45:43 2026 [pid 1247] [umbra_ftp] '
            'FTP response: Client "192.0.2.10", '
            '"999 Invalid code."'
        )

        self.assertIsNone(parse_response(line))

    def test_response_other_event(self):
        line = (
            'Sun Dec 13 13:44:46 2026 [pid 1247] [umbra_ftp] '
            'FTP command: Client "192.0.2.10", '
            '"STOR test.mp4"'
        )

        self.assertIsNone(parse_response(line))

    def test_parse_line_events(self):
        header = (
            'Sun Dec 13 13:45:43 2026 '
            '[pid 1247] [umbra_ftp] '
        )

        cases = [
            (
                'FTP command: Client "192.0.2.10", "STOR test.mp4"',
                "STOR", None
            ),
            (
                'OK UPLOAD: Client "192.0.2.10", '
                '"/incoming/test.mp4", 50516144 bytes, 856.69Kbyte/sec',
                "UPLOAD", "OK"
            ),
            (
                'FAIL UPLOAD: Client "192.0.2.10", '
                '"/incoming/test.mp4", 36562343 bytes, 59.51Kbyte/sec',
                "UPLOAD", "FAIL"
            ),
            (
                'FTP response: Client "192.0.2.10", '
                '"421 Data timeout. Reconnect. Sorry."',
                "FTP_RESPONSE", None
            ),
        ]

        for message, event, status in cases:
            with self.subTest(message=message):
                result = parse_line(header + message)

                self.assertIsNotNone(result)
                self.assertEqual(result["event"], event)
                self.assertEqual(result.get("status"), status)

    def test_parse_line_unknown_event(self):
        line = (
            'Sun Dec 13 13:45:43 2026 [pid 1247] [umbra_ftp] '
            'FTP command: Client "192.0.2.10", "CWD incoming"'
        )

        self.assertIsNone(parse_line(line))

    def test_parse_line_invalid(self):
        self.assertIsNone(parse_line("Invalid log line"))
        self.assertIsNone(parse_line(""))

    def test_numeric_robustness(self):
        maximum = 2**63 - 1

        cases = [
            ("Normal upload", "1247", "1024", "856.69", True),
            ("Maximum PID", str(maximum), "1024", "856.69", True),
            ("PID overflow", str(maximum + 1), "1024", "856.69", False),
            ("Maximum bytes", "1247", str(maximum), "856.69", True),
            ("Bytes overflow", "1247", str(maximum + 1), "856.69", False),
            ("Infinite speed", "1247", "1024", "9" * 400, False),
            ("Huge PID", "9" * 5000, "1024", "856.69", False),
            ("Huge bytes", "1247", "9" * 5000, "856.69", False),
        ]

        for name, pid, size, speed, expected in cases:
            with self.subTest(name=name):
                line = (
                    f'Sun Dec 13 13:45:43 2026 [pid {pid}] '
                    '[umbra_ftp] OK UPLOAD: Client "192.0.2.10", '
                    f'"/incoming/test.mp4", {size} bytes, '
                    f'{speed}Kbyte/sec'
                )

                result = parse_upload(line)
                self.assertEqual(result is not None, expected)




if __name__ == "__main__":
    unittest.main()
