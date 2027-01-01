"""Read-only retention preview for the operational Storage V1 catalog."""

import argparse
import sqlite3
import time

from collections import Counter
from contextlib import closing
from datetime import datetime
from pathlib import Path

from wildlife_station.ingestion.file_snapshot import (
    inspect_file,
    FileChangedError,
)

from .disk_capacity import inspect_capacity
from .qualification_reader import (
    open_ingestion_readonly,
    read_latest_qualification,
    assess_qualification,
)
from .retention_policy import (
    RetentionRecording,
    preview_retention,
)
from .volume_guard import (
    VolumeSpec,
    VolumeState,
    inspect_volume,
)


def open_catalog_readonly(path):
    path = Path(path).resolve(strict=True)
    db = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA query_only = ON")
    return db


def archive_timestamp(value):
    if not value:
        return None

    try:
        dt = datetime.fromisoformat(value)

        if dt.tzinfo is None:
            return None

        stamp = int(dt.timestamp())
        return stamp if stamp >= 0 else None

    except (ValueError, TypeError, OverflowError):
        return None


def read_catalog_rows(db):
    if db.execute("PRAGMA query_only").fetchone()[0] != 1:
        raise ValueError("Read-only catalog required")

    return {
        row["filename"]: row
        for row in db.execute("""
            SELECT
                s.relative_path AS filename,
                r.protected,
                r.sha256,
                s.device AS source_device,
                s.inode AS source_inode,
                s.size_bytes AS source_size,
                s.mtime_ns AS source_mtime,
                s.ctime_ns AS source_ctime,
                o.expected_sha256,
                o.expected_size_bytes,
                o.destination_filename,
                c.state AS cleanup_state,
                c.completed_at,
                c.final_ctime_ns,
                d.relative_path AS archive_filename,
                d.device AS archive_device,
                d.inode AS archive_inode,
                d.size_bytes AS archive_size,
                d.mtime_ns AS archive_mtime,
                e.state AS publication_state

            FROM recording_locations s
            JOIN recordings r ON r.recording_id = s.recording_id
            LEFT JOIN archive_operations o
                ON o.source_location_id = s.location_id
                AND o.destination_volume_id = 'archive'
            LEFT JOIN archive_cleanup_state c
                ON c.operation_id = o.operation_id
            LEFT JOIN recording_locations d
                ON d.location_id = c.location_id
                AND d.recording_id = s.recording_id
                AND d.volume_id = 'archive'
                AND d.ended_at IS NULL
            LEFT JOIN archive_events e
                ON e.event_id = c.publication_event_id
                AND e.operation_id = o.operation_id
                AND e.event_id = (
                    SELECT MAX(event_id)
                    FROM archive_events
                    WHERE operation_id = o.operation_id
                )

            WHERE s.volume_id = 'incoming'
              AND s.ended_at IS NULL
        """)
    }


def archive_matches(row, snapshot, spec, report):
    if (
        row is None
        or report.state != VolumeState.READY
        or row["cleanup_state"] != "COMPLETE"
        or row["publication_state"] != "PUBLISHED"
        or row["expected_sha256"] != row["sha256"]
        or row["expected_size_bytes"] != snapshot.size
        or not row["archive_filename"]
        or row["archive_filename"] != row["destination_filename"]
    ):
        return False

    current_source = (
        snapshot.device, snapshot.inode, snapshot.size,
        snapshot.mtime_ns, snapshot.ctime_ns,
    )

    catalog_source = (
        row["source_device"], row["source_inode"], row["source_size"],
        row["source_mtime"], row["source_ctime"],
    )

    if current_source != catalog_source:
        return False

    name = row["archive_filename"]

    if Path(name).name != name or name in (".", ".."):
        return False

    try:
        dest = inspect_file(spec.mount_point / name)
    except (OSError, ValueError, FileChangedError):
        return False

    return (
        dest.device == row["archive_device"]
        == report.capacity.device_id
        and dest.inode == row["archive_inode"]
        and dest.size == row["archive_size"] == snapshot.size
        and dest.mtime_ns == row["archive_mtime"]
        and dest.ctime_ns == row["final_ctime_ns"]
    )


def main():
    parser = argparse.ArgumentParser(
        description="ShadeFeed retention simulation — no deletion"
    )

    parser.add_argument("--catalog", required=True)
    parser.add_argument("--ingestion-db", required=True)
    parser.add_argument("--incoming-root", required=True)
    parser.add_argument("--archive-mount", required=True)

    args = parser.parse_args()
    root = Path(args.incoming_root)

    capacity = inspect_capacity(root).capacity
    if capacity is None:
        raise RuntimeError("Incoming capacity unavailable")

    records = []
    qualifications = Counter()
    skipped = []

    with closing(open_catalog_readonly(args.catalog)) as db:
        db.execute("BEGIN")
        rows = read_catalog_rows(db)

        volume = db.execute("""
            SELECT filesystem_uuid FROM storage_volumes
            WHERE volume_id = 'archive'
        """).fetchone()

        if volume is None:
            raise RuntimeError("Archive volume not registered")

        spec = VolumeSpec(Path(args.archive_mount), volume[0])
        report = inspect_volume(spec)

        with closing(open_ingestion_readonly(args.ingestion_db)) as ingest:
            ingest.execute("BEGIN")

            for path in sorted(root.glob("*.mp4")):
                try:
                    snapshot = inspect_file(path)

                    if snapshot.size == 0:
                        skipped.append(path.name)
                        continue

                    obs = read_latest_qualification(ingest, path)
                    qualification = assess_qualification(
                        path, snapshot, obs
                    )

                    qualifications[qualification.state.value] += 1
                    row = rows.get(path.name)

                    records.append(RetentionRecording(
                        recording_id=path.name,
                        size_bytes=snapshot.size,
                        catalogued=row is not None,
                        protected=True if row is None else bool(row["protected"]),
                        qualified=qualification.state.value == "QUALIFIED",
                        archive_confirmed=archive_matches(
                            row, snapshot, spec, report
                        ),
                        independent_remote_copy_verified=False,
                        archived_at=archive_timestamp(
                            row["completed_at"]
                        ) if row is not None else None,
                    ))

                except (OSError, ValueError, FileChangedError):
                    skipped.append(path.name)

    result = preview_retention(
        records, capacity, now=int(time.time())
    )

    reasons = Counter(
        reason
        for decision in result.decisions
        for reason in decision.reasons
    )

    print("Mode: SIMULATION ONLY")
    print("Archive volume:", report.state.value)
    print("Assessed recordings:", len(records))
    print("Skipped / unassessable:", skipped)
    print("Qualifications:", dict(qualifications))
    print("Durable archive snapshots matched:",
          sum(r.archive_confirmed for r in records))
    print("Incoming available percent:",
          round(capacity.available_percent, 2))
    print("Capacity pressure:", result.pressure)
    print("Selected:", sum(d.selected for d in result.decisions))
    print("Block reasons:", dict(reasons))
    print("Target release bytes:", result.target_release_bytes)
    print("Estimated release bytes:", result.estimated_release_bytes)
    print("Remote copy evidence: NOT IMPLEMENTED")
    print("No files deleted")


if __name__ == "__main__":
    main()
