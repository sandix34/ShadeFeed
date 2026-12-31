"""Tests for coordinated storage cycles."""

import fcntl
import os
import tempfile
import unittest

from dataclasses import replace
from pathlib import Path
from uuid import uuid4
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

        self.binding = SimpleNamespace(
            source_id=str(uuid4()),
        )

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

        result = self.run_cycle(
            after=previous,
            persist_cursor=False,
        )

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

        result = self.run_cycle(
            after=cursor,
            persist_cursor=False,
        )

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


    def cursor(self, name, timestamp=1000):

        return ArchiveDiscoveryCursor(
            1, timestamp, self.incoming / name
        )

    def scope(self):

        return module.ArchiveDiscoveryScope(
            source_id=self.binding.source_id,
            source_volume_id="incoming",
            destination_volume_id="archive",
            camera_id="umbra",
            incoming_root=self.incoming,
        )

    def persisted_cursor(self):

        return module.load_archive_discovery_cursor(
            self.db, self.scope()
        )

    def seed_cursor(self, cursor):

        module.save_archive_discovery_cursor(
            self.db,
            self.scope(),
            cursor,
            expected_cursor=None,
        )

    def progress(
        self, cursor, state=ArchiveBatchState.FINISHED
    ):

        from wildlife_station.ingestion.file_snapshot import (
            FileSnapshot,
        )

        from wildlife_station.storage.archive_discovery import (
            ArchiveDiscoveryItem,
            DiscoveryItemState,
        )

        from wildlife_station.storage.archive_batch_preparation import (
            ArchiveBatchAttempt,
        )

        from wildlife_station.storage.archive_preparation import (
            ArchivePreparation,
            ArchivePreparationState,
        )

        candidate = ArchiveDiscoveryItem(
            path=cursor.path,
            snapshot=FileSnapshot(
                1, 1, 100,
                cursor.mtime_ns,
                cursor.mtime_ns,
            ),
            state=DiscoveryItemState.NEW,
            reason="Synthetic candidate",
        )

        attempt = ArchiveBatchAttempt(
            candidate=candidate,
            preparation=ArchivePreparation(
                path=cursor.path,
                state=ArchivePreparationState.WAIT,
                reason="Synthetic attempted work",
            ),
        )

        return replace(
            self.batch_report,
            state=state,
            attempts=(attempt,),
            discovery=replace(
                self.batch_report.discovery,
                selected=(candidate,),
                new_count=1,
            ),
            next_cursor=cursor,
        )

    def test_persistent_cursor_created_automatically(self):

        cursor = self.cursor("first.mp4")

        self.preparer.return_value = self.progress(cursor)

        result = self.run_cycle()

        self.assertEqual(result.state, StorageCycleState.FINISHED)

        self.assertEqual(
            result.cursor_write,
            module.DiscoveryCursorWriteStatus.CREATED,
        )

        self.assertEqual(result.next_cursor, cursor)
        self.assertEqual(self.persisted_cursor(), cursor)

    def test_cursor_restored_after_catalog_reopen(self):

        from contextlib import closing

        cursor = self.cursor("first.mp4")

        self.seed_cursor(cursor)

        self.preparer.return_value = replace(
            self.batch_report,
            next_cursor=cursor,
        )

        previous_connection = self.db

        with closing(connect_catalog(self.root / "catalog.db")) as db:

            self.db = db

            try:

                result = self.run_cycle()

            finally:

                self.db = previous_connection

        self.assertEqual(result.restored_cursor, cursor)
        self.assertEqual(result.next_cursor, cursor)

        self.assertEqual(
            self.preparer.call_args.kwargs["after"],
            cursor,
        )

        self.assertIsNone(result.cursor_write)

    def test_persistent_cursor_updated(self):

        first = self.cursor("first.mp4")
        second = self.cursor("second.mp4", 2000)

        self.seed_cursor(first)
        self.preparer.return_value = self.progress(second)

        result = self.run_cycle()

        self.assertEqual(result.restored_cursor, first)
        self.assertEqual(result.next_cursor, second)

        self.assertEqual(
            result.cursor_write,
            module.DiscoveryCursorWriteStatus.UPDATED,
        )

        self.assertEqual(self.persisted_cursor(), second)

    def test_idle_cycle_does_not_create_cursor(self):

        changes = self.db.total_changes

        result = self.run_cycle()

        self.assertIsNone(result.next_cursor)
        self.assertIsNone(result.cursor_write)
        self.assertIsNone(self.persisted_cursor())

        self.assertEqual(self.db.total_changes, changes)

    def test_idle_cycle_preserves_existing_cursor(self):

        cursor = self.cursor("first.mp4")

        self.seed_cursor(cursor)

        self.preparer.return_value = replace(
            self.batch_report,
            next_cursor=cursor,
        )

        changes = self.db.total_changes

        result = self.run_cycle()

        self.assertEqual(result.next_cursor, cursor)
        self.assertIsNone(result.cursor_write)

        self.assertEqual(self.db.total_changes, changes)

    def test_cursor_load_failure_prevents_work(self):

        self.queue.return_value = self.make_queue(pending=1)

        with patch.object(
            module,
            "load_archive_discovery_cursor",
            side_effect=module.ArchiveDiscoveryStoreError(
                "Simulated cursor load failure"
            ),
        ):

            result = self.run_cycle()

        self.assertEqual(result.state, StorageCycleState.STOPPED)
        self.executor.assert_not_called()
        self.preparer.assert_not_called()

    def test_cursor_save_failure_preserves_previous_state(self):

        first = self.cursor("first.mp4")
        second = self.cursor("second.mp4", 2000)

        self.seed_cursor(first)
        self.preparer.return_value = self.progress(second)

        with patch.object(
            module,
            "save_archive_discovery_cursor",
            side_effect=module.ArchiveDiscoveryStoreError(
                "Simulated cursor save failure"
            ),
        ):

            result = self.run_cycle()

        self.assertEqual(result.state, StorageCycleState.STOPPED)
        self.assertEqual(result.next_cursor, first)
        self.assertEqual(self.persisted_cursor(), first)
        self.assertIsNone(result.cursor_write)

    def test_cursor_saved_after_partial_batch(self):

        cursor = self.cursor("first.mp4")

        self.preparer.return_value = self.progress(
            cursor, state=ArchiveBatchState.STOPPED
        )

        result = self.run_cycle()

        self.assertEqual(result.state, StorageCycleState.STOPPED)
        self.assertEqual(self.persisted_cursor(), cursor)

    def test_cursor_cannot_advance_without_attempt(self):

        cursor = self.cursor("first.mp4")

        self.preparer.return_value = replace(
            self.batch_report,
            next_cursor=cursor,
        )

        result = self.run_cycle()

        self.assertEqual(result.state, StorageCycleState.STOPPED)
        self.assertIsNone(self.persisted_cursor())

    def test_inconsistent_progress_rejected(self):

        first = self.cursor("first.mp4")
        second = self.cursor("second.mp4", 2000)

        self.preparer.return_value = replace(
            self.progress(first),
            next_cursor=second,
        )

        result = self.run_cycle()

        self.assertEqual(result.state, StorageCycleState.STOPPED)
        self.assertIsNone(self.persisted_cursor())

    def test_unavailable_volume_prevents_cursor_access(self):

        self.volume.return_value = VolumeReport(
            VolumeState.NOT_MOUNTED,
            "Volume absent",
        )

        with patch.object(
            module, "load_archive_discovery_cursor"
        ) as restore:

            result = self.run_cycle()

        self.assertEqual(
            result.state, StorageCycleState.UNAVAILABLE
        )

        restore.assert_not_called()

    def test_backlog_violation_prevents_cursor_save(self):

        cursor = self.cursor("first.mp4")

        self.preparer.return_value = self.progress(cursor)

        self.queue.side_effect = (
            self.make_queue(),
            self.make_queue(),
            self.make_queue(pending=6),
        )

        result = self.run_cycle()

        self.assertEqual(result.state, StorageCycleState.STOPPED)
        self.assertIsNone(self.persisted_cursor())

    def test_manual_mode_does_not_write_persistent_cursor(self):

        first = self.cursor("first.mp4")
        second = self.cursor("second.mp4", 2000)

        self.preparer.return_value = self.progress(second)

        result = self.run_cycle(
            after=first, persist_cursor=False
        )

        self.assertEqual(result.next_cursor, second)
        self.assertIsNone(self.persisted_cursor())

    def test_explicit_and_persistent_cursor_modes_conflict(self):

        with self.assertRaises(ValueError):

            self.run_cycle(after=self.cursor("first.mp4"))

    def test_cursor_access_uses_shared_catalog_lock(self):

        cursor = self.cursor("first.mp4")

        self.preparer.return_value = self.progress(cursor)

        original_load = module.load_archive_discovery_cursor
        original_save = module.save_archive_discovery_cursor

        def assert_locked():

            fd = os.open(
                self.root, os.O_RDONLY | os.O_DIRECTORY
            )

            try:

                with self.assertRaises(BlockingIOError):

                    fcntl.flock(
                        fd, fcntl.LOCK_EX | fcntl.LOCK_NB
                    )

            finally:

                os.close(fd)

        def restore(*args, **kwargs):

            assert_locked()
            return original_load(*args, **kwargs)

        def save(*args, **kwargs):

            assert_locked()
            return original_save(*args, **kwargs)

        with patch.object(
            module, "load_archive_discovery_cursor",
            side_effect=restore,
        ), patch.object(
            module, "save_archive_discovery_cursor",
            side_effect=save,
        ):

            result = self.run_cycle()

        self.assertEqual(
            result.state, StorageCycleState.FINISHED
        )

        self.assertEqual(self.persisted_cursor(), cursor)


    def make_cleanup_report(self, state=None):

        from wildlife_station.storage.archive_cleanup_scheduler import (
            CleanupCycleAttempt,
            CleanupCycleReport,
            CleanupCycleState,
        )
        from wildlife_station.storage.archive_cleanup_execution import (
            CleanupExecutionResult,
            CleanupExecutionState,
        )

        state = state or CleanupCycleState.FINISHED

        attempt = CleanupCycleAttempt(
            operation_id="cleanup-operation",
            event_id=1,
            execution=CleanupExecutionResult(
                operation_id="cleanup-operation",
                state=CleanupExecutionState.ADVANCED,
                reason="Synthetic cleanup",
            ),
        )

        return CleanupCycleReport(
            state=state,
            reason="Synthetic cleanup cycle",
            queue=None,
            attempts=(
                (attempt,)
                if state == CleanupCycleState.FINISHED
                else ()
            ),
            restored_cursor=None,
            saved_cursor=None,
            duration_seconds=0.1,
        )

    def cleanup_queue(self, pending=0):

        return replace(
            self.make_queue(pending=pending),
            cleanup_pending_count=1,
            complete_count=1,
        )

    def test_cleanup_between_execution_and_preparation(self):

        self.queue.side_effect = (
            self.make_queue(pending=1),
            self.cleanup_queue(),
            self.make_queue(),
            self.make_queue(),
        )

        calls = []

        def execute(*args, **kwargs):
            calls.append("execute")
            return self.execution_report

        def cleanup(*args, **kwargs):
            calls.append("cleanup")
            with kwargs["catalog_context"] as verify:
                verify()
                fd = os.open(
                    self.root, os.O_RDONLY | os.O_DIRECTORY
                )
                try:
                    with self.assertRaises(BlockingIOError):
                        fcntl.flock(
                            fd, fcntl.LOCK_EX | fcntl.LOCK_NB
                        )
                finally:
                    os.close(fd)
            return self.make_cleanup_report()

        def prepare(*args, **kwargs):
            calls.append("prepare")
            return self.batch_report

        self.executor.side_effect = execute
        self.preparer.side_effect = prepare

        with patch.object(
            module, "_run_cleanup_cycle", side_effect=cleanup
        ) as cleaner:

            result = self.run_cycle()

        self.assertEqual(
            calls, ["execute", "cleanup", "prepare"]
        )
        self.assertEqual(result.cleanup_attempted_count, 1)
        self.assertEqual(
            result.queue_after_cleanup.cleanup_pending_count, 0
        )
        self.assertEqual(
            cleaner.call_args.kwargs["max_operations"], 5
        )
        self.assertEqual(
            cleaner.call_args.kwargs["max_duration_seconds"], 10
        )

    def test_cleanup_only_cycle_is_not_idle(self):

        self.queue.return_value = self.cleanup_queue()

        with patch.object(
            module, "_run_cleanup_cycle",
            return_value=self.make_cleanup_report(),
        ):

            result = self.run_cycle()

        self.assertEqual(result.state, StorageCycleState.FINISHED)
        self.assertEqual(result.cleanup_attempted_count, 1)
        self.executor.assert_not_called()

    def test_cleanup_failures_stop_preparation(self):

        self.queue.return_value = self.cleanup_queue()

        for state in (
            module.CleanupCycleState.STOPPED,
            module.CleanupCycleState.BUSY,
            module.CleanupCycleState.UNAVAILABLE,
        ):

            with self.subTest(state=state), patch.object(
                module, "_run_cleanup_cycle",
                return_value=self.make_cleanup_report(state),
            ):

                result = self.run_cycle()

                self.assertEqual(result.state.value, state.value)
                self.assertIsNone(result.queue_after)

        self.preparer.assert_not_called()

    def test_cleanup_uses_remaining_global_budget(self):

        elapsed = [0]
        self.queue.return_value = self.cleanup_queue(pending=1)

        def execute(*args, **kwargs):
            elapsed[0] = 7
            return self.execution_report

        def cleanup(*args, **kwargs):
            elapsed[0] = 10
            return self.make_cleanup_report()

        self.executor.side_effect = execute

        with patch.object(
            module, "_run_cleanup_cycle", side_effect=cleanup
        ) as cleaner:

            result = self.run_cycle(
                policy=StorageCyclePolicy(max_duration_seconds=10),
                monotonic=lambda: elapsed[0],
            )

        self.assertEqual(
            cleaner.call_args.kwargs["max_duration_seconds"], 3
        )
        self.assertEqual(result.state, StorageCycleState.FINISHED)
        self.preparer.assert_not_called()

    def test_volume_change_after_cleanup_stops_preparation(self):

        self.queue.return_value = self.cleanup_queue()

        self.volume.side_effect = (
            self.volume_report,
            self.volume_report,
            replace(self.volume_report, mount=object()),
        )

        with patch.object(
            module, "_run_cleanup_cycle",
            return_value=self.make_cleanup_report(),
        ):

            result = self.run_cycle()

        self.assertEqual(
            result.state, StorageCycleState.UNAVAILABLE
        )
        self.preparer.assert_not_called()

    def test_cleanup_clock_uncertainty_stops_preparation(self):

        self.queue.side_effect = (
            self.cleanup_queue(),
            self.cleanup_queue(),
            self.make_queue(uncertain=1),
        )

        with patch.object(
            module, "_run_cleanup_cycle",
            return_value=self.make_cleanup_report(),
        ):

            result = self.run_cycle()

        self.assertEqual(result.state, StorageCycleState.WAIT)
        self.preparer.assert_not_called()

    def test_no_cleanup_work_skips_scheduler(self):

        with patch.object(
            module, "_run_cleanup_cycle"
        ) as cleaner:

            result = self.run_cycle()

        cleaner.assert_not_called()
        self.assertEqual(result.cleanup_attempted_count, 0)
        self.assertEqual(result.state, StorageCycleState.IDLE)

    def test_invalid_cleanup_policy_rejected(self):

        for field, values in (
            ("max_cleanup_operations", (0, 101, True)),
            ("max_cleanup_seconds", (0, 3601, True)),
        ):

            for value in values:

                with self.subTest(field=field, value=value):
                    with self.assertRaises(ValueError):
                        StorageCyclePolicy(**{field: value})


if __name__ == "__main__":
    unittest.main()
