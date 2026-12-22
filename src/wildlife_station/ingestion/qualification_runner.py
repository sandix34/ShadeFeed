"""Execute a media qualification plan conservatively."""

from dataclasses import dataclass
from enum import Enum
from pathlib import Path

from .file_snapshot import (
    FileSnapshot,
    FileChangedError,
    inspect_file,
)

from .media_probe import (
    ProbeStatus,
    ProbeResult,
    probe_media,
)

from .media_decode import (
    DecodeStatus,
    DecodeResult,
    decode_media,
)

from .qualification_policy import (
    QualificationAction,
    QualificationPlan,
)


class QualificationStatus(str, Enum):
    WAIT = "WAIT"
    RETRY = "RETRY"
    REVIEW = "REVIEW"
    METADATA_OK = "METADATA_OK"
    DECODE_OK = "DECODE_OK"


@dataclass(frozen=True)
class QualificationResult:
    status: QualificationStatus
    reason: str
    snapshot: FileSnapshot | None = None
    probe: ProbeResult | None = None
    decode: DecodeResult | None = None


def run_qualification(
    path,
    plan: QualificationPlan,
    expected_snapshot: FileSnapshot | None,
):
    """Run the requested checks against one physical file."""

    if plan.action == QualificationAction.WAIT:
        return QualificationResult(
            QualificationStatus.WAIT,
            plan.reason,
        )

    if plan.action == QualificationAction.REVIEW:
        return QualificationResult(
            QualificationStatus.REVIEW,
            plan.reason,
            snapshot=expected_snapshot,
        )

    if plan.action not in (
        QualificationAction.PROBE,
        QualificationAction.PROBE_AND_DECODE,
    ):
        raise ValueError("Unsupported qualification action")

    if expected_snapshot is None:
        return QualificationResult(
            QualificationStatus.REVIEW,
            "Missing physical snapshot",
        )

    path = Path(path)

    try:
        current = inspect_file(path)

    except (OSError, ValueError, FileChangedError) as error:
        return QualificationResult(
            QualificationStatus.RETRY,
            str(error),
        )

    if current != expected_snapshot:
        return QualificationResult(
            QualificationStatus.RETRY,
            "File changed before qualification",
            snapshot=current,
        )

    if current.is_empty:
        return QualificationResult(
            QualificationStatus.REVIEW,
            "Empty file",
            snapshot=current,
        )

    probe = probe_media(path)

    if probe.status in (
        ProbeStatus.TIMEOUT,
        ProbeStatus.TOOL_ERROR,
        ProbeStatus.FILE_ERROR,
        ProbeStatus.CHANGED,
    ):
        return QualificationResult(
            QualificationStatus.RETRY,
            probe.status.value,
            snapshot=current,
            probe=probe,
        )

    if probe.snapshot != expected_snapshot:
        return QualificationResult(
            QualificationStatus.RETRY,
            "File identity changed during probe",
            snapshot=current,
            probe=probe,
        )

    if probe.status != ProbeStatus.OK or probe.metadata is None:
        return QualificationResult(
            QualificationStatus.REVIEW,
            probe.status.value,
            snapshot=current,
            probe=probe,
        )

    if plan.action == QualificationAction.PROBE:
        return QualificationResult(
            QualificationStatus.METADATA_OK,
            "Media metadata inspected",
            snapshot=current,
            probe=probe,
        )

    decode = decode_media(path)

    if decode.status in (
        DecodeStatus.TIMEOUT,
        DecodeStatus.TOOL_ERROR,
        DecodeStatus.FILE_ERROR,
        DecodeStatus.CHANGED,
    ):
        return QualificationResult(
            QualificationStatus.RETRY,
            decode.status.value,
            snapshot=current,
            probe=probe,
            decode=decode,
        )

    if decode.snapshot != expected_snapshot:
        return QualificationResult(
            QualificationStatus.RETRY,
            "File identity changed during decode",
            snapshot=current,
            probe=probe,
            decode=decode,
        )

    if decode.status != DecodeStatus.OK:
        return QualificationResult(
            QualificationStatus.REVIEW,
            decode.status.value,
            snapshot=current,
            probe=probe,
            decode=decode,
        )

    return QualificationResult(
        QualificationStatus.DECODE_OK,
        "Deep media decoding completed",
        snapshot=current,
        probe=probe,
        decode=decode,
    )