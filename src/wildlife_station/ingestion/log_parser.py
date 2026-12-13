"""Parse native vsftpd transfer logs for ShadeFeed."""

import re


LOG_HEADER = re.compile(
    r'^(?P<timestamp>.+?) '
    r'\[pid (?P<pid>\d+)\] '
    r'\[(?P<username>[^\]]+)\] '
    r'(?P<message>.+)$'
)


def parse_header(line):
    """Extract common fields from a vsftpd log line."""
    match = LOG_HEADER.fullmatch(line.rstrip("\n"))

    if match is None:
        return None

    result = match.groupdict()
    result["pid"] = int(result["pid"])

    return result
UPLOAD_PATTERN = re.compile(
    r'(?P<status>OK|FAIL) UPLOAD: '
    r'Client "(?P<client_ip>[^"]+)", '
    r'"(?P<path>[^"]+)", '
    r'(?P<bytes_received>\d+) bytes, '
    r'(?P<speed>[0-9]+(?:\.[0-9]+)?)Kbyte/sec'
)


def parse_upload(line):
    """Extract the result of an FTPS upload."""
    header = parse_header(line)

    if header is None:
        return None

    match = UPLOAD_PATTERN.fullmatch(header["message"])

    if match is None:
        return None

    result = match.groupdict()
    result["bytes_received"] = int(result["bytes_received"])
    result["speed"] = float(result["speed"])

    return {**header, **result}

