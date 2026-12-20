
"""Resolve FTPS paths to local reception files."""

from pathlib import Path, PurePosixPath


DEFAULT_FTP_DIRECTORY = "/incoming"

DEFAULT_INCOMING_ROOT = Path(
    "/srv/shadefeed/umbra/incoming"
)


def resolve_upload_path(
    upload_path,
    incoming_root=DEFAULT_INCOMING_ROOT,
    ftp_directory=DEFAULT_FTP_DIRECTORY,
):
    """Map an absolute FTPS path to a local reception path."""

    root = Path(incoming_root)
    directory = PurePosixPath(ftp_directory)

    if not root.is_absolute() or ".." in root.parts:
        raise ValueError("Invalid local incoming directory")

    if not directory.is_absolute() or ".." in directory.parts:
        raise ValueError("Invalid FTPS directory")

    if (
        not isinstance(upload_path, str)
        or not upload_path
        or "\x00" in upload_path
    ):
        raise ValueError("Invalid upload path")

    uploaded = PurePosixPath(upload_path)

    if not uploaded.is_absolute():
        raise ValueError("Upload path must be absolute")

    if str(uploaded) != upload_path or ".." in uploaded.parts:
        raise ValueError("Non-canonical upload path")

    if not uploaded.name or uploaded.parent != directory:
        raise ValueError("Upload outside configured directory")

    return root / uploaded.name


def resolve_stor_filename(
    filename,
    incoming_root=DEFAULT_INCOMING_ROOT,
    ftp_directory=DEFAULT_FTP_DIRECTORY,
):
    """Resolve a STOR filename within the configured directory."""

    if not isinstance(filename, str) or not filename:
        raise ValueError("Invalid STOR filename")

    if filename.startswith("/"):
        upload_path = filename

    else:
        if "/" in filename or filename in (".", ".."):
            raise ValueError("Unsupported relative STOR path")

        directory = str(PurePosixPath(ftp_directory))
        upload_path = f"{directory.rstrip('/')}/{filename}"

    return resolve_upload_path(
        upload_path,
        incoming_root,
        ftp_directory,
    )


def is_video_candidate(path):
    """Return whether a file has a supported video extension."""

    return Path(path).suffix.lower() == ".mp4"
