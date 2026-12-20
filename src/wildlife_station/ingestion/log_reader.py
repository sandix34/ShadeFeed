"""Read FTPS log files incrementally for ShadeFeed."""

from .log_parser import parse_line
from .sqlite_store import get_checkpoint, store_event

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

def ingest_log(connection, source_id, log_file):
    """Parse and persist complete lines from a known log source."""
    start_offset = get_checkpoint(connection, source_id)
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