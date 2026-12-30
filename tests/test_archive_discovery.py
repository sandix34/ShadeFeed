"""Tests for read-only archive candidate discovery."""

import os
import sqlite3
import tempfile
import unittest

from contextlib import closing, contextmanager
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from wildlife_station.ingestion.file_snapshot import inspect_file

from wildlife_station.ingestion.qualification_policy import (
    TransferEvidence,
)

from wildlife_station.ingestion.qualification_store import (
    QUALIFICATION_VERSION,
)

from wildlife_station.ingestion.transfer_evidence import (
    FileTransferEvidence,
    TransferEvidenceIndex,
)

from wildlife_station.storage import archive_discovery as module

from wildlife_station.storage.archive_discovery import (
    ArchiveDiscoveryCursor,
    DiscoveryState,
    DiscoveryItemState,
    discover_archive_candidates,
)

from wildlife_station.storage.block_device import (
    BlockDeviceTopology,
    FilesystemIdentity,
)

from wildlife_station.storage.catalog_store import (
    connect_catalog,
    initialize_catalog,
)

from wildlife_station.storage.catalog_registration import (
    register_volume,
    register_recording,
)

from wildlife_station.storage.archive_journal import (
    plan_archive,
    record_review,
)

from wildlife_station.storage.content_identity import (
    calculate_content_identity,
)

from wildlife_station.storage.qualification_link_store import (
    link_qualification,
)

from wildlife_station.storage.qualification_reader import (
    QualificationObservation,
)

from wildlife_station.storage.ingestion_readiness import (
    IngestionReadiness,
    ReadinessState,
)

from wildlife_station.storage.ingestion_source_identity import (
    IngestionSourceBinding,
    IngestionSourceError,
)

from wildlife_station.storage.recording_inventory import (
    scan_recordings,
)


