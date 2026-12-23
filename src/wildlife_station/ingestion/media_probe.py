"""Read-only multimedia inspection using FFprobe."""

import json
import math
import os
import subprocess

from dataclasses import dataclass
from enum import Enum
from fractions import Fraction
from pathlib import Path

from .file_snapshot import (
    FileChangedError,
    FileSnapshot,
    inspect_file,
    same_snapshot,
    _snapshot,
)


class ProbeStatus(str, Enum):
    OK = "OK"
    PROBE_FAILED = "PROBE_FAILED"
    INVALID_METADATA = "INVALID_METADATA"
    TIMEOUT = "TIMEOUT"
    TOOL_ERROR = "TOOL_ERROR"
    FILE_ERROR = "FILE_ERROR"
    CHANGED = "CHANGED"


@dataclass(frozen=True)
class MediaMetadata:
    video_codec: str
    width: int
    height: int
    duration_seconds: float
    frame_rate: float | None
    audio_codecs: tuple[str, ...]


@dataclass(frozen=True)
class ProbeResult:
    status: ProbeStatus
    metadata: MediaMetadata | None = None
    error: str | None = None
    snapshot: FileSnapshot | None = None


def parse_frame_rate(value):
    """Parse an FFprobe frame rate."""

    try:
        rate = float(Fraction(value))

        if math.isfinite(rate) and rate > 0:
            return rate

    except (ValueError, TypeError, ZeroDivisionError, OverflowError):
        pass

    return None


def parse_metadata(data):
    """Extract usable video metadata."""

    streams = data["streams"]
    format_info = data["format"]

    video = next(
        (
            stream for stream in streams
            if stream.get("codec_type") == "video"
            and not stream.get(
                "disposition", {}
            ).get("attached_pic", 0)
        ),
        None,
    )

    if video is None:
        raise ValueError("No video stream")

    codec = video["codec_name"]
    width = video["width"]
    height = video["height"]

    duration = float(format_info["duration"])

    if not isinstance(codec, str) or not codec.strip():
        raise ValueError("Invalid video codec")

    if type(width) is not int or width <= 0:
        raise ValueError("Invalid video width")

    if type(height) is not int or height <= 0:
        raise ValueError("Invalid video height")

    if not math.isfinite(duration) or duration <= 0:
        raise ValueError("Invalid video duration")

    audio_codecs = tuple(
        stream["codec_name"]
        for stream in streams
        if stream.get("codec_type") == "audio"
        and isinstance(stream.get("codec_name"), str)
    )

    return MediaMetadata(
        video_codec=codec,
        width=width,
        height=height,
        duration_seconds=duration,
        frame_rate=parse_frame_rate(
            video.get("avg_frame_rate")
        ),
        audio_codecs=audio_codecs,
    )


def _run_probe(fd, timeout):
    """Run FFprobe on an opened file descriptor."""

    command = [
        "ffprobe",
        "-v", "error",
        "-protocol_whitelist", "file",
        "-show_entries",
        (
            "stream=codec_type,codec_name,width,height,"
            "avg_frame_rate:"
            "stream_disposition=attached_pic:"
            "format=duration,size"
        ),
        "-of", "json",
        "-i", f"/proc/self/fd/{fd}",
    ]

    try:
        process = subprocess.run(
            command,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            pass_fds=(fd,),
            check=False,
        )

    except subprocess.TimeoutExpired:
        return ProbeResult(
            ProbeStatus.TIMEOUT,
            error="FFprobe timeout",
        )

    except OSError as error:
        return ProbeResult(
            ProbeStatus.TOOL_ERROR,
            error=str(error),
        )

    if process.returncode != 0:
        return ProbeResult(
            ProbeStatus.PROBE_FAILED,
            error=process.stderr.strip()[:1000],
        )

    if process.stderr.strip():
        return ProbeResult(
            ProbeStatus.PROBE_FAILED,
            error=process.stderr.strip()[:1000],
        )

    try:
        data = json.loads(process.stdout)
        metadata = parse_metadata(data)

    except (
        ValueError,
        TypeError,
        KeyError,
        AttributeError,
        OverflowError,
    ) as error:
        return ProbeResult(
            ProbeStatus.INVALID_METADATA,
            error=str(error),
        )

    return ProbeResult(
        ProbeStatus.OK,
        metadata=metadata,
    )


def probe_media(path, timeout=15):
    """Inspect one media file without modifying it."""

    if not math.isfinite(timeout) or timeout <= 0:
        raise ValueError("Invalid probe timeout")

    path = Path(path)

    try:
        before = inspect_file(path)

        if before.is_empty:
            return ProbeResult(
                ProbeStatus.FILE_ERROR,
                error="Empty file",
                snapshot=before,
            )

        fd = os.open(
            path,
            os.O_RDONLY
            | os.O_NOFOLLOW
            | os.O_NONBLOCK,
        )

        try:
            opened = _snapshot(os.fstat(fd))

            if not same_snapshot(before, opened):
                raise FileChangedError(
                    "File changed before probing"
                )

            result = _run_probe(fd, timeout)

            after_fd = _snapshot(os.fstat(fd))
            after_path = inspect_file(path)

            if before != after_fd or before != after_path:
                raise FileChangedError(
                    "File changed during probing"
                )

            return ProbeResult(
                status=result.status,
                metadata=result.metadata,
                error=result.error,
                snapshot=before,
            )

        finally:
            os.close(fd)

    except FileChangedError as error:
        return ProbeResult(
            ProbeStatus.CHANGED,
            error=str(error),
        )

    except (OSError, ValueError) as error:
        return ProbeResult(
            ProbeStatus.FILE_ERROR,
            error=str(error),
        )