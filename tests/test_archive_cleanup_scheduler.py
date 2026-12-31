"""Tests for bounded archive cleanup scheduling."""

import tempfile
import unittest

from contextlib import closing, nullcontext
from pathlib import Path
from unittest.mock import Mock, patch
from uuid import uuid4

from wildlife_station.ingestion.file_snapshot import FileSnapshot
from wildlife_station.storage.catalog_store import (
    connect_catalog, initialize_catalog,
)
from wildlife_station.storage.catalog_registration import (
    register_volume, register_recording,
)
from wildlife_station.storage.content_identity import ContentIdentity
from wildlife_station.storage.archive_journal import (
    plan_archive, record_review,
)
from wildlife_station.storage.archive_cleanup_execution import (
    CleanupExecutionResult, CleanupExecutionState,
)
from wildlife_station.storage.archive_cleanup_cursor_store import (
    CleanupCursorStoreError, load_cleanup_cursor,
)
from wildlife_station.storage.archive_cleanup_scheduler import (
    CleanupCycleState, run_cleanup_cycle,
)
from wildlife_station.storage.volume_guard import VolumeSpec
from wildlife_station.storage import archive_cleanup_scheduler as module


class CleanupSchedulerTests(unittest.TestCase):

    def setUp(self):

        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        base = Path(temporary.name)

        self.root = base / "archive"
        self.root.mkdir(mode=0o700)

        self.path = base / "catalog.db"
        self.db = connect_catalog(self.path)
        self.addCleanup(self.db.close)

        initialize_catalog(self.db)

        for volume in ("incoming", "archive", "backup"):
            register_volume(
                self.db, volume, volume, f"{volume}-uuid"
            )

        self.spec = VolumeSpec(self.root, "archive-uuid")
        self.counter = 0
        self.handle = Mock()

        patcher = patch.object(
            module,
            "open_verified_volume",
            side_effect=lambda spec: nullcontext(self.handle),
        )

        self.open_volume = patcher.start()
        self.addCleanup(patcher.stop)

        patcher = patch.object(
            module,
            "execute_archive_cleanup_step",
            side_effect=self.execute_step,
        )

        self.executor = patcher.start()
        self.addCleanup(patcher.stop)

    def execute_step(self, connection, handle, operation_id):

        return CleanupExecutionResult(
            operation_id=operation_id,
            state=CleanupExecutionState.ADVANCED,
            reason="Simulated transition",
        )

    def run_cycle(self, **overrides):

        options = {
            "destination_volume_id": "archive",
            "max_operations": 2,
            "clock": lambda: 2000,
        }

        options.update(overrides)

        return run_cleanup_cycle(
            self.db, self.spec, **options
        )

    def cursor(self):

        return load_cleanup_cursor(self.db, "archive")

    def create_archive(self, destination="archive", registered=True):

        self.counter += 1
        number = self.counter
        digest = f"{number:064x}"
        filename = f"recording-{number}.mp4"

        registration = register_recording(
            self.db,
            volume_id="incoming",
            camera_id="umbra",
            relative_path=filename,
            identity=ContentIdentity(
                sha256=digest,
                snapshot=FileSnapshot(
                    1, number, 100, 1000, 1000
                ),
            ),
        )

        record = plan_archive(
            self.db,
            operation_id=str(uuid4()),
            recording_id=registration.recording_id,
            destination_volume_id=destination,
            destination_filename=filename,
        )

        operation_id = record.plan.operation_id

        with self.db:

            event = self.db.execute(
                """
                INSERT INTO archive_events (
                    operation_id, state, reason,
                    verified_sha256, device, inode,
                    size_bytes, mtime_ns, ctime_ns
                )
                VALUES (?, 'PUBLISHED', 'Test publication',
                        ?, 2, ?, 100, 2000, 3000)
                """,
                (operation_id, digest, number + 10),
            )

            location_id = None

            if registered:

                location = self.db.execute(
                    """
                    INSERT INTO recording_locations (
                        recording_id, volume_id, relative_path,
                        device, inode, size_bytes, mtime_ns, ctime_ns
                    )
                    VALUES (?, ?, ?, 2, ?, 100, 2000, 3000)
                    """,
                    (
                        registration.recording_id,
                        destination,
                        filename,
                        number + 10,
                    ),
                )

                location_id = location.lastrowid

        return operation_id, event.lastrowid, location_id

    def test_idle_without_pending_cleanup(self):

        result = self.run_cycle()

        self.assertEqual(result.state, CleanupCycleState.IDLE)
        self.assertEqual(result.attempted_count, 0)
        self.open_volume.assert_not_called()

    def test_bounded_execution(self):

        records = [self.create_archive() for _ in range(5)]

        result = self.run_cycle()

        self.assertEqual(result.state, CleanupCycleState.FINISHED)
        self.assertEqual(result.attempted_count, 2)
        self.assertEqual(result.persisted_count, 2)
        self.assertEqual(self.cursor().last_event_id, records[1][1])

    def test_selection_rotates_and_wraps(self):

        records = [self.create_archive() for _ in range(5)]

        first = self.run_cycle()
        second = self.run_cycle()
        third = self.run_cycle()

        self.assertEqual(
            [a.event_id for a in first.attempts],
            [records[i][1] for i in (0, 1)],
        )
        self.assertEqual(
            [a.event_id for a in second.attempts],
            [records[i][1] for i in (2, 3)],
        )
        self.assertEqual(
            [a.event_id for a in third.attempts],
            [records[i][1] for i in (4, 0)],
        )

    def test_cursor_restored_after_reopening(self):

        records = [self.create_archive() for _ in range(4)]

        first = self.run_cycle()

        with closing(connect_catalog(self.path)) as db:

            second = run_cleanup_cycle(
                db, self.spec,
                destination_volume_id="archive",
                max_operations=2,
                clock=lambda: 2000,
            )

        self.assertEqual(second.restored_cursor, first.saved_cursor)
        self.assertEqual(second.attempts[0].event_id, records[2][1])

    def test_unregistered_archive_excluded(self):

        self.create_archive(registered=False)

        self.assertEqual(self.run_cycle().state, CleanupCycleState.IDLE)

    def test_completed_cleanup_excluded(self):

        operation, event, location = self.create_archive()

        with self.db:

            self.db.execute(
                "UPDATE recording_locations SET ctime_ns = 4000 "
                "WHERE location_id = ?",
                (location,),
            )

            self.db.execute(
                """
                INSERT INTO archive_cleanup_state (
                    operation_id, publication_event_id, location_id,
                    state, final_ctime_ns, completed_at
                )
                VALUES (?, ?, ?, 'COMPLETE', 4000,
                        '2026-12-31T12:00:00Z')
                """,
                (operation, event, location),
            )

        self.assertEqual(self.run_cycle().state, CleanupCycleState.IDLE)

    def test_destination_isolation(self):

        self.create_archive(destination="backup")

        self.assertEqual(self.run_cycle().state, CleanupCycleState.IDLE)

    def test_wait_and_review_do_not_block_rotation(self):

        records = [self.create_archive() for _ in range(3)]

        def execute(connection, handle, operation_id):

            state = (
                CleanupExecutionState.WAIT
                if operation_id == records[0][0]
                else CleanupExecutionState.REVIEW
            )

            return CleanupExecutionResult(operation_id, state, "Test")

        self.executor.side_effect = execute

        first = self.run_cycle()
        second = self.run_cycle(max_operations=1)

        self.assertEqual(first.persisted_count, 2)
        self.assertEqual(second.attempts[0].event_id, records[2][1])

    def test_wrong_volume_rejected(self):

        self.create_archive()
        self.spec = VolumeSpec(self.root, "wrong-uuid")

        self.assertEqual(self.run_cycle().state, CleanupCycleState.STOPPED)
        self.open_volume.assert_not_called()

    def test_unavailable_volume(self):

        self.create_archive()

        self.open_volume.side_effect = module.VolumeAccessError(
            "SSD absent"
        )

        self.assertEqual(
            self.run_cycle().state, CleanupCycleState.UNAVAILABLE
        )

        self.executor.assert_not_called()
        self.assertIsNone(self.cursor())

    def test_concurrent_scheduler_rejected(self):

        self.create_archive()

        with module._exclusive_catalog(
            self.db, archive_root=self.root
        ):
            result = self.run_cycle()

        self.assertEqual(result.state, CleanupCycleState.BUSY)
        self.executor.assert_not_called()

    def test_budget_expires_before_execution(self):

        self.create_archive()

        result = self.run_cycle(
            monotonic=Mock(side_effect=[0, 20, 20])
        )

        self.assertEqual(result.attempted_count, 0)
        self.open_volume.assert_not_called()

    def test_budget_expires_between_operations(self):

        self.create_archive()
        self.create_archive()

        result = self.run_cycle(
            monotonic=Mock(side_effect=[0, 0, 0, 20, 20])
        )

        self.assertEqual(result.attempted_count, 1)
        self.assertEqual(result.persisted_count, 1)

    def test_invalid_execution_result_rejected(self):

        self.create_archive()
        self.executor.side_effect = None
        self.executor.return_value = object()

        self.assertEqual(self.run_cycle().state, CleanupCycleState.STOPPED)
        self.assertIsNone(self.cursor())

    def test_changed_journal_rejected_before_execution(self):

        operation, _, _ = self.create_archive()

        def open_changed_volume(spec):

            record_review(self.db, operation, "External review")
            return nullcontext(self.handle)

        self.open_volume.side_effect = open_changed_volume

        self.assertEqual(self.run_cycle().state, CleanupCycleState.STOPPED)
        self.executor.assert_not_called()

    def test_cursor_failure_stops_cycle(self):

        self.create_archive()

        with patch.object(
            module, "save_cleanup_cursor",
            side_effect=CleanupCursorStoreError("Simulated failure"),
        ):
            result = self.run_cycle()

        self.assertEqual(result.state, CleanupCycleState.STOPPED)
        self.assertEqual(result.attempted_count, 1)
        self.assertEqual(result.persisted_count, 0)
        self.assertIsNone(self.cursor())

    def test_volume_lost_after_execution(self):

        self.create_archive()

        self.handle.revalidate.side_effect = [
            None,
            module.VolumeAccessError("SSD disconnected"),
        ]

        result = self.run_cycle()

        self.assertEqual(result.state, CleanupCycleState.UNAVAILABLE)
        self.assertEqual(result.attempted_count, 1)
        self.assertEqual(result.persisted_count, 0)

    def test_invalid_clock_rejected(self):

        self.create_archive()

        result = self.run_cycle(clock=lambda: None)

        self.assertEqual(result.state, CleanupCycleState.STOPPED)
        self.executor.assert_not_called()

    def test_clock_rollback_before_execution(self):

        self.create_archive()

        result = self.run_cycle(
            clock=Mock(side_effect=[1000, 999])
        )

        self.assertEqual(result.state, CleanupCycleState.STOPPED)
        self.executor.assert_not_called()

    def test_clock_rollback_after_execution(self):

        self.create_archive()

        result = self.run_cycle(
            clock=Mock(side_effect=[1000, 1000, 999])
        )

        self.assertEqual(result.state, CleanupCycleState.STOPPED)
        self.assertEqual(result.attempted_count, 1)
        self.assertEqual(result.persisted_count, 0)

    def test_invalid_cycle_limits_rejected(self):

        for value in (0, -1, True, 101):

            with self.assertRaises(ValueError):
                self.run_cycle(max_operations=value)


if __name__ == "__main__":
    unittest.main()
