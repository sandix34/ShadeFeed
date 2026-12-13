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
    result["event"] = "UPLOAD"

    return {**header, **result}

STOR_PATTERN = re.compile(
    r'FTP command: '
    r'Client "(?P<client_ip>[^"]+)", '
    r'"STOR (?P<filename>[^"]+)"'
)


def parse_stor(line):
    """Extract the beginning of an FTPS transfer attempt."""
    header = parse_header(line)

    if header is None:
        return None

    match = STOR_PATTERN.fullmatch(header["message"])

    if match is None:
        return None

    result = match.groupdict()
    result["event"] = "STOR"

    return {**header, **result}

RESPONSE_PATTERN = re.compile(
    r'FTP response: '
    r'Client "(?P<client_ip>[^"]+)", '
    r'"(?P<response_code>[1-5][0-9]{2}) '
    r'(?P<response_text>[^"]*)"'
)


def parse_response(line):
    """Extract an FTP protocol response."""
    header = parse_header(line)

    if header is None:
        return None

    match = RESPONSE_PATTERN.fullmatch(header["message"])

    if match is None:
        return None

    result = match.groupdict()
    result["response_code"] = int(result["response_code"])
    result["event"] = "FTP_RESPONSE"

    return {**header, **result}
def parse_line(line):
    """Parse a supported vsftpd event."""

    for parser in (parse_stor, parse_upload, parse_response):
        result = parser(line)

        if result is not None:
            return result

    return None

