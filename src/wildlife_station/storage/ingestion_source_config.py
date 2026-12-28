"""Protected persistence of ingestion database identity bindings."""

import json
import os
import re
import stat

from contextlib import contextmanager
from pathlib import Path
from uuid import UUID, uuid4

from .ingestion_source_identity import IngestionSourceBinding


CONFIG_VERSION = 1
MAX_CONFIG_BYTES = 16384

EXPECTED_FIELDS = frozenset({
    "version",
    "source_id",
    "database_path",
    "filesystem_uuid",
    "inode",
    "anchor_id",
    "anchor_sha256",
})


class SourceConfigError(RuntimeError):
    """Raised when source configuration cannot be safely persisted."""


def _unique_fields(pairs):
    """Reject duplicate JSON object keys."""

    result = {}

    for key, value in pairs:

        if key in result:
            raise ValueError("Duplicate configuration field")

        result[key] = value

    return result


def _decode_binding(data):
    """Validate the complete configuration structure."""

    if (
        not isinstance(data, dict)
        or set(data) != EXPECTED_FIELDS
        or type(data["version"]) is not int
        or data["version"] != CONFIG_VERSION
    ):
        raise ValueError("Invalid source configuration schema")

    source_id = data["source_id"]

    if (
        not isinstance(source_id, str)
        or str(UUID(source_id)) != source_id
    ):
        raise ValueError("Invalid source identifier")

    database_path = data["database_path"]

    if (
        not isinstance(database_path, str)
        or "\x00" in database_path
    ):
        raise ValueError("Invalid database path")

    path = Path(database_path)

    if (
        not path.is_absolute()
        or ".." in path.parts
        or str(path) != database_path
        or not path.name
    ):
        raise ValueError("Invalid database path")

    filesystem_uuid = data["filesystem_uuid"]

    if (
        not isinstance(filesystem_uuid, str)
        or re.fullmatch(
            r"[A-Za-z0-9][A-Za-z0-9-]{0,127}",
            filesystem_uuid,
        ) is None
    ):
        raise ValueError("Invalid filesystem UUID")

    inode = data["inode"]
    anchor_id = data["anchor_id"]
    digest = data["anchor_sha256"]

    if (
        type(inode) is not int
        or not 0 < inode < 2**64
        or type(anchor_id) is not int
        or not 0 < anchor_id < 2**63
        or not isinstance(digest, str)
        or re.fullmatch(r"[0-9a-f]{64}", digest) is None
    ):
        raise ValueError("Invalid source anchor or inode")

    return IngestionSourceBinding(
        source_id=source_id,
        database_path=path,
        filesystem_uuid=filesystem_uuid,
        inode=inode,
        anchor_id=anchor_id,
        anchor_sha256=digest,
    )


def _encode_binding(binding):
    """Serialize a validated source binding."""

    if not isinstance(binding, IngestionSourceBinding):
        raise ValueError("Ingestion source binding required")

    data = {
        "version": CONFIG_VERSION,
        "source_id": binding.source_id,
        "database_path": str(binding.database_path),
        "filesystem_uuid": binding.filesystem_uuid,
        "inode": binding.inode,
        "anchor_id": binding.anchor_id,
        "anchor_sha256": binding.anchor_sha256,
    }

    if _decode_binding(data) != binding:
        raise ValueError("Invalid source binding")

    payload = (
        json.dumps(data, indent=2, sort_keys=True) + "\n"
    ).encode("utf-8")

    if len(payload) > MAX_CONFIG_BYTES:
        raise ValueError("Configuration exceeds maximum size")

    return payload


def _identity(info):

    return (info.st_dev, info.st_ino)


def _snapshot(info):

    return (
        info.st_dev,
        info.st_ino,
        info.st_size,
        info.st_mtime_ns,
        info.st_ctime_ns,
        info.st_mode,
        info.st_uid,
        info.st_nlink,
    )


def _verify_directory(fd, directory):
    """Require a private directory owned by the current user."""

    opened = os.fstat(fd)
    current = directory.lstat()

    if (
        directory.resolve(strict=True) != directory
        or not stat.S_ISDIR(opened.st_mode)
        or not stat.S_ISDIR(current.st_mode)
        or _identity(opened) != _identity(current)
        or opened.st_uid != os.geteuid()
        or stat.S_IMODE(opened.st_mode) != 0o700
    ):
        raise SourceConfigError(
            "Unsafe source configuration directory"
        )


