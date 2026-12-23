"""Deep multimedia integrity checks using FFmpeg."""

import math
import os
import subprocess
import time

from dataclasses import dataclass
from enum import Enum
from pathlib import Path

from .file_snapshot import (
    FileChangedError,
    FileSnapshot,
    inspect_file,
    _snapshot,
)


class DecodeStatus(str, Enum):
    OK = "OK"
    DECODE_FAILED = "DECODE_FAILED"
    TIMEOUT = "TIMEOUT"
    TOOL_ERROR = "TOOL_ERROR"
    FILE_ERROR = "FILE_ERROR"
    CHANGED = "CHANGED"


@dataclass(frozen=True)
class DecodeResult:
    status: DecodeStatus
    elapsed_seconds: float = 0.0
    error: str | None = None
    snapshot: FileSnapshot | None = None


def _run_decode(fd, timeout):
    """Decode video and audio without producing output files."""

    command = [
        "ffmpeg",
        "-nostdin",
        "-hide_banner",
        "-v", "error",
        "-xerror",
        "-abort_on", "empty_output",
        "-err_detect", "explode",
        "-protocol_whitelist", "file",
        "-i", f"/proc/self/fd/{fd}",
        "-map", "0:V",
        "-map", "0:a?",
        "-fps_mode:v", "passthrough",
        "-enc_time_base:v", "demux",
        "-f", "null",
        "-",
    ]

    start = time.perf_counter()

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
        return DecodeResult(
            status=DecodeStatus.TIMEOUT,
            elapsed_seconds=time.perf_counter() - start,
            error="FFmpeg timeout",
        )

    except OSError as error:
        return DecodeResult(
            status=DecodeStatus.TOOL_ERROR,
            elapsed_seconds=time.perf_counter() - start,
            error=str(error),
        )

    elapsed = time.perf_counter() - start

    if process.returncode != 0 or process.stderr.strip():

        return DecodeResult(
            status=DecodeStatus.DECODE_FAILED,
            elapsed_seconds=elapsed,
            error=process.stderr.strip()[:1000]
            or f"FFmpeg exit code {process.returncode}",
        )

    return DecodeResult(
        status=DecodeStatus.OK,
        elapsed_seconds=elapsed,
    )


def decode_media(path, timeout=180):
    """Check media integrity without modifying the source."""

    if not math.isfinite(timeout) or timeout <= 0:
        raise ValueError("Invalid decode timeout")

    path = Path(path)

    try:
        before = inspect_file(path)

        if before.is_empty:
            return DecodeResult(
                status=DecodeStatus.FILE_ERROR,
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

            if opened != before:
                raise FileChangedError(
                    "File changed before decoding"
                )

            result = _run_decode(fd, timeout)

            after_fd = _snapshot(os.fstat(fd))

            try:
                after_path = inspect_file(path)

            except (OSError, ValueError) as error:
                raise FileChangedError(
                    "File unavailable after decoding"
                ) from error

            if before != after_fd or before != after_path:
                raise FileChangedError(
                    "File changed during decoding"
                )

            return DecodeResult(
                status=result.status,
                elapsed_seconds=result.elapsed_seconds,
                error=result.error,
                snapshot=before,
            )

        finally:
            os.close(fd)

    except FileChangedError as error:
        return DecodeResult(
            status=DecodeStatus.CHANGED,
            error=str(error),
        )

    except (OSError, ValueError) as error:
        return DecodeResult(
            status=DecodeStatus.FILE_ERROR,
            error=str(error),
        )