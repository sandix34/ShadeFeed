"""Tests for coordinated storage cycles."""

import fcntl
import os
import tempfile
import unittest

from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from wildlife_station.storage import storage_orchestrator as module

from wildlife_station.storage.storage_orchestrator import (
    StorageCyclePolicy,
    StorageCycleState,
    run_storage_cycle,
)

from wildlife_station.storage.archive_batch_preparation import (
    ArchiveBatchReport,
    ArchiveBatchState,
)

from wildlife_station.storage.archive_discovery import (
    ArchiveDiscoveryCursor,
    ArchiveDiscoveryReport,
    DiscoveryState,
)

from wildlife_station.storage.archive_queue import (
    ArchiveQueueItem,
    ArchiveQueueReport,
    ArchiveQueueState,
)

from wildlife_station.storage.archive_scheduler import (
    ArchiveCycleReport,
    ArchiveCycleState,
)

from wildlife_station.storage.archive_journal import ArchiveState

from wildlife_station.storage.catalog_store import (
    connect_catalog,
    initialize_catalog,
)

from wildlife_station.storage.catalog_registration import (
    register_volume,
)

from wildlife_station.storage.volume_guard import (
    VolumeReport,
    VolumeSpec,
    VolumeState,
)


class StorageOrchestratorTests(unittest.TestCase):

    def setUp(self):

        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)

        self.root = Path(temporary.name)

        self.incoming = self.root / "incoming"
        self.incoming.mkdir()

        self.destination = self.root / "archive"
        self.destination.mkdir()

        self.db = connect_catalog(self.root / "catalog.db")
        self.addCleanup(self.db.close)

        initialize_catalog(self.db)

        register_volume(
            self.db,
            "incoming",
            "Incoming",
            "source-uuid",
        )

        register_volume(
            self.db,
            "archive",
            "Archive",
            "archive-uuid",
        )

        self.binding = object()

        self.spec = VolumeSpec(
            self.destination,
            "archive-uuid",
        )

        self.volume_report = VolumeReport(
            state=VolumeState.READY,
            reason="Synthetic ready volume",
            mount=object(),
            identity=object(),
            capacity=SimpleNamespace(read_only=False),
        )

        self.batch_report = ArchiveBatchReport(
            state=ArchiveBatchState.IDLE,
            reason="No candidates",
            discovery=ArchiveDiscoveryReport(
                state=DiscoveryState.READY,
                reason="Synthetic discovery",
            ),
            attempts=(),
            duration_seconds=0.1,
        )

        self.execution_report = ArchiveCycleReport(
            state=ArchiveCycleState.FINISHED,
            reason="Synthetic archive execution",
            queue=None,
            attempts=(),
            skipped_count=0,
            duration_seconds=0.1,
        )

        self.volume = self.start_patch(
            "inspect_volume",
            return_value=self.volume_report,
        )

        self.queue = self.start_patch(
            "read_archive_queue",
            return_value=self.make_queue(),
        )

        self.executor = self.start_patch(
            "_run_archive_cycle",
            return_value=self.execution_report,
        )

        self.preparer = self.start_patch(
            "prepare_archive_batch",
            return_value=self.batch_report,
        )

    def start_patch(self, name, **kwargs):

        patcher = patch.object(module, name, **kwargs)

        worker = patcher.start()
        self.addCleanup(patcher.stop)

        return worker

    def make_queue(
        self,
        pending=0,
        deferred=0,
        uncertain=0,
        review=0,
    ):

        items = ()

        if pending > deferred:

            items = (
                ArchiveQueueItem(
                    operation_id="synthetic-operation",
                    event_id=1,
                    recording_id="synthetic-recording",
                    source_location_id=1,
                    journal_state=ArchiveState.PLANNED,
                    queue_state=ArchiveQueueState.QUEUED,
                    reason="Pending archive",
                ),
            )

        return ArchiveQueueReport(
            destination_volume_id="archive",
            pending=items,
            review=(),
            pending_count=pending,
            review_count=review,
            complete_count=0,
            deferred_count=deferred,
            clock_uncertain_count=uncertain,
        )

    def run_cycle(self, **overrides):

        options = {
            "source_volume_id": "incoming",
            "destination_volume_id": "archive",
            "camera_id": "umbra",
            "incoming_root": self.incoming,
            "clock": lambda: 1000,
        }

        options.update(overrides)

        return run_storage_cycle(
            self.db,
            self.binding,
            self.spec,
            **options,
        )

    def test_idle_cycle(self):

        result = self.run_cycle()

        self.assertEqual(result.state, StorageCycleState.IDLE)

        self.executor.assert_not_called()
        self.preparer.assert_called_once()

    def test_execution_precedes_preparation(self):

        self.queue.return_value = self.make_queue(pending=1)

        calls = []

        def execute(*args, **kwargs):

            calls.append("execute")
            return self.execution_report

        def prepare(*args, **kwargs):

            calls.append("prepare")
            return self.batch_report

        self.executor.side_effect = execute
        self.preparer.side_effect = prepare

        self.run_cycle()

        self.assertEqual(calls, ["execute", "prepare"])

    def test_backlog_recalculated_after_execution(self):

        self.queue.side_effect = (
            self.make_queue(pending=4),
            self.make_queue(pending=2),
            self.make_queue(pending=2),
        )

        result = self.run_cycle(
            policy=StorageCyclePolicy(
                max_pending_operations=4,
            )
        )

        self.assertEqual(result.new_reservation_limit, 2)

        self.assertEqual(
            self.preparer.call_args.kwargs[
                "max_new_operations"
            ],
            2,
        )

    def test_full_queue_allows_refresh_only(self):

        self.queue.return_value = self.make_queue(pending=20)

        result = self.run_cycle()

        self.assertEqual(result.new_reservation_limit, 0)
        self.preparer.assert_called_once()

    def test_overfull_queue_prevents_new_reservations(self):

        self.queue.return_value = self.make_queue(pending=25)

        result = self.run_cycle()

        self.assertEqual(result.new_reservation_limit, 0)

    def test_deferred_operations_count_towards_backlog(self):

        self.queue.return_value = self.make_queue(
            pending=19,
            deferred=19,
        )

        result = self.run_cycle()

        self.executor.assert_not_called()

        self.assertEqual(result.new_reservation_limit, 1)

    def test_review_operations_do_not_consume_pending_slots(self):

        self.queue.return_value = self.make_queue(
            review=20,
        )

        result = self.run_cycle()

        self.assertEqual(result.new_reservation_limit, 5)

    def test_warning_capacity_prevents_new_reservations(self):

        self.volume.return_value = replace(
            self.volume_report,
            state=VolumeState.WARNING,
        )

        result = self.run_cycle()

        self.assertEqual(result.new_reservation_limit, 0)
        self.preparer.assert_called_once()

    def test_warning_capacity_still_allows_execution(self):

        self.volume.return_value = replace(
            self.volume_report,
            state=VolumeState.WARNING,
        )

        self.queue.return_value = self.make_queue(pending=1)

        self.run_cycle()

        self.executor.assert_called_once()

    def test_unusable_volume_states(self):

        for state in (
            VolumeState.NOT_MOUNTED,
            VolumeState.WRONG_DEVICE,
            VolumeState.SYSTEM_DISK,
            VolumeState.CRITICAL,
            VolumeState.READ_ONLY,
            VolumeState.UNAVAILABLE,
        ):

            with self.subTest(state=state):

                self.volume.return_value = VolumeReport(
                    state=state,
                    reason="Synthetic unavailable volume",
                )

                result = self.run_cycle()

                self.assertEqual(
                    result.state,
                    StorageCycleState.UNAVAILABLE,
                )

        self.executor.assert_not_called()
        self.preparer.assert_not_called()

    def test_incomplete_volume_report_rejected(self):

        self.volume.return_value = replace(
            self.volume_report,
            mount=None,
        )

        result = self.run_cycle()

        self.assertEqual(
            result.state,
            StorageCycleState.UNAVAILABLE,
        )

    def test_read_only_capacity_rejected(self):

        self.volume.return_value = replace(
            self.volume_report,
            capacity=SimpleNamespace(read_only=True),
        )

        result = self.run_cycle()

        self.assertEqual(
            result.state,
            StorageCycleState.UNAVAILABLE,
        )

        self.preparer.assert_not_called()

    def test_destination_identity_mismatch(self):

        self.spec = VolumeSpec(
            self.destination,
            "wrong-uuid",
        )

        result = self.run_cycle()

        self.assertEqual(result.state, StorageCycleState.REVIEW)

        self.volume.assert_not_called()
        self.preparer.assert_not_called()

    def test_missing_source_volume_requires_review(self):

        result = self.run_cycle(
            source_volume_id="unknown",
        )

        self.assertEqual(result.state, StorageCycleState.REVIEW)

        self.preparer.assert_not_called()

    def test_volume_disappears_before_preparation(self):

        self.volume.side_effect = (
            self.volume_report,
            VolumeReport(
                state=VolumeState.NOT_MOUNTED,
                reason="Volume disconnected",
            ),
        )

        result = self.run_cycle()

        self.assertEqual(
            result.state,
            StorageCycleState.UNAVAILABLE,
        )

        self.preparer.assert_not_called()

    def test_mount_identity_changes_before_preparation(self):

        self.volume.side_effect = (
            self.volume_report,
            replace(self.volume_report, mount=object()),
        )

        result = self.run_cycle()

        self.assertEqual(
            result.state,
            StorageCycleState.UNAVAILABLE,
        )

        self.preparer.assert_not_called()

    def test_unavailable_execution_prevents_preparation(self):

        self.queue.return_value = self.make_queue(pending=1)

        self.executor.return_value = replace(
            self.execution_report,
            state=ArchiveCycleState.UNAVAILABLE,
        )

        result = self.run_cycle()

        self.assertEqual(
            result.state,
            StorageCycleState.UNAVAILABLE,
        )

        self.assertIsNone(result.queue_after)

        self.preparer.assert_not_called()

    def test_stopped_execution_prevents_preparation(self):

        self.queue.return_value = self.make_queue(pending=1)

        self.executor.return_value = replace(
            self.execution_report,
            state=ArchiveCycleState.STOPPED,
        )

        result = self.run_cycle()

        self.assertEqual(
            result.state,
            StorageCycleState.STOPPED,
        )

        self.preparer.assert_not_called()

    def test_clock_uncertainty_prevents_work(self):

        self.queue.return_value = self.make_queue(
            pending=1,
            deferred=1,
            uncertain=1,
        )

        result = self.run_cycle()

        self.assertEqual(result.state, StorageCycleState.WAIT)

        self.executor.assert_not_called()
        self.preparer.assert_not_called()

    def test_backward_clock_detected(self):

        values = iter((1000, 999))

        result = self.run_cycle(
            clock=lambda: next(values),
        )

        self.assertEqual(
            result.state,
            StorageCycleState.STOPPED,
        )

        self.preparer.assert_not_called()

    def test_existing_catalog_lock_prevents_cycle(self):

        fd = os.open(
            self.root,
            os.O_RDONLY | os.O_DIRECTORY,
        )

        try:

            fcntl.flock(
                fd,
                fcntl.LOCK_EX | fcntl.LOCK_NB,
            )

            result = self.run_cycle()

            self.assertEqual(
                result.state,
                StorageCycleState.BUSY,
            )

            self.volume.assert_not_called()

        finally:
            os.close(fd)

    def test_catalog_lock_held_during_both_phases(self):

        self.queue.return_value = self.make_queue(pending=1)

        def assert_locked():

            fd = os.open(
                self.root,
                os.O_RDONLY | os.O_DIRECTORY,
            )

            try:

                with self.assertRaises(BlockingIOError):

                    fcntl.flock(
                        fd,
                        fcntl.LOCK_EX | fcntl.LOCK_NB,
                    )

            finally:
                os.close(fd)

        def execute(*args, **kwargs):

            assert_locked()

            with kwargs["catalog_context"] as verify:

                verify()

            return self.execution_report

        def prepare(*args, **kwargs):

            assert_locked()

            return self.batch_report

        self.executor.side_effect = execute
        self.preparer.side_effect = prepare

        self.run_cycle()

        self.executor.assert_called_once()
        self.preparer.assert_called_once()

    def test_catalog_lock_released_after_cycle(self):

        self.run_cycle()

        fd = os.open(
            self.root,
            os.O_RDONLY | os.O_DIRECTORY,
        )

        try:

            fcntl.flock(
                fd,
                fcntl.LOCK_EX | fcntl.LOCK_NB,
            )

        finally:
            os.close(fd)

    def test_cursor_propagation(self):

        previous = ArchiveDiscoveryCursor(
            1, 1000, self.incoming / "first.mp4"
        )

        following = ArchiveDiscoveryCursor(
            1, 2000, self.incoming / "second.mp4"
        )

        self.preparer.return_value = replace(
            self.batch_report,
            next_cursor=following,
        )

        result = self.run_cycle(after=previous)

        self.assertEqual(
            self.preparer.call_args.kwargs["after"],
            previous,
        )

        self.assertEqual(result.next_cursor, following)

    def test_unavailable_volume_preserves_cursor(self):

        cursor = ArchiveDiscoveryCursor(
            1, 1000, self.incoming / "first.mp4"
        )

        self.volume.return_value = VolumeReport(
            VolumeState.NOT_MOUNTED,
            "Volume absent",
        )

        result = self.run_cycle(after=cursor)

        self.assertEqual(result.next_cursor, cursor)

    def test_time_budget_prevents_execution(self):

        self.queue.return_value = self.make_queue(pending=1)

        values = iter((0, 31, 31))

        result = self.run_cycle(
            monotonic=lambda: next(values),
        )

        self.assertEqual(
            result.state,
            StorageCycleState.FINISHED,
        )

        self.executor.assert_not_called()
        self.preparer.assert_not_called()

    def test_execution_can_consume_total_cycle_budget(self):

        self.queue.return_value = self.make_queue(pending=1)

        elapsed = [0]

        def execute(*args, **kwargs):

            elapsed[0] = 31

            return self.execution_report

        self.executor.side_effect = execute

        result = self.run_cycle(
            monotonic=lambda: elapsed[0],
        )

        self.assertEqual(
            result.state,
            StorageCycleState.FINISHED,
        )

        self.preparer.assert_not_called()

    def test_remaining_budget_limits_preparation(self):

        self.queue.return_value = self.make_queue(pending=1)

        elapsed = [0]

        def execute(*args, **kwargs):

            elapsed[0] = 7

            return self.execution_report

        self.executor.side_effect = execute

        self.run_cycle(
            policy=StorageCyclePolicy(
                max_duration_seconds=10,
            ),
            monotonic=lambda: elapsed[0],
        )

        self.assertEqual(
            self.executor.call_args.kwargs[
                "max_duration_seconds"
            ],
            10,
        )

        self.assertEqual(
            self.preparer.call_args.kwargs[
                "max_duration_seconds"
            ],
            3,
        )

    def test_unexpected_backlog_expansion_stops_cycle(self):

        self.queue.side_effect = (
            self.make_queue(),
            self.make_queue(),
            self.make_queue(pending=6),
        )

        result = self.run_cycle()

        self.assertEqual(
            result.state,
            StorageCycleState.STOPPED,
        )

    def test_preparation_outcomes_propagated(self):

        for state in (
            ArchiveBatchState.WAIT,
            ArchiveBatchState.REVIEW,
            ArchiveBatchState.STOPPED,
        ):

            with self.subTest(state=state):

                self.preparer.return_value = replace(
                    self.batch_report,
                    state=state,
                )

                result = self.run_cycle()

                self.assertEqual(
                    result.state.value,
                    state.value,
                )

    def test_invalid_policy_limits_rejected(self):

        for value in (0, -1, True, 10001):

            with self.subTest(value=value):

                with self.assertRaises(ValueError):

                    StorageCyclePolicy(
                        max_pending_operations=value,
                    )

    def test_read_only_catalog_rejected(self):

        self.db.execute("PRAGMA query_only = ON")

        with self.assertRaises(ValueError):

            self.run_cycle()

        self.volume.assert_not_called()

    def test_catalog_integrity_preserved(self):

        self.run_cycle()

        self.assertEqual(
            self.db.execute(
                "PRAGMA integrity_check"
            ).fetchone()[0],
            "ok",
        )

        self.assertEqual(
            self.db.execute(
                "PRAGMA foreign_key_check"
            ).fetchall(),
            [],
        )

        self.assertFalse(self.db.in_transaction)


if __name__ == "__main__":
    unittest.main()
