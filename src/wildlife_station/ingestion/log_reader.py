"""Read FTPS log files incrementally for ShadeFeed."""
import os
from .log_parser import parse_line
from .sqlite_store import (
    find_latest_source,
    get_checkpoint,
    get_log_anchor,
    register_source,
    store_event,
)

MAX_LINE_BYTES = 64 * 1024


def iter_complete_lines(log_file, start_offset=0):
    """Yield complete log lines with their byte offsets."""
    log_file.seek(start_offset)

    while True:
        byte_offset = log_file.tell()
        raw_line = log_file.readline(MAX_LINE_BYTES + 1)

        if len(raw_line) > MAX_LINE_BYTES:
            raise ValueError("Log line exceeds maximum size")

        if not raw_line or not raw_line.endswith(b"\n"):
            return

        next_offset = log_file.tell()

        yield byte_offset, next_offset, raw_line

def verify_log_anchor(connection, source_id, log_file, checkpoint):
    """Check that the last stored line matches the log file."""
    if checkpoint == 0:
        return

    anchor = get_log_anchor(connection, source_id)

    if anchor is None:
        raise ValueError("Missing log anchor")

    byte_offset, raw_line = anchor
    expected = raw_line.encode("utf-8")

    if byte_offset + len(expected) != checkpoint:
        raise ValueError("Inconsistent log anchor")

    log_file.seek(byte_offset)
    actual = log_file.read(len(expected))

    if actual != expected:
        raise ValueError("Log anchor mismatch")

def ingest_log(connection, source_id, log_file):
    """Parse and persist complete lines from a known log source."""
    start_offset = get_checkpoint(connection, source_id)

    log_file.seek(0, 2)
    file_size = log_file.tell()

    if start_offset > file_size:
        raise ValueError("Log file is smaller than its checkpoint")

    verify_log_anchor(
        connection, source_id, log_file, start_offset
    )

    processed = 0

    for byte_offset, next_offset, raw_line in iter_complete_lines(
        log_file, start_offset
    ):
        line = raw_line.decode("utf-8")
        event = parse_line(line)

        store_event(
            connection,
            source_id,
            byte_offset,
            next_offset,
            line,
            event,
        )

        processed += 1

    return processed

def ingest_log_path(connection, path):
    """Identify an open log file and ingest its complete lines."""
    with open(path, "rb") as log_file:
        info = os.fstat(log_file.fileno())

        source = find_latest_source(
            connection, info.st_dev, info.st_ino
        )

        if source is None:
            source_id = register_source(
                connection,
                info.st_dev,
                info.st_ino,
                1,
                str(path),
            )
        else:
            source_id, generation, known_path = source

        processed = ingest_log(connection, source_id, log_file)

        if source is not None and known_path != str(path):
            register_source(
                connection,
                info.st_dev,
                info.st_ino,
                generation,
                str(path),
            )

        return source_id, processed