@contextmanager
def _open_directory(path):

    if (
        not path.is_absolute()
        or not path.name
        or ".." in path.parts
    ):
        raise ValueError("Invalid configuration path")

    directory = path.parent

    fd = os.open(
        directory,
        os.O_RDONLY
        | os.O_DIRECTORY
        | os.O_NOFOLLOW
        | os.O_CLOEXEC,
    )

    try:
        _verify_directory(fd, directory)

        yield fd

        _verify_directory(fd, directory)

    finally:
        os.close(fd)


def _verify_file(info):
    """Require a private regular configuration file."""

    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_uid != os.geteuid()
        or stat.S_IMODE(info.st_mode) != 0o600
        or info.st_nlink != 1
        or not 0 < info.st_size <= MAX_CONFIG_BYTES
    ):
        raise SourceConfigError(
            "Unsafe source configuration file"
        )


def save_ingestion_source_binding(path, binding):
    """Publish a new binding without replacing an existing file."""

    try:
        path = Path(path)
        payload = _encode_binding(binding)

        with _open_directory(path) as directory_fd:

            temporary_name = (
                f".source-binding-{uuid4().hex}.tmp"
            )

            temporary_exists = False

            try:

                fd = os.open(
                    temporary_name,
                    os.O_WRONLY
                    | os.O_CREAT
                    | os.O_EXCL
                    | os.O_NOFOLLOW
                    | os.O_CLOEXEC,
                    0o600,
                    dir_fd=directory_fd,
                )

                temporary_exists = True

                try:

                    os.fchmod(fd, 0o600)

                    remaining = memoryview(payload)

                    while remaining:

                        written = os.write(fd, remaining)

                        if written <= 0:
                            raise OSError("Incomplete configuration write")

                        remaining = remaining[written:]

                    os.fsync(fd)

                    stored = os.fstat(fd)
                    _verify_file(stored)

                finally:
                    os.close(fd)

                _verify_directory(
                    directory_fd, path.parent
                )

                staged = os.stat(
                    temporary_name,
                    dir_fd=directory_fd,
                    follow_symlinks=False,
                )

                if _snapshot(staged) != _snapshot(stored):
                    raise SourceConfigError(
                        "Temporary configuration changed"
                    )

                os.link(
                    temporary_name,
                    path.name,
                    src_dir_fd=directory_fd,
                    dst_dir_fd=directory_fd,
                    follow_symlinks=False,
                )

                os.unlink(
                    temporary_name,
                    dir_fd=directory_fd,
                )

                temporary_exists = False

                os.fsync(directory_fd)

                final = os.stat(
                    path.name,
                    dir_fd=directory_fd,
                    follow_symlinks=False,
                )

                _verify_file(final)

                if (
                    _identity(final) != _identity(stored)
                    or final.st_size != len(payload)
                ):
                    raise SourceConfigError(
                        "Published configuration changed"
                    )

            finally:

                if temporary_exists:

                    os.unlink(
                        temporary_name,
                        dir_fd=directory_fd,
                    )

    except (OSError, ValueError, TypeError) as error:

        raise SourceConfigError(
            "Unable to safely save ingestion source binding"
        ) from error


def load_ingestion_source_binding(path):
    """Read an existing binding without modifying its content."""

    try:
        path = Path(path)

        with _open_directory(path) as directory_fd:

            fd = os.open(
                path.name,
                os.O_RDONLY
                | os.O_NOFOLLOW
                | os.O_NONBLOCK
                | os.O_CLOEXEC,
                dir_fd=directory_fd,
            )

            try:

                before = os.fstat(fd)
                _verify_file(before)

                payload = bytearray()

                while len(payload) <= MAX_CONFIG_BYTES:

                    chunk = os.read(
                        fd,
                        MAX_CONFIG_BYTES + 1 - len(payload),
                    )

                    if not chunk:
                        break

                    payload.extend(chunk)

                after = os.fstat(fd)

                current = os.stat(
                    path.name,
                    dir_fd=directory_fd,
                    follow_symlinks=False,
                )

                if (
                    len(payload) > MAX_CONFIG_BYTES
                    or len(payload) != before.st_size
                    or _snapshot(before) != _snapshot(after)
                    or _snapshot(after) != _snapshot(current)
                ):
                    raise SourceConfigError(
                        "Configuration changed during access"
                    )

                data = json.loads(
                    payload.decode("utf-8"),
                    object_pairs_hook=_unique_fields,
                )

                return _decode_binding(data)

            finally:
                os.close(fd)

    except (OSError, ValueError, TypeError) as error:

        raise SourceConfigError(
            "Unable to safely load ingestion source binding"
        ) from error
