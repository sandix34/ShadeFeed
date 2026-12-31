"""Command-line entry point for the Storage V1 service."""

import argparse
import logging
import os
import signal
import sqlite3
import stat

from contextlib import closing, contextmanager
from pathlib import Path
from threading import Event

from ..ingestion.transfer_evidence import DEFAULT_INCOMING_ROOT

from .archive_preparation import (
    _check_catalog,
    _read_volume_pair,
)
from .ingestion_source_config import load_ingestion_source_binding
from .storage_service import (
    StorageServiceState,
    run_storage_service,
)
from .volume_guard import VolumeSpec


LOG = logging.getLogger(__name__)


def canonical_path(value):

    path = Path(value)

    if (
        not path.is_absolute()
        or ".." in path.parts
        or path == Path("/")
        or path.resolve(strict=False) != path
    ):
        raise ValueError("Invalid canonical storage path")

    return path


def verify_private_catalog_file(info):

    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_uid != os.geteuid()
        or info.st_nlink != 1
        or info.st_mode & 0o077
    ):
        raise ValueError("Catalog must be a private regular file")


def open_existing_catalog(path):
    """Open an existing private catalog without implicit creation."""

    path = canonical_path(path)

    directory = path.parent.stat()

    if (
        not stat.S_ISDIR(directory.st_mode)
        or directory.st_uid != os.geteuid()
        or directory.st_mode & 0o077
    ):
        raise ValueError("Catalog directory must be private")

    before = path.lstat()

    verify_private_catalog_file(before)

    connection = sqlite3.connect(
        path.as_uri() + "?mode=rw",
        uri=True,
    )

    try:

        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA busy_timeout = 5000")

        after = path.lstat()

        verify_private_catalog_file(after)

        if (
            before.st_dev, before.st_ino
        ) != (
            after.st_dev, after.st_ino
        ):
            raise ValueError("Catalog identity changed during opening")

        _check_catalog(connection)

        return connection

    except BaseException:

        connection.close()
        raise


def validate_paths(args):

    catalog = canonical_path(args.catalog)
    binding = canonical_path(args.source_binding)
    mount = canonical_path(args.archive_mount)
    incoming = canonical_path(args.incoming_root)
    log = canonical_path(args.log_path)

    if catalog == binding:
        raise ValueError("Catalog and source binding must differ")

    for path in (catalog, binding, incoming, log):

        if path.is_relative_to(mount) or mount.is_relative_to(path):
            raise ValueError("Archive mount overlaps a protected path")

    return catalog, binding, mount, incoming, log


@contextmanager
def stop_signals(stop):

    previous = {}

    def request_stop(signum, frame):
        stop.set()

    try:

        for name in (signal.SIGINT, signal.SIGTERM):
            previous[name] = signal.signal(name, request_stop)

        yield

    finally:

        for name, handler in previous.items():
            signal.signal(name, handler)


def log_cycle(report):

    LOG.info(
        "Storage cycle state=%s executed=%d cleanup_attempted=%d "
        "prepared=%d reason=%s",
        report.state.value,
        report.executed_count,
        report.cleanup_attempted_count,
        report.prepared_count,
        report.reason,
    )


def build_parser():

    parser = argparse.ArgumentParser(
        description="ShadeFeed Storage V1 service"
    )

    parser.add_argument("--catalog", type=Path, required=True)
    parser.add_argument("--source-binding", type=Path, required=True)
    parser.add_argument("--archive-mount", type=Path, required=True)
    parser.add_argument("--archive-uuid", required=True)

    parser.add_argument("--source-volume-id", default="incoming")
    parser.add_argument("--destination-volume-id", default="archive")
    parser.add_argument("--camera-id", default="umbra")

    parser.add_argument(
        "--incoming-root",
        type=Path,
        default=Path(DEFAULT_INCOMING_ROOT),
    )

    parser.add_argument(
        "--log-path",
        type=Path,
        default=Path("/var/log/vsftpd.log"),
    )

    parser.add_argument("--interval", type=int, default=10)
    parser.add_argument("--once", action="store_true")

    return parser


def main(argv=None):

    logging.basicConfig(
        level=logging.INFO,
        format="%(levelname)s %(message)s",
    )

    args = build_parser().parse_args(argv)

    try:

        if not 1 <= args.interval <= 3600:
            raise ValueError("Invalid storage service interval")

        catalog, binding_path, mount, incoming, log = (
            validate_paths(args)
        )

        spec = VolumeSpec(mount, args.archive_uuid)

        binding = load_ingestion_source_binding(binding_path)

        stop = Event()

        with stop_signals(stop), closing(
            open_existing_catalog(catalog)
        ) as connection:

            volumes = _read_volume_pair(
                connection,
                args.source_volume_id,
                args.destination_volume_id,
            )

            if volumes[1] != spec.filesystem_uuid:
                raise ValueError("Destination UUID differs from catalog")

            report = run_storage_service(
                connection,
                binding,
                spec,
                source_volume_id=args.source_volume_id,
                destination_volume_id=args.destination_volume_id,
                camera_id=args.camera_id,
                interval_seconds=args.interval,
                stop_event=stop,
                max_cycles=1 if args.once else None,
                on_cycle=log_cycle,
                incoming_root=incoming,
                log_path=log,
            )

        LOG.info(
            "Storage service state=%s cycles=%d reason=%s",
            report.state.value,
            report.completed_cycles,
            report.reason,
        )

        if report.state == StorageServiceState.REVIEW_REQUIRED:
            return 2

        return 0 if report.successful else 1

    except (OSError, sqlite3.Error, ValueError, RuntimeError) as error:

        LOG.error("Storage service startup or execution failed: %s", error)

        return 1


if __name__ == "__main__":
    raise SystemExit(main())