class ArchiveDiscoveryTests(unittest.TestCase):

    def setUp(self):

        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)

        self.root = Path(temporary.name)

        self.incoming = self.root / "incoming"
        self.incoming.mkdir()

        self.database = self.root / "catalog.db"

        self.db = connect_catalog(self.database)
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

        self.binding = IngestionSourceBinding(
            source_id=str(uuid4()),
            database_path=self.root / "ingestion.db",
            filesystem_uuid="source-uuid",
            inode=123,
            anchor_id=1,
            anchor_sha256="a" * 64,
        )

        self.ingestion = sqlite3.connect(":memory:")
        self.addCleanup(self.ingestion.close)

        self.ingestion.execute(
            "PRAGMA query_only = ON"
        )

        @contextmanager
        def bound_source(binding):

            yield self.ingestion

        patcher = patch.object(
            module,
            "open_bound_ingestion",
            side_effect=bound_source,
        )

        self.source = patcher.start()
        self.addCleanup(patcher.stop)

        self.paths = []
        self.observations = {}
        self.transfers = {}

        for number in range(1, 4):

            path = self.incoming / f"video-{number}.mp4"

            path.write_bytes(
                f"ShadeFeed recording {number}".encode()
            )

            os.utime(
                path,
                ns=(number * 1000, number * 1000),
            )

            self.paths.append(path)

            self.refresh_fixture(path, number)

        self.index = TransferEvidenceIndex(
            incoming_root=self.incoming,
            caught_up=True,
            entries=self.transfers,
        )

        patcher = patch.object(
            module,
            "build_transfer_evidence_index",
            return_value=self.index,
        )

        self.transfer_index = patcher.start()
        self.addCleanup(patcher.stop)

        patcher = patch.object(
            module,
            "read_latest_qualification",
            side_effect=(
                lambda db, path:
                self.observations.get(path)
            ),
        )

        patcher.start()
        self.addCleanup(patcher.stop)

        self.readiness = IngestionReadiness(
            state=ReadinessState.READY,
            reason="Synthetic ready ingestion",
        )

        patcher = patch.object(
            module,
            "assess_ingestion_readiness",
            return_value=self.readiness,
        )

        self.readiness_probe = patcher.start()
        self.addCleanup(patcher.stop)

        device = self.incoming.stat().st_dev

        self.filesystem = FilesystemIdentity(
            filesystem_uuid="source-uuid",
            device_path=Path("/dev/test"),
            topology=BlockDeviceTopology(
                device=(
                    os.major(device),
                    os.minor(device),
                ),
                disk_device=(8, 0),
                kernel_name="test1",
                disk_name="test",
            ),
        )

        patcher = patch.object(
            module,
            "resolve_filesystem_uuid",
            return_value=self.filesystem,
        )

        self.resolver = patcher.start()
        self.addCleanup(patcher.stop)

    def refresh_fixture(self, path, number):

        snapshot = inspect_file(path)

        self.observations[path] = QualificationObservation(
            qualification_id=number,
            path=str(path),
            snapshot=snapshot,
            transfer_evidence="SUCCESS",
            received_bytes=snapshot.size,
            start_event_id=number * 2,
            outcome_event_id=number * 2 + 1,
            action="PROBE",
            status="METADATA_OK",
            qualification_version=QUALIFICATION_VERSION,
            created_at="2026-12-29T15:00:00Z",
            result_json="{}",
        )

        self.transfers[path] = FileTransferEvidence(
            evidence=TransferEvidence.SUCCESS,
            received_bytes=snapshot.size,
            start_event_id=number * 2,
            outcome_event_id=number * 2 + 1,
        )

    def discover(self, db=None, **overrides):

        arguments = {
            "source_volume_id": "incoming",
            "destination_volume_id": "archive",
            "camera_id": "umbra",
            "incoming_root": self.incoming,
        }

        arguments.update(overrides)

        return discover_archive_candidates(
            self.db if db is None else db,
            self.binding,
            **arguments,
        )

    def register(
        self,
        path,
        *,
        linked=True,
        planned=True,
        camera_id="umbra",
    ):

        identity = calculate_content_identity(
            path,
            inspect_file(path),
        )

        registration = register_recording(
            self.db,
            volume_id="incoming",
            camera_id=camera_id,
            relative_path=path.name,
            identity=identity,
        )

        if linked:

            link_qualification(
                self.db,
                source_id=self.binding.source_id,
                recording_id=registration.recording_id,
                volume_id="incoming",
                volume_root=self.incoming,
                observation=self.observations[path],
            )

        if not planned:
            return registration

        return plan_archive(
            self.db,
            operation_id=str(uuid4()),
            recording_id=registration.recording_id,
            destination_volume_id="archive",
            destination_filename=(
                f"{registration.recording_id}.mp4"
            ),
        )

    def test_new_recordings_selected(self):

        result = self.discover()

        self.assertTrue(result.ready)
        self.assertEqual(result.new_count, 3)

        self.assertEqual(
            [item.path for item in result.selected],
            self.paths,
        )

    def test_selection_is_bounded(self):

        result = self.discover(limit=1)

        self.assertEqual(result.new_count, 3)
        self.assertEqual(len(result.selected), 1)
        self.assertEqual(
            result.selected[0].path,
            self.paths[0],
        )

    def test_cursor_selects_next_recording(self):

        first = self.discover(limit=1)

        cursor = ArchiveDiscoveryCursor.from_item(
            first.selected[0]
        )

        second = self.discover(limit=1, after=cursor)

        self.assertEqual(second.selected[0].path, self.paths[1])

    def test_cursor_wraps_after_last_recording(self):

        initial = self.discover()

        cursor = ArchiveDiscoveryCursor.from_item(
            initial.selected[-1]
        )

        result = self.discover(limit=1, after=cursor)

        self.assertEqual(result.selected[0].path, self.paths[0])

    def test_wrapped_selection_remains_bounded(self):

        initial = self.discover()

        cursor = ArchiveDiscoveryCursor.from_item(
            initial.selected[1]
        )

        result = self.discover(limit=2, after=cursor)

        self.assertEqual(
            [item.path for item in result.selected],
            [self.paths[2], self.paths[0]],
        )

    def test_cursor_remains_valid_after_reservation(self):

        initial = self.discover(limit=1)

        cursor = ArchiveDiscoveryCursor.from_item(
            initial.selected[0]
        )

        self.register(self.paths[0])

        result = self.discover(limit=1, after=cursor)

        self.assertEqual(result.selected[0].path, self.paths[1])
        self.assertEqual(result.reserved_count, 1)

    def test_missing_cursor_path_preserves_order(self):

        cursor = ArchiveDiscoveryCursor(
            priority=1,
            mtime_ns=1500,
            path=self.incoming / "missing.mp4",
        )

        result = self.discover(limit=3, after=cursor)

        self.assertEqual(
            [item.path for item in result.selected],
            [self.paths[1], self.paths[2], self.paths[0]],
        )

    def test_rotation_continues_after_refresh(self):

        self.register(self.paths[-1], linked=False)

        initial = self.discover(limit=1)

        self.assertEqual(
            initial.selected[0].state,
            DiscoveryItemState.REFRESH,
        )

        cursor = ArchiveDiscoveryCursor.from_item(
            initial.selected[0]
        )

        result = self.discover(limit=1, after=cursor)

        self.assertEqual(result.selected[0].path, self.paths[0])

    def test_cursor_from_other_root_rejected(self):

        cursor = ArchiveDiscoveryCursor(
            priority=1,
            mtime_ns=1000,
            path=self.root / "other.mp4",
        )

        with self.assertRaises(ValueError):

            self.discover(after=cursor)

    def test_invalid_cursor_type_rejected(self):

        with self.assertRaises(ValueError):

            self.discover(after="invalid")

    def test_invalid_cursor_fields_rejected(self):

        for values in (
            (2, 1000, self.paths[0]),
            (True, 1000, self.paths[0]),
            (1, "1000", self.paths[0]),
            (1, 1000, Path("relative.mp4")),
            (1, 1000, self.incoming / ".hidden.mp4"),
            (1, 1000, self.incoming / "invalid.txt"),
        ):

            with self.subTest(values=values):

                with self.assertRaises(ValueError):

                    ArchiveDiscoveryCursor(*values)

    def test_cursor_from_ineligible_candidate_rejected(self):

        candidate = replace(
            self.discover(limit=1).selected[0],
            state=DiscoveryItemState.REVIEW,
        )

        with self.assertRaises(ValueError):

            ArchiveDiscoveryCursor.from_item(candidate)

    def test_new_candidate_limit(self):

        result = self.discover(limit=3, new_limit=1)

        self.assertEqual(result.new_count, 3)
        self.assertEqual(len(result.selected), 1)

    def test_zero_new_limit_excludes_new_candidates(self):

        result = self.discover(limit=3, new_limit=0)

        self.assertTrue(result.ready)
        self.assertEqual(result.new_count, 3)
        self.assertEqual(result.selected, ())

    def test_zero_new_limit_allows_refresh(self):

        self.register(self.paths[-1], linked=False)

        result = self.discover(limit=3, new_limit=0)

        self.assertEqual(len(result.selected), 1)
        self.assertEqual(
            result.selected[0].state,
            DiscoveryItemState.REFRESH,
        )

    def test_new_limit_does_not_count_refresh(self):

        self.register(self.paths[-1], linked=False)

        result = self.discover(limit=3, new_limit=1)

        self.assertEqual(
            [item.state for item in result.selected],
            [
                DiscoveryItemState.REFRESH,
                DiscoveryItemState.NEW,
            ],
        )

    def test_rotation_skips_new_candidates_when_full(self):

        self.register(self.paths[-1], linked=False)

        initial = self.discover()

        cursor = ArchiveDiscoveryCursor.from_item(
            initial.selected[1]
        )

        result = self.discover(
            limit=3,
            new_limit=0,
            after=cursor,
        )

        self.assertEqual(len(result.selected), 1)
        self.assertEqual(result.selected[0].path, self.paths[-1])

    def test_refresh_selection_obeys_total_limit(self):

        for path in self.paths:

            self.register(path, linked=False)

        result = self.discover(limit=2, new_limit=0)

        self.assertEqual(result.refresh_count, 3)
        self.assertEqual(len(result.selected), 2)

    def test_invalid_new_candidate_limits(self):

        for value in (-1, 4, True, 1.5):

            with self.subTest(value=value):

                with self.assertRaises(ValueError):

                    self.discover(limit=3, new_limit=value)

    def test_reserved_recording_is_excluded(self):

        self.register(self.paths[0])

        result = self.discover()

        self.assertEqual(result.reserved_count, 1)
        self.assertEqual(result.new_count, 2)

        self.assertNotIn(
            self.paths[0],
            [item.path for item in result.selected],
        )

    def test_registered_unreserved_recording_is_selected(self):

        self.register(
            self.paths[0],
            planned=False,
        )

        result = self.discover()

        self.assertEqual(result.new_count, 3)

    def test_missing_qualification_link_is_refresh(self):

        self.register(
            self.paths[0],
            linked=False,
        )

        result = self.discover()

        self.assertEqual(result.refresh_count, 1)

        self.assertEqual(
            result.selected[0].state,
            DiscoveryItemState.REFRESH,
        )

    def test_new_qualification_requires_refresh(self):

        path = self.paths[0]

        self.register(path)

        self.observations[path] = replace(
            self.observations[path],
            qualification_id=99,
        )

        result = self.discover()

        self.assertEqual(result.refresh_count, 1)

    def test_refresh_has_priority_over_new_recordings(self):

        path = self.paths[-1]

        self.register(path, linked=False)

        result = self.discover(limit=1)

        self.assertEqual(
            result.selected[0].path,
            path,
        )

        self.assertEqual(
            result.selected[0].state,
            DiscoveryItemState.REFRESH,
        )

    def test_uncertain_recording_requires_review(self):

        path = self.paths[0]

        self.observations[path] = replace(
            self.observations[path],
            transfer_evidence="UNKNOWN",
        )

        result = self.discover()

        self.assertEqual(result.review_count, 1)
        self.assertEqual(result.new_count, 2)

    def test_missing_qualification_waits(self):

        del self.observations[self.paths[0]]

        result = self.discover()

        self.assertEqual(result.wait_count, 1)
        self.assertEqual(result.new_count, 2)

    def test_active_transfer_waits(self):

        self.transfers[self.paths[0]] = (
            FileTransferEvidence(
                evidence=TransferEvidence.IN_PROGRESS,
            )
        )

        result = self.discover()

        self.assertEqual(result.wait_count, 1)

    def test_current_transfer_mismatch_requires_review(self):

        path = self.paths[0]

        self.transfers[path] = replace(
            self.transfers[path],
            received_bytes=999,
        )

        result = self.discover()

        self.assertEqual(result.review_count, 1)

    def test_historical_source_path_requires_review(self):

        record = self.register(self.paths[0])

        with self.db:

            self.db.execute(
                """
                UPDATE recording_locations
                SET ended_at = '2026-12-29T16:00:00Z'
                WHERE location_id = ?
                """,
                (record.plan.source_location_id,),
            )

        result = self.discover()

        self.assertEqual(result.review_count, 1)

    def test_changed_registered_recording_requires_review(self):

        path = self.paths[0]

        self.register(path)

        with path.open("ab") as stream:
            stream.write(b"changed")

        self.refresh_fixture(path, 1)

        result = self.discover()

        self.assertEqual(result.review_count, 1)

    def test_camera_conflict_requires_review(self):

        self.register(
            self.paths[0],
            camera_id="different-camera",
        )

        result = self.discover()

        self.assertEqual(result.review_count, 1)

    def test_qualification_link_conflict_requires_review(self):

        self.register(self.paths[0])

        with self.db:

            self.db.execute(
                """
                UPDATE recording_qualifications
                SET result_json = '{"changed": true}'
                """
            )

        result = self.discover()

        self.assertEqual(result.review_count, 1)

    def test_retry_review_prevents_refresh(self):

        record = self.register(
            self.paths[0],
            linked=False,
        )

        with self.db:

            self.db.execute(
                """
                INSERT INTO archive_retry_state (
                    operation_id,
                    event_id,
                    status,
                    attempt_count,
                    consecutive_waits,
                    last_attempt_at
                )
                VALUES (?, ?, 'REVIEW', 1, 0, 1000)
                """,
                (
                    record.plan.operation_id,
                    record.event.event_id,
                ),
            )

        result = self.discover()

        self.assertEqual(result.review_count, 1)
        self.assertEqual(result.refresh_count, 0)

    def test_journal_review_excluded(self):

        record = self.register(self.paths[0])

        record_review(
            self.db,
            record.plan.operation_id,
            "Manual review required",
        )

        result = self.discover()

        self.assertEqual(result.review_count, 1)

    def test_ingestion_not_ready_blocks_selection(self):

        self.readiness_probe.return_value = replace(
            self.readiness,
            state=ReadinessState.PENDING,
        )

        result = self.discover()

        self.assertEqual(result.state, DiscoveryState.WAIT)
        self.assertEqual(result.selected, ())

    def test_inconsistent_ingestion_requires_review(self):

        self.readiness_probe.return_value = replace(
            self.readiness,
            state=ReadinessState.INCONSISTENT,
        )

        result = self.discover()

        self.assertEqual(result.state, DiscoveryState.REVIEW)
        self.assertEqual(result.selected, ())

    def test_readiness_change_invalidates_discovery(self):

        self.readiness_probe.side_effect = [
            self.readiness,
            replace(
                self.readiness,
                state=ReadinessState.PENDING,
            ),
        ]

        result = self.discover()

        self.assertEqual(result.state, DiscoveryState.WAIT)
        self.assertEqual(result.selected, ())

    def test_wrong_ingestion_identity_blocks_discovery(self):

        self.source.side_effect = IngestionSourceError(
            "Simulated source identity error"
        )

        result = self.discover()

        self.assertEqual(result.state, DiscoveryState.REVIEW)

    def test_wrong_source_filesystem_blocks_discovery(self):

        self.resolver.return_value = replace(
            self.filesystem,
            topology=replace(
                self.filesystem.topology,
                device=(999, 999),
            ),
        )

        result = self.discover()

        self.assertEqual(result.state, DiscoveryState.REVIEW)

    def test_directory_change_invalidates_discovery(self):

        inventory = scan_recordings(self.incoming)

        with patch.object(
            module,
            "scan_recordings",
            return_value=replace(
                inventory,
                directory_changed=True,
            ),
        ):

            result = self.discover()

        self.assertEqual(result.state, DiscoveryState.WAIT)
        self.assertEqual(result.selected, ())

    def test_hidden_recording_ignored(self):

        (self.incoming / ".hidden.mp4").write_bytes(
            b"hidden"
        )

        result = self.discover()

        self.assertEqual(result.new_count, 3)
        self.assertEqual(result.review_count, 0)

    def test_symbolic_link_reported_for_review(self):

        target = self.incoming / "linked.mp4"

        target.symlink_to(self.paths[0])

        result = self.discover()

        self.assertEqual(result.review_count, 1)
        self.assertEqual(result.new_count, 3)

    def test_readonly_catalog_discovery(self):

        with closing(
            sqlite3.connect(
                self.database.as_uri() + "?mode=ro",
                uri=True,
            )
        ) as db:

            db.execute("PRAGMA foreign_keys = ON")
            db.execute("PRAGMA query_only = ON")

            result = self.discover(db=db)

            self.assertTrue(result.ready)
            self.assertEqual(db.total_changes, 0)
            self.assertFalse(db.in_transaction)

    def test_discovery_does_not_modify_catalog(self):

        changes = self.db.total_changes

        self.discover()
        self.discover()

        self.assertEqual(self.db.total_changes, changes)

        self.assertEqual(
            self.db.execute(
                "SELECT COUNT(*) FROM recordings"
            ).fetchone()[0],
            0,
        )

        self.assertFalse(self.db.in_transaction)

    def test_invalid_limit_rejected(self):

        for value in (0, -1, True, 1001):

            with self.subTest(value=value):

                with self.assertRaises(ValueError):

                    self.discover(limit=value)


if __name__ == "__main__":
    unittest.main()
