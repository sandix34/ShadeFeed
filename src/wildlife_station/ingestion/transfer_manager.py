"""Correlate FTPS transfer attempts for ShadeFeed."""

from dataclasses import dataclass
from enum import Enum
from pathlib import PurePosixPath


class TransferState(str, Enum):
    IN_PROGRESS = "IN_PROGRESS"
    SUCCESS = "SUCCESS"
    FAILED = "FAILED"
    UNKNOWN = "UNKNOWN"


@dataclass(frozen=True)
class TransferAttempt:
    start_event_id: int
    state: TransferState = TransferState.IN_PROGRESS
    outcome_event_id: int | None = None
    reason: str | None = None

def matches_filename(filename, upload_path, upload_directory):
    """Match a STOR filename against a known FTPS destination."""
    if not filename or not upload_path:
        return False

    directory = PurePosixPath(upload_directory)
    uploaded = PurePosixPath(upload_path)

    if not directory.is_absolute() or ".." in directory.parts:
        raise ValueError("Invalid FTPS upload directory")

    if (
        not uploaded.is_absolute()
        or ".." in uploaded.parts
        or upload_path.endswith("/")
    ):
        return False

    if uploaded.parent != directory:
        return False

    return filename in (uploaded.name, str(uploaded))

def is_transfer_candidate(start, outcome, upload_directory):
    """Check whether an upload outcome could match a STOR event."""
    if start.get("event_type") != "STOR":
        return False

    if outcome.get("event_type") != "UPLOAD":
        return False

    if outcome.get("status") not in ("OK", "FAIL"):
        return False

    for field in ("source_id", "pid", "username", "client_ip"):
        value = start.get(field)

        if value is None or value == "":
            return False

        if value != outcome.get(field):
            return False

    if start["byte_offset"] >= outcome["byte_offset"]:
        return False

    return matches_filename(
        start.get("filename"),
        outcome.get("path"),
        upload_directory,
    )

@dataclass(frozen=True)
class UnmatchedOutcome:
    event_id: int
    reason: str
    candidate_ids: tuple[int, ...] = ()


def event_context(event):
    """Return the available correlation context."""
    context = tuple(
        event.get(field)
        for field in ("source_id", "pid", "username", "client_ip")
    )

    if any(value is None or value == "" for value in context):
        return None

    return context

def correlate_events(events, upload_directory):
    """Correlate a bounded batch of stored log events."""
    attempts = {}
    pending = {}
    unmatched = []

    seen_ids = set()
    seen_positions = set()

    ordered = sorted(
        events,
        key=lambda event: (
            event["source_id"], event["byte_offset"]
        ),
    )

    for event in ordered:
        event_id = event["id"]
        position = (event["source_id"], event["byte_offset"])

        if event_id in seen_ids or position in seen_positions:
            raise ValueError("Duplicate input event")

        seen_ids.add(event_id)
        seen_positions.add(position)

        kind = event.get("event_type")
        context = event_context(event)

        if kind == "STOR":
            if context is None or not event.get("filename"):
                attempts[event_id] = TransferAttempt(
                    event_id,
                    TransferState.UNKNOWN,
                    reason="Missing transfer context",
                )
            else:
                attempts[event_id] = TransferAttempt(event_id)
                pending.setdefault(context, []).append(event)

        elif kind == "UPLOAD":
            candidates = [
                start
                for start in pending.get(context, [])
                if is_transfer_candidate(
                    start, event, upload_directory
                )
            ]

            if len(candidates) == 1:
                start = candidates[0]
                start_id = start["id"]

                state = (
                    TransferState.SUCCESS
                    if event["status"] == "OK"
                    else TransferState.FAILED
                )

                attempts[start_id] = TransferAttempt(
                    start_id,
                    state,
                    outcome_event_id=event_id,
                )

                pending[context].remove(start)

            else:
                reason = (
                    "Ambiguous STOR candidates"
                    if candidates
                    else "No matching STOR"
                )

                unmatched.append(UnmatchedOutcome(
                    event_id,
                    reason,
                    tuple(start["id"] for start in candidates),
                ))

                for start in candidates:
                    start_id = start["id"]

                    attempts[start_id] = TransferAttempt(
                        start_id,
                        TransferState.UNKNOWN,
                        reason=reason,
                    )

                    pending[context].remove(start)

        elif (
            kind == "FTP_RESPONSE"
            and event.get("response_code") in (221, 421)
        ):
            for start in pending.pop(context, []):
                start_id = start["id"]

                attempts[start_id] = TransferAttempt(
                    start_id,
                    TransferState.UNKNOWN,
                    reason="Session ended without upload outcome",
                )

    return list(attempts.values()), unmatched