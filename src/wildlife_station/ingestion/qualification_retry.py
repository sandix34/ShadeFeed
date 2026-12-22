"""Persistent qualification retry decisions."""

import math

from enum import Enum
from pathlib import Path

from .qualification_runner import QualificationStatus
from .qualification_store import QUALIFICATION_VERSION


class RetryDecision(str, Enum):
    ALLOW = "ALLOW"
    COOLDOWN = "COOLDOWN"
    REVIEW = "REVIEW"
    RETRY_LIMIT = "RETRY_LIMIT"


class QualificationRetryGate:
    """Combine durable qualification history with monotonic delays."""

    def __init__(
        self,
        retry_seconds=60.0,
        max_retries=3,
    ):
        if (
            isinstance(retry_seconds, bool)
            or not isinstance(retry_seconds, (int, float))
            or not math.isfinite(retry_seconds)
            or retry_seconds <= 0
        ):
            raise ValueError("Invalid retry interval")

        if type(max_retries) is not int or max_retries <= 0:
            raise ValueError("Invalid retry limit")

        self.retry_seconds = retry_seconds
        self.max_retries = max_retries

        self._observed = {}

    def _validate_time(self, now):
        if (
            isinstance(now, bool)
            or not isinstance(now, (int, float))
            or not math.isfinite(now)
            or now < 0
        ):
            raise ValueError("Invalid monotonic time")

    def forget(self, path):
        """Discard the local cooldown observation."""

        self._observed.pop(Path(path), None)

    def retain_paths(self, paths):
        """Discard observations for files no longer present."""

        active = {Path(path) for path in paths}

        self._observed = {
            path: observation
            for path, observation in self._observed.items()
            if path in active
        }

    def note_retry(self, path, record_id, now):
        """Start the cooldown after a newly recorded retry."""

        self._validate_time(now)

        self._observed[Path(path)] = (
            record_id,
            now,
        )

    def evaluate(
        self,
        connection,
        path,
        snapshot,
        evidence,
        plan,
        now,
    ):
        """Evaluate the latest matching qualification history."""

        self._validate_time(now)

        path = Path(path)

        if not path.is_absolute() or ".." in path.parts:
            raise ValueError("Invalid qualification path")

        expected = (
            snapshot.device,
            snapshot.inode,
            snapshot.size,
            snapshot.mtime_ns,
            snapshot.ctime_ns,
            evidence.evidence.value,
            evidence.received_bytes,
            evidence.start_event_id,
            evidence.outcome_event_id,
            plan.action.value,
            plan.reason,
            QUALIFICATION_VERSION,
        )

        rows = connection.execute("""
            SELECT id,
                   status,
                   device,
                   inode,
                   size,
                   mtime_ns,
                   ctime_ns,
                   transfer_evidence,
                   received_bytes,
                   start_event_id,
                   outcome_event_id,
                   action,
                   plan_reason,
                   qualification_version
            FROM qualification_results
            WHERE path = ?
            ORDER BY id DESC
            LIMIT ?
        """, (
            str(path),
            self.max_retries,
        )).fetchall()

        if not rows:
            self.forget(path)
            return RetryDecision.ALLOW

        latest = rows[0]

        if tuple(latest[2:]) != expected:
            self.forget(path)
            return RetryDecision.ALLOW

        record_id = latest[0]
        status = latest[1]

        if status == QualificationStatus.REVIEW.value:
            self.forget(path)
            return RetryDecision.REVIEW

        if status != QualificationStatus.RETRY.value:
            self.forget(path)
            return RetryDecision.ALLOW

        # Count consecutive retries for exactly this context.
        retries = 0

        for row in rows:

            if (
                row[1] != QualificationStatus.RETRY.value
                or tuple(row[2:]) != expected
            ):
                break

            retries += 1

        if retries >= self.max_retries:
            self.forget(path)
            return RetryDecision.RETRY_LIMIT

        previous = self._observed.get(path)

        if previous is None:
            self.note_retry(path, record_id, now)
            return RetryDecision.COOLDOWN

        observed_id, observed_at = previous

        if observed_id != record_id or now < observed_at:
            self.note_retry(path, record_id, now)
            return RetryDecision.COOLDOWN

        elapsed = now - observed_at

        if elapsed < self.retry_seconds:
            return RetryDecision.COOLDOWN

        return RetryDecision.ALLOW