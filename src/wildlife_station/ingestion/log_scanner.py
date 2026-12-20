"""Discover FTPS log files for ShadeFeed."""

from pathlib import Path
from .log_reader import ingest_log_path


def discover_log_paths(log_path):
    """Return numbered archives, active log and unsupported files."""
    log_path = Path(log_path)
    prefix = log_path.name + "."

    archives = []
    unsupported = []

    for candidate in log_path.parent.iterdir():
        if not candidate.name.startswith(prefix):
            continue

        suffix = candidate.name[len(prefix):]

        if suffix.isascii() and suffix.isdecimal():
            archives.append((int(suffix), candidate))
        else:
            unsupported.append(candidate)

    archives.sort(key=lambda item: item[0], reverse=True)

    paths = [path for _, path in archives]
    paths.append(log_path)

    return paths, sorted(unsupported)
def scan_logs(connection, log_path):
    """Scan all discovered logs and report source-specific errors."""
    paths, unsupported = discover_log_paths(log_path)
    results = []

    for path in paths:
        try:
            source_id, processed = ingest_log_path(connection, path)

            results.append({
                "path": str(path),
                "status": "SCANNED",
                "source_id": source_id,
                "processed": processed,
                "error": None,
            })

        except (OSError, ValueError) as error:
            results.append({
                "path": str(path),
                "status": "ERROR",
                "source_id": None,
                "processed": None,
                "error": f"{type(error).__name__}: {error}",
            })

    for path in unsupported:
        results.append({
            "path": str(path),
            "status": "UNSUPPORTED",
            "source_id": None,
            "processed": None,
            "error": "Unsupported log archive format",
        })

    return results