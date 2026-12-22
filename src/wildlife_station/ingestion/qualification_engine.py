"""Coordinate bounded media qualification cycles."""

import math
import time

from collections import Counter
from pathlib import Path

from .file_resolver import (
    DEFAULT_INCOMING_ROOT,
    DEFAULT_FTP_DIRECTORY,
    is_video_candidate,
)

from .file_snapshot import (
    inspect_file,
    FileChangedError,
)

from .file_stability import (
    FileStabilityTracker,
    StabilityStatus,
)

from .file_size_check import compare_received_size

from .transfer_evidence import (
    DEFAULT_FTP_USERNAME,
    build_transfer_evidence_index,
)

from .qualification_policy import (
    TransferEvidence,
    QualificationAction,
    plan_qualification,
)

from .qualification_runner import (
    QualificationStatus,
    run_qualification,
)

from .qualification_store import (
    initialize_qualification_store,
    record_qualification,
)

from .qualification_cache import (
    find_reusable_qualification,
)

from .qualification_retry import (
    QualificationRetryGate,
    RetryDecision,
)

from .qualification_recovery import (
    is_recovery_candidate,
    find_recovered_qualification,
)


class QualificationEngine:
    """Process stable media without unbounded decoding work."""

    def __init__(
        self,
        connection,
        incoming_root=DEFAULT_INCOMING_ROOT,
        ftp_directory=DEFAULT_FTP_DIRECTORY,
        ftp_username=DEFAULT_FTP_USERNAME,
        max_jobs=4,
        max_deep_decodes=1,
        stability_seconds=15.0,
        max_observation_gap=60.0,
        retry_seconds=60.0,
        clock=None,
        max_retries=3,
    ):
        self.connection = connection
        self.root = Path(incoming_root)

        if (
            not self.root.is_absolute()
            or ".." in self.root.parts
        ):
            raise ValueError("Invalid incoming directory")

        for value in (max_jobs, max_deep_decodes):
            if type(value) is not int or value <= 0:
                raise ValueError("Invalid qualification budget")

        if max_deep_decodes > max_jobs:
            raise ValueError("Invalid decoding budget")

        if (
            isinstance(retry_seconds, bool)
            or not isinstance(retry_seconds, (int, float))
            or not math.isfinite(retry_seconds)
            or retry_seconds <= 0
        ):
            raise ValueError("Invalid retry interval")

        self.ftp_directory = ftp_directory
        self.ftp_username = ftp_username
        self.max_jobs = max_jobs
        self.max_deep_decodes = max_deep_decodes
        self.retry_seconds = retry_seconds

        self.clock = (
            time.monotonic if clock is None else clock
        )

        self.tracker = FileStabilityTracker(
            stability_seconds=stability_seconds,
            max_observation_gap=max_observation_gap,
        )

        self.retry_gate = QualificationRetryGate(
            retry_seconds=retry_seconds,
            max_retries=max_retries,
        )

        self._deferred = {}
        self._last_processed = None
        self._recovery_mode = None

        initialize_qualification_store(
            self.connection
        )

    def _ordered_paths(self, paths):
        """Rotate processing order to avoid file starvation."""

        ordered = sorted(paths)

        if self._last_processed is None:
            return ordered

        return (
            [
                path for path in ordered
                if path > self._last_processed
            ]
            +
            [
                path for path in ordered
                if path <= self._last_processed
            ]
        )

    def run_cycle(
        self,
        *,
        logs_ready,
        stop_event=None,
        recovery_only=False,
        offline_confirmed=False,
    ):
        """Run one bounded qualification cycle."""

        if type(recovery_only) is not bool:
            raise ValueError('Invalid recovery mode')

        if recovery_only and offline_confirmed is not True:
            raise ValueError('Offline recovery requires explicit confirmation')

        if (
            self._recovery_mode is not None
            and self._recovery_mode != recovery_only
        ):
            self.tracker.reset()

        self._recovery_mode = recovery_only

        report = Counter({
            "inspected": 0,
            "inspection_errors": 0,
            "stable": 0,
            "waiting": 0,
            "unconfirmed": 0,
            "recovery_skipped": 0,
            "cache_hits": 0,
            "deferred": 0,
            "retry_cooldown": 0,
            "review_hold": 0,
            "retry_limit": 0,
            "budget_skipped": 0,
            "qualified": 0,
            "deep_decodes": 0,
            "blocked": 0,
        })

        if stop_event is not None and stop_event.is_set():
            return dict(report)

        # The caller must confirm that log scanning succeeded.
        if logs_ready is not True:
            self.tracker.reset()
            report["blocked"] = 1
            return dict(report)

        index = build_transfer_evidence_index(
            self.connection,
            incoming_root=self.root,
            ftp_directory=self.ftp_directory,
            ftp_username=self.ftp_username,
        )

        if not index.caught_up:
            self.tracker.reset()
            report["blocked"] = 1
            return dict(report)

        snapshots = {}

        try:
            paths = list(self.root.iterdir())

        except OSError:
            self.tracker.reset()
            report["inspection_errors"] += 1
            report["blocked"] = 1
            return dict(report)

        for path in paths:

            if not is_video_candidate(path):
                continue

            try:
                snapshots[path] = inspect_file(path)

            except (
                OSError,
                FileChangedError,
                ValueError,
            ):
                report["inspection_errors"] += 1

        report["inspected"] = len(snapshots)

        observations = self.tracker.observe(
            snapshots,
            now=self.clock(),
        )

        self.retry_gate.retain_paths(snapshots)

        self._deferred = {
            path: entry
            for path, entry in self._deferred.items()
            if path in snapshots
        }

        for path in self._ordered_paths(observations):

            if (
                stop_event is not None
                and stop_event.is_set()
            ):
                break

            observation = observations[path]
            snapshot = observation.snapshot

            if observation.status != StabilityStatus.STABLE:
                report["waiting"] += 1
                continue

            report["stable"] += 1

            evidence = index.lookup(path)

            if evidence.evidence == TransferEvidence.IN_PROGRESS:
                report["waiting"] += 1
                continue

            if recovery_only:
                if not is_recovery_candidate(evidence):
                    if evidence.evidence in (
                        TransferEvidence.SUCCESS,
                        TransferEvidence.FAILED,
                    ):
                        report['recovery_skipped'] += 1
                    else:
                        report['unconfirmed'] += 1
                    continue

            elif evidence.evidence not in (
                TransferEvidence.SUCCESS,
                TransferEvidence.FAILED,
            ):
                report['unconfirmed'] += 1
                continue

            size = compare_received_size(
                snapshot,
                evidence.received_bytes,
            )

            plan = plan_qualification(
                evidence.evidence,
                snapshot,
                size.status,
                ready_for_inspection=True,
            )

            if plan.action not in (
                QualificationAction.PROBE,
                QualificationAction.PROBE_AND_DECODE,
            ):
                report["waiting"] += 1
                continue

            if recovery_only:
                cached = find_recovered_qualification(
                    self.connection,
                    path,
                    snapshot,
                    evidence,
                    plan,
                )
            else:
                cached = find_reusable_qualification(
                    self.connection,
                    path,
                    snapshot,
                    evidence.evidence,
                    evidence.received_bytes,
                    plan,
                    start_event_id=evidence.start_event_id,
                    outcome_event_id=evidence.outcome_event_id,
                )

            if cached is not None:
                report["cache_hits"] += 1
                self._deferred.pop(path, None)
                self.retry_gate.forget(path)
                continue

            decision = self.retry_gate.evaluate(
                self.connection,
                path,
                snapshot,
                evidence,
                plan,
                now=self.clock(),
            )

            if decision != RetryDecision.ALLOW:
                report["deferred"] += 1

                counter = {
                    RetryDecision.COOLDOWN: "retry_cooldown",
                    RetryDecision.REVIEW: "review_hold",
                    RetryDecision.RETRY_LIMIT: "retry_limit",
                }[decision]

                report[counter] += 1
                continue

            context = (
                snapshot,
                evidence,
                plan,
            )

            previous = self._deferred.get(path)

            if previous is not None:
                saved_context, retry_at = previous

                if (
                    saved_context == context
                    and self.clock() < retry_at
                ):
                    report["deferred"] += 1
                    continue

                self._deferred.pop(path, None)

            deep = (
                plan.action
                == QualificationAction.PROBE_AND_DECODE
            )

            if (
                report["qualified"] >= self.max_jobs
                or (
                    deep
                    and report["deep_decodes"]
                    >= self.max_deep_decodes
                )
            ):
                report["budget_skipped"] += 1
                continue

            self._last_processed = path

            result = run_qualification(
                path,
                plan,
                snapshot,
            )

            record_id = record_qualification(
                self.connection,
                path,
                snapshot,
                evidence.evidence,
                evidence.received_bytes,
                plan,
                result,
                start_event_id=evidence.start_event_id,
                outcome_event_id=evidence.outcome_event_id,
            )

            report["qualified"] += 1
            report[result.status.value] += 1

            if deep:
                report["deep_decodes"] += 1

            if result.status == QualificationStatus.RETRY:
                self.retry_gate.note_retry(
                    path,
                    record_id,
                    now=self.clock(),
                )

            elif result.status == QualificationStatus.REVIEW:
                self.retry_gate.forget(path)

            else:
                # Avoid repeating non-cacheable results
                # within the current process.
                self._deferred[path] = (
                    context,
                    math.inf,
                )

        return dict(report)