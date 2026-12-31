"""Tests for bounded archive batch preparation."""

import tempfile
import unittest

from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from wildlife_station.ingestion.file_snapshot import FileSnapshot

from wildlife_station.storage import (
    archive_batch_preparation as module,
)

from wildlife_station.storage.archive_batch_preparation import (
    ArchiveBatchState,
    prepare_archive_batch,
)

from wildlife_station.storage.archive_discovery import (
    ArchiveDiscoveryCursor,
    ArchiveDiscoveryItem,
    ArchiveDiscoveryReport,
    DiscoveryItemState,
    DiscoveryState,
)

from wildlife_station.storage.archive_preparation import (
    ArchivePreparation,
    ArchivePreparationState,
)

from wildlife_station.storage.catalog_store import (
    connect_catalog,
    initialize_catalog,
)


class ArchiveBatchPreparationTests(unittest.TestCase):

    def setUp(self):

        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)

        self.root = Path(temporary.name)

        self.db = connect_catalog(
            self.root / "catalog.db"
        )

        self.addCleanup(self.db.close)

        initialize_catalog(self.db)

        self.binding = object()

        self.candidates = tuple(
            ArchiveDiscoveryItem(
                path=self.root / f"video-{number}.mp4",
                snapshot=FileSnapshot(
                    device=1,
                    inode=number + 1,
                    size=100,
                    mtime_ns=1000 + number,
                    ctime_ns=2000 + number,
                ),
                state=DiscoveryItemState.NEW,
                reason="Synthetic candidate",
            )
            for number in range(6)
        )

        patcher = patch.object(
            module,
            "discover_archive_candidates",
            side_effect=self.discover_candidates,
        )

        self.discovery = patcher.start()
        self.addCleanup(patcher.stop)

        patcher = patch.object(
            module,
            "prepare_archive_operation",
            side_effect=self.prepare_candidate,
        )

        self.preparation = patcher.start()
        self.addCleanup(patcher.stop)

    def discover_candidates(
        self, connection, binding, *, limit, **kwargs
    ):

        return ArchiveDiscoveryReport(
            state=DiscoveryState.READY,
            reason="Synthetic discovery",
            selected=self.candidates[:limit],
            new_count=len(self.candidates),
        )

    def prepare_candidate(
        self, connection, binding, path, **kwargs
    ):

        return ArchivePreparation(
            path=path,
            state=ArchivePreparationState.PREPARED,
            reason="Synthetic preparation",
        )

    def run_batch(self, **overrides):

        options = {
            "source_volume_id": "incoming",
            "destination_volume_id": "archive",
            "camera_id": "umbra",
            "incoming_root": self.root,
        }

        options.update(overrides)

        return prepare_archive_batch(
            self.db,
            self.binding,
            **options,
        )

    def test_default_operation_limit(self):

        result = self.run_batch()

        self.assertEqual(result.attempted_count, 5)
        self.assertEqual(result.prepared_count, 5)

    def test_custom_operation_limit(self):

        result = self.run_batch(max_operations=2)

        self.assertEqual(result.attempted_count, 2)
        self.assertEqual(result.prepared_count, 2)

    def test_successful_batch_state(self):

        result = self.run_batch()

        self.assertEqual(
            result.state,
            ArchiveBatchState.FINISHED,
        )

        self.assertEqual(result.unattempted_count, 0)

    def test_discovery_receives_limit(self):

        self.run_batch(max_operations=3)

        self.assertEqual(
            self.discovery.call_args.kwargs["limit"],
            3,
        )

    def test_source_configuration_forwarded(self):

        log_path = self.root / "vsftpd.log"

        self.run_batch(
            max_operations=1,
            log_path=log_path,
            ftp_directory="/custom",
            ftp_username="camera",
        )

        for worker in (
            self.discovery,
            self.preparation,
        ):

            options = worker.call_args.kwargs

            self.assertEqual(
                options["log_path"], log_path
            )

            self.assertEqual(
                options["ftp_directory"], "/custom"
            )

            self.assertEqual(
                options["ftp_username"], "camera"
            )

            self.assertEqual(
                options["source_volume_id"], "incoming"
            )

            self.assertEqual(
                options["destination_volume_id"], "archive"
            )

    def test_expected_snapshots_forwarded(self):

        self.run_batch(max_operations=3)

        for candidate, call in zip(
            self.candidates,
            self.preparation.call_args_list,
        ):

            self.assertEqual(
                call.kwargs["expected_snapshot"],
                candidate.snapshot,
            )

    def test_discovery_order_preserved(self):

        result = self.run_batch(max_operations=3)

        self.assertEqual(
            tuple(
                attempt.candidate
                for attempt in result.attempts
            ),
            self.candidates[:3],
        )

    def test_refresh_candidate_prepared(self):

        self.candidates = (
            replace(
                self.candidates[0],
                state=DiscoveryItemState.REFRESH,
            ),
        )

        result = self.run_batch()

        self.assertEqual(result.prepared_count, 1)
        self.assertEqual(
            result.attempts[0].candidate.state,
            DiscoveryItemState.REFRESH,
        )

    def test_waiting_discovery_prevents_preparation(self):

        self.discovery.side_effect = None

        self.discovery.return_value = ArchiveDiscoveryReport(
            state=DiscoveryState.WAIT,
            reason="Ingestion pending",
        )

        result = self.run_batch()

        self.assertEqual(result.state, ArchiveBatchState.WAIT)
        self.preparation.assert_not_called()

    def test_review_discovery_prevents_preparation(self):

        self.discovery.side_effect = None

        self.discovery.return_value = ArchiveDiscoveryReport(
            state=DiscoveryState.REVIEW,
            reason="Source inconsistency",
        )

        result = self.run_batch()

        self.assertEqual(
            result.state, ArchiveBatchState.REVIEW
        )

        self.preparation.assert_not_called()

    def test_empty_discovery_is_idle(self):

        self.candidates = ()

        result = self.run_batch()

        self.assertEqual(result.state, ArchiveBatchState.IDLE)
        self.preparation.assert_not_called()

    def test_mixed_preparation_outcomes(self):

        states = (
            ArchivePreparationState.WAIT,
            ArchivePreparationState.REVIEW,
            ArchivePreparationState.PREPARED,
        )

        self.preparation.side_effect = [
            ArchivePreparation(
                path=candidate.path,
                state=state,
                reason="Synthetic outcome",
            )
            for candidate, state in zip(
                self.candidates, states
            )
        ]

        result = self.run_batch(max_operations=3)

        self.assertEqual(result.attempted_count, 3)
        self.assertEqual(result.prepared_count, 1)
        self.assertEqual(result.wait_count, 1)
        self.assertEqual(result.review_count, 1)

    def test_waiting_candidate_does_not_block_others(self):

        def prepare(db, binding, path, **kwargs):

            result = self.prepare_candidate(
                db, binding, path, **kwargs
            )

            if path == self.candidates[0].path:

                return replace(
                    result,
                    state=ArchivePreparationState.WAIT,
                )

            return result

        self.preparation.side_effect = prepare

        result = self.run_batch(max_operations=3)

        self.assertEqual(result.wait_count, 1)
        self.assertEqual(result.prepared_count, 2)

    def test_review_candidate_does_not_block_others(self):

        def prepare(db, binding, path, **kwargs):

            result = self.prepare_candidate(
                db, binding, path, **kwargs
            )

            if path == self.candidates[0].path:

                return replace(
                    result,
                    state=ArchivePreparationState.REVIEW,
                )

            return result

        self.preparation.side_effect = prepare

        result = self.run_batch(max_operations=3)

        self.assertEqual(result.review_count, 1)
        self.assertEqual(result.prepared_count, 2)

    def test_budget_exhausted_before_first_operation(self):

        values = iter((0, 15, 15))

        result = self.run_batch(
            monotonic=lambda: next(values),
        )

        self.assertEqual(
            result.state, ArchiveBatchState.STOPPED
        )

        self.assertEqual(result.attempted_count, 0)
        self.assertEqual(result.unattempted_count, 5)
        self.preparation.assert_not_called()

    def test_time_budget_checked_between_operations(self):

        values = iter((0, 0, 15, 15))

        result = self.run_batch(
            max_operations=3,
            monotonic=lambda: next(values),
        )

        self.assertEqual(
            result.state, ArchiveBatchState.STOPPED
        )

        self.assertEqual(result.prepared_count, 1)
        self.assertEqual(result.unattempted_count, 2)

    def test_current_operation_can_exceed_soft_budget(self):

        values = iter((0, 0, 20))

        result = self.run_batch(
            max_operations=1,
            monotonic=lambda: next(values),
        )

        self.assertEqual(
            result.state, ArchiveBatchState.FINISHED
        )

        self.assertEqual(result.prepared_count, 1)
        self.assertEqual(result.duration_seconds, 20)

    def test_missing_snapshot_stops_batch(self):

        self.candidates = (
            replace(self.candidates[0], snapshot=None),
            self.candidates[1],
        )

        result = self.run_batch()

        self.assertEqual(
            result.state, ArchiveBatchState.STOPPED
        )

        self.preparation.assert_not_called()

    def test_unclosed_transaction_stops_batch(self):

        def prepare(db, binding, path, **kwargs):

            db.execute("BEGIN")

            db.execute(
                "CREATE TABLE unexpected (value INTEGER)"
            )

            return self.prepare_candidate(
                db, binding, path, **kwargs
            )

        self.preparation.side_effect = prepare

        result = self.run_batch()

        self.assertEqual(
            result.state, ArchiveBatchState.STOPPED
        )

        self.assertEqual(result.attempted_count, 1)
        self.assertFalse(self.db.in_transaction)

        table = self.db.execute(
            """
            SELECT name FROM sqlite_master
            WHERE name = 'unexpected'
            """
        ).fetchone()

        self.assertIsNone(table)

    def test_active_catalog_transaction_rejected(self):

        self.db.execute("BEGIN")

        with self.assertRaises(ValueError):

            self.run_batch()

        self.db.rollback()

        self.discovery.assert_not_called()

    def test_read_only_catalog_rejected(self):

        self.db.execute("PRAGMA query_only = ON")

        with self.assertRaises(ValueError):

            self.run_batch()

        self.discovery.assert_not_called()

    def test_invalid_operation_limits(self):

        for value in (0, -1, 101, True, 1.5):

            with self.subTest(value=value):

                with self.assertRaises(ValueError):

                    self.run_batch(max_operations=value)

    def test_invalid_duration_limits(self):

        for value in (0, -1, 3601, True, 1.5):

            with self.subTest(value=value):

                with self.assertRaises(ValueError):

                    self.run_batch(
                        max_duration_seconds=value
                    )

    def test_cursor_forwarded_to_discovery(self):

        cursor = ArchiveDiscoveryCursor.from_item(
            self.candidates[0]
        )

        self.run_batch(after=cursor)

        self.assertEqual(
            self.discovery.call_args.kwargs["after"],
            cursor,
        )

    def test_cursor_tracks_last_attempted_candidate(self):

        result = self.run_batch(max_operations=3)

        self.assertEqual(
            result.next_cursor,
            ArchiveDiscoveryCursor.from_item(self.candidates[2]),
        )

    def test_waiting_preparation_advances_cursor(self):

        self.preparation.side_effect = None

        self.preparation.return_value = ArchivePreparation(
            path=self.candidates[0].path,
            state=ArchivePreparationState.WAIT,
            reason="Synthetic wait",
        )

        result = self.run_batch(max_operations=1)

        self.assertEqual(
            result.next_cursor,
            ArchiveDiscoveryCursor.from_item(self.candidates[0]),
        )

    def test_review_preparation_advances_cursor(self):

        self.preparation.side_effect = None

        self.preparation.return_value = ArchivePreparation(
            path=self.candidates[0].path,
            state=ArchivePreparationState.REVIEW,
            reason="Synthetic review",
        )

        result = self.run_batch(max_operations=1)

        self.assertEqual(
            result.next_cursor,
            ArchiveDiscoveryCursor.from_item(self.candidates[0]),
        )

    def test_idle_batch_preserves_previous_cursor(self):

        cursor = ArchiveDiscoveryCursor.from_item(
            self.candidates[0]
        )

        self.candidates = ()

        result = self.run_batch(after=cursor)

        self.assertEqual(result.next_cursor, cursor)

    def test_waiting_discovery_preserves_previous_cursor(self):

        cursor = ArchiveDiscoveryCursor.from_item(
            self.candidates[0]
        )

        self.discovery.side_effect = None

        self.discovery.return_value = ArchiveDiscoveryReport(
            state=DiscoveryState.WAIT,
            reason="Synthetic wait",
        )

        result = self.run_batch(after=cursor)

        self.assertEqual(result.next_cursor, cursor)

    def test_interrupted_budget_preserves_last_attempted_cursor(self):

        values = iter((0, 0, 15, 15))

        result = self.run_batch(
            max_operations=3,
            monotonic=lambda: next(values),
        )

        self.assertEqual(
            result.next_cursor,
            ArchiveDiscoveryCursor.from_item(self.candidates[0]),
        )

        self.assertEqual(result.unattempted_count, 2)

    def test_invalid_preparation_cursor_rejected(self):

        with self.assertRaises(ValueError):

            self.run_batch(after="invalid")

        self.discovery.assert_not_called()

    def test_new_operation_limit_forwarded(self):

        self.run_batch(
            max_operations=3,
            max_new_operations=1,
        )

        self.assertEqual(
            self.discovery.call_args.kwargs["new_limit"],
            1,
        )

    def test_full_queue_allows_refresh_only(self):

        self.candidates = (
            replace(
                self.candidates[0],
                state=DiscoveryItemState.REFRESH,
            ),
        )

        result = self.run_batch(max_new_operations=0)

        self.assertEqual(result.prepared_count, 1)

        self.assertFalse(
            self.preparation.call_args.kwargs[
                "allow_new_reservation"
            ]
        )

    def test_new_candidate_can_create_reservation(self):

        result = self.run_batch(
            max_operations=1,
            max_new_operations=1,
        )

        self.assertEqual(result.prepared_count, 1)

        self.assertTrue(
            self.preparation.call_args.kwargs[
                "allow_new_reservation"
            ]
        )

    def test_excess_new_candidates_stop_batch(self):

        result = self.run_batch(
            max_operations=3,
            max_new_operations=1,
        )

        self.assertEqual(
            result.state,
            ArchiveBatchState.STOPPED,
        )

        self.preparation.assert_not_called()

    def test_duplicate_candidates_stop_batch(self):

        self.candidates = (
            self.candidates[0],
            self.candidates[0],
        )

        result = self.run_batch()

        self.assertEqual(
            result.state,
            ArchiveBatchState.STOPPED,
        )

        self.preparation.assert_not_called()

    def test_ineligible_candidate_stops_batch(self):

        self.candidates = (
            replace(
                self.candidates[0],
                state=DiscoveryItemState.RESERVED,
            ),
        )

        result = self.run_batch()

        self.assertEqual(
            result.state,
            ArchiveBatchState.STOPPED,
        )

        self.preparation.assert_not_called()

    def test_excess_total_candidates_stop_batch(self):

        self.discovery.side_effect = None

        self.discovery.return_value = ArchiveDiscoveryReport(
            state=DiscoveryState.READY,
            reason="Excess candidates",
            selected=tuple(
                replace(
                    candidate,
                    state=DiscoveryItemState.REFRESH,
                )
                for candidate in self.candidates
            ),
        )

        result = self.run_batch(max_operations=2)

        self.assertEqual(
            result.state,
            ArchiveBatchState.STOPPED,
        )

        self.preparation.assert_not_called()

    def test_invalid_new_operation_limits(self):

        for value in (-1, 4, True, 1.5):

            with self.subTest(value=value):

                with self.assertRaises(ValueError):

                    self.run_batch(
                        max_operations=3,
                        max_new_operations=value,
                    )

    def test_mixed_refresh_and_new_within_limit(self):

        self.candidates = (
            replace(
                self.candidates[0],
                state=DiscoveryItemState.REFRESH,
            ),
            self.candidates[1],
        )

        result = self.run_batch(
            max_operations=2,
            max_new_operations=1,
        )

        self.assertEqual(result.prepared_count, 2)

        self.assertEqual(
            [
                call.kwargs["allow_new_reservation"]
                for call in self.preparation.call_args_list
            ],
            [False, True],
        )

    def test_catalog_integrity_preserved(self):

        self.run_batch()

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
