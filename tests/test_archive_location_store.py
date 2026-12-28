"""Tests for transactional registration of verified archive locations."""

import os
import sqlite3
import tempfile
import unittest

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from threading import Barrier
from unittest.mock import patch
from uuid import uuid4

from wildlife_station.ingestion.file_snapshot import (
    FileSnapshot,
    inspect_file,
)

from wildlife_station.storage.catalog_store import (
    connect_catalog,
    initialize_catalog,
)
from wildlife_station.storage.catalog_registration import (
    register_volume,
    register_recording,
)
from wildlife_station.storage.content_identity import (
    ContentIdentity,
    calculate_content_identity,
)
from wildlife_station.storage.archive_journal import (
    plan_archive,
    record_staged,
    record_published,
    record_review,
)
from wildlife_station.storage.archive_assessment import (
    ArchiveAssessmentError,
    assess_archive_operation,
)
from wildlife_station.storage.archive_evidence import (
    inspect_archive_evidence,
)
from wildlife_station.storage.archive_location_store import (
    ArchiveLocationConflict,
    register_archive_location,
)
from wildlife_station.storage.block_device import (
    BlockDeviceTopology,
    FilesystemIdentity,
)
from wildlife_station.storage.disk_capacity import DiskCapacity
from wildlife_station.storage.mount_info import parse_mount_line
from wildlife_station.storage.volume_guard import (
    VolumeReport,
    VolumeSpec,
    VolumeState,
)
from wildlife_station.storage.volume_access import (
    VolumeAccessError,
    open_verified_volume,
    read_descriptor_mount_id,
)
from wildlife_station.storage.verified_copy import (
    stage_recording_copy,
)
from wildlife_station.storage.archive_publication import (
    publish_staged_copy,
)


MODULE = "wildlife_station.storage.archive_location_store"
ACCESS = "wildlife_station.storage.volume_access"


class ArchiveLocationStoreTests(unittest.TestCase):

    def setUp(self):

        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)

        self.root = Path(directory.name)

        self.destination = self.root / "archive"
        self.destination.mkdir()

        self.source = self.root / "original.mp4"
        self.data = b"ShadeFeed synthetic archive location"
        self.source.write_bytes(self.data)

        self.identity = calculate_content_identity(
            self.source,
            inspect_file(self.source),
        )

        self.db = connect_catalog(":memory:")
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
            "test-uuid",
        )

        registration = register_recording(
            self.db,
            volume_id="incoming",
            camera_id="umbra",
            relative_path=self.source.name,
            identity=self.identity,
        )

        other = register_recording(
            self.db,
            volume_id="incoming",
            camera_id="umbra",
            relative_path="other.mp4",
            identity=ContentIdentity(
                "b" * 64,
                FileSnapshot(
                    1, 11, len(self.data), 1000, 1000
                ),
            ),
        )

        self.recording_id = registration.recording_id
        self.other_recording_id = other.recording_id

        self.operation_id = str(uuid4())

        self.planned = plan_archive(
            self.db,
            operation_id=self.operation_id,
            recording_id=self.recording_id,
            destination_volume_id="archive",
            destination_filename="video.mp4",
        )

        self.final = self.destination / "video.mp4"

        info = self.destination.stat()

        device = (
            os.major(info.st_dev),
            os.minor(info.st_dev),
        )

        fd = os.open(
            self.destination,
            os.O_RDONLY | os.O_DIRECTORY,
        )

        try:
            mount_id = read_descriptor_mount_id(fd)
        finally:
            os.close(fd)

        self.spec = VolumeSpec(
            self.destination,
            "test-uuid",
        )

        mount = parse_mount_line(
            f"{mount_id} 1 {device[0]}:{device[1]} "
            f"/ {self.destination} rw "
            "- ext4 /dev/test rw"
        )

        physical_identity = FilesystemIdentity(
            filesystem_uuid="test-uuid",
            device_path=Path("/dev/test"),
            topology=BlockDeviceTopology(
                device=device,
                disk_device=(8, 0),
                kernel_name="test1",
                disk_name="test",
            ),
        )

        capacity = DiskCapacity(
            device_id=info.st_dev,
            total_bytes=1000000,
            free_bytes=900000,
            available_bytes=800000,
            read_only=False,
        )

        self.report = VolumeReport(
            state=VolumeState.READY,
            reason="Synthetic verified volume",
            mount=mount,
            identity=physical_identity,
            capacity=capacity,
        )

        patcher = patch(
            ACCESS + ".inspect_volume",
            return_value=self.report,
        )

        self.inspector = patcher.start()
        self.addCleanup(patcher.stop)

    def stage(self):

        with open_verified_volume(self.spec) as handle:

            staged = stage_recording_copy(
                handle,
                self.source,
                self.identity,
                self.operation_id,
            )

        record_staged(self.db, staged)

        return staged

    def publish(self, record=True):

        staged = self.stage()

        with open_verified_volume(self.spec) as handle:

            published = publish_staged_copy(
                handle,
                staged,
                "video.mp4",
            )

        if record:
            record_published(self.db, published)

        return published

    def register(self, db=None):

        db = self.db if db is None else db

        with open_verified_volume(self.spec) as handle:

            return register_archive_location(
                db,
                handle,
                self.operation_id,
            )

    def archive_count(self):

        return self.db.execute(
            """
            SELECT COUNT(*)
            FROM recording_locations
            WHERE volume_id = 'archive'
            AND ended_at IS NULL
            """
        ).fetchone()[0]

    def insert_location(
        self,
        snapshot,
        *,
        recording_id=None,
        path="video.mp4",
        ended_at=None,
    ):

        self.db.execute(
            """
            INSERT INTO recording_locations (
                recording_id,
                volume_id,
                relative_path,
                device,
                inode,
                size_bytes,
                mtime_ns,
                ctime_ns,
                ended_at
            )
            VALUES (?, 'archive', ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                recording_id or self.recording_id,
                path,
                snapshot.device,
                snapshot.inode,
                snapshot.size,
                snapshot.mtime_ns,
                snapshot.ctime_ns,
                ended_at,
            ),
        )

        self.db.commit()

    def end_original_location(self):

        self.db.execute(
            """
            UPDATE recording_locations
            SET ended_at = '2026-12-28T18:00:00Z'
            WHERE location_id = ?
            """,
            (self.planned.plan.source_location_id,),
        )
        self.db.commit()

    def test_create_archive_location(self):

        self.publish()

        result = self.register()

        self.assertEqual(result.status, "CREATED")
        self.assertEqual(
            result.recording_id, self.recording_id
        )
        self.assertEqual(
            result.sha256, self.identity.sha256
        )
        self.assertEqual(self.archive_count(), 1)

        rows = self.db.execute(
            """
            SELECT volume_id
            FROM recording_locations
            WHERE recording_id = ?
            AND ended_at IS NULL
            """,
            (self.recording_id,),
        ).fetchall()

        self.assertEqual(
            {row[0] for row in rows},
            {"incoming", "archive"},
        )

    def test_registration_retry_is_idempotent(self):

        self.publish()

        first = self.register()
        second = self.register()

        self.assertEqual(first.status, "CREATED")
        self.assertEqual(second.status, "UNCHANGED")
        self.assertEqual(
            first.location_id, second.location_id
        )

        self.assertEqual(self.archive_count(), 1)

    def test_original_and_other_tables_preserved(self):

        self.publish()

        tables = (
            "storage_volumes",
            "contents",
            "recordings",
            "recording_qualifications",
            "archive_operations",
            "archive_events",
        )

        before = {
            table: self.db.execute(
                f"SELECT * FROM {table}"
            ).fetchall()
            for table in tables
        }

        source_before = inspect_file(self.source)
        final_before = inspect_file(self.final)

        self.register()

        after = {
            table: self.db.execute(
                f"SELECT * FROM {table}"
            ).fetchall()
            for table in tables
        }

        self.assertEqual(before, after)
        self.assertEqual(
            source_before,
            inspect_file(self.source),
        )
        self.assertEqual(
            final_before,
            inspect_file(self.final),
        )

    def test_planned_operation_rejected(self):

        with self.assertRaises(ArchiveLocationConflict):
            self.register()

        self.assertEqual(self.archive_count(), 0)

    def test_staged_operation_rejected(self):

        self.stage()

        with self.assertRaises(ArchiveLocationConflict):
            self.register()

        self.assertEqual(self.archive_count(), 0)

    def test_unrecorded_publication_rejected(self):

        self.publish(record=False)

        with self.assertRaises(ArchiveLocationConflict):
            self.register()

        self.assertEqual(self.archive_count(), 0)

    def test_review_operation_rejected(self):

        self.publish()

        record_review(
            self.db,
            self.operation_id,
            "Operator review required",
        )

        with self.assertRaises(ArchiveLocationConflict):
            self.register()

    def test_missing_final_archive_rejected(self):

        self.publish()

        self.final.rename(
            self.destination / "held.mp4"
        )

        with self.assertRaises(ArchiveLocationConflict):
            self.register()

    def test_corrupted_archive_rejected(self):

        self.publish()

        self.final.write_bytes(
            b"x" * len(self.data)
        )

        with self.assertRaises(ArchiveLocationConflict):
            self.register()

    def test_wrong_volume_rejected(self):

        self.publish()

        self.db.execute(
            """
            UPDATE storage_volumes
            SET filesystem_uuid = 'wrong-uuid'
            WHERE volume_id = 'archive'
            """
        )
        self.db.commit()

        with self.assertRaises(ArchiveAssessmentError):
            self.register()

    def test_destination_belongs_to_another_recording(self):

        published = self.publish()

        self.insert_location(
            published.published_snapshot,
            recording_id=self.other_recording_id,
        )

        with self.assertRaises(ArchiveLocationConflict):
            self.register()

    def test_existing_location_snapshot_mismatch(self):

        published = self.publish()

        snapshot = replace(
            published.published_snapshot,
            inode=999,
        )

        self.insert_location(snapshot)

        with self.assertRaises(ArchiveLocationConflict):
            self.register()

    def test_historical_destination_rejected(self):

        published = self.publish()

        self.insert_location(
            published.published_snapshot,
            ended_at="2026-12-28T18:00:00Z",
        )

        with self.assertRaises(ArchiveLocationConflict):
            self.register()

    def test_other_active_location_on_same_volume(self):

        published = self.publish()

        self.insert_location(
            published.published_snapshot,
            path="other-copy.mp4",
        )

        with self.assertRaises(ArchiveLocationConflict):
            self.register()

    def test_inactive_original_location_rejected(self):

        self.publish()
        self.end_original_location()

        with self.assertRaises(ArchiveLocationConflict):
            self.register()

    def test_existing_registration_after_source_location_ended(self):

        self.publish()

        first = self.register()

        self.end_original_location()

        second = self.register()

        self.assertEqual(second.status, "UNCHANGED")
        self.assertEqual(
            first.location_id, second.location_id
        )

    def test_recording_content_identity_changed(self):

        self.publish()

        self.db.execute(
            """
            UPDATE recordings
            SET sha256 = ?
            WHERE recording_id = ?
            """,
            ("b" * 64, self.recording_id),
        )
        self.db.commit()

        with self.assertRaises(ArchiveLocationConflict):
            self.register()

    def test_content_size_changed(self):

        self.publish()

        self.db.execute(
            """
            UPDATE contents
            SET size_bytes = size_bytes + 1
            WHERE sha256 = ?
            """,
            (self.identity.sha256,),
        )
        self.db.commit()

        with self.assertRaises(ArchiveLocationConflict):
            self.register()

    def test_journal_changes_before_transaction(self):

        self.publish()

        def change_journal(db, handle, operation_id):

            assessment = assess_archive_operation(
                db, handle, operation_id
            )

            record_review(
                db,
                operation_id,
                "Simulated journal change",
            )

            return assessment

        with patch(
            MODULE + ".assess_archive_operation",
            side_effect=change_journal,
        ):
            with self.assertRaises(
                ArchiveLocationConflict
            ):
                self.register()

        self.assertEqual(self.archive_count(), 0)

    def test_destination_changes_before_transaction(self):

        self.publish()

        def change_destination(db, handle, operation_id):

            assessment = assess_archive_operation(
                db, handle, operation_id
            )

            db.execute(
                """
                UPDATE storage_volumes
                SET filesystem_uuid = 'changed-uuid'
                WHERE volume_id = 'archive'
                """
            )
            db.commit()

            return assessment

        with patch(
            MODULE + ".assess_archive_operation",
            side_effect=change_destination,
        ):
            with self.assertRaises(
                ArchiveLocationConflict
            ):
                self.register()

    def test_evidence_changes_before_registration(self):

        self.publish()

        def change_evidence(handle, plan):

            self.final.rename(
                self.destination / "held.mp4"
            )

            return inspect_archive_evidence(
                handle, plan
            )

        with patch(
            MODULE + ".inspect_archive_evidence",
            side_effect=change_evidence,
        ):
            with self.assertRaises(
                ArchiveLocationConflict
            ):
                self.register()

    def test_journal_changes_during_transaction(self):

        self.publish()

        def change_journal(handle, plan):

            evidence = inspect_archive_evidence(
                handle, plan
            )

            self.db.execute(
                """
                INSERT INTO archive_events (
                    operation_id, state, reason
                )
                VALUES (?, 'REVIEW', 'Simulated change')
                """,
                (self.operation_id,),
            )

            return evidence

        with patch(
            MODULE + ".inspect_archive_evidence",
            side_effect=change_journal,
        ):
            with self.assertRaises(
                ArchiveLocationConflict
            ):
                self.register()

        self.assertEqual(self.archive_count(), 0)

        self.assertEqual(
            self.db.execute(
                "SELECT COUNT(*) FROM archive_events"
            ).fetchone()[0],
            3,
        )

    def test_volume_identity_changes_during_transaction(self):

        self.publish()

        def change_destination(handle, plan):

            evidence = inspect_archive_evidence(
                handle, plan
            )

            self.db.execute(
                """
                UPDATE storage_volumes
                SET filesystem_uuid = 'changed-uuid'
                WHERE volume_id = 'archive'
                """
            )

            return evidence

        with patch(
            MODULE + ".inspect_archive_evidence",
            side_effect=change_destination,
        ):
            with self.assertRaises(
                ArchiveLocationConflict
            ):
                self.register()

        value = self.db.execute(
            """
            SELECT filesystem_uuid
            FROM storage_volumes
            WHERE volume_id = 'archive'
            """
        ).fetchone()[0]

        self.assertEqual(value, "test-uuid")

    def test_volume_removed_during_registration(self):

        self.publish()

        def remove_volume(handle, plan):

            evidence = inspect_archive_evidence(
                handle, plan
            )

            self.inspector.return_value = VolumeReport(
                VolumeState.NOT_MOUNTED,
                "Removed volume",
            )

            return evidence

        with patch(
            MODULE + ".inspect_archive_evidence",
            side_effect=remove_volume,
        ):
            with self.assertRaises(VolumeAccessError):
                self.register()

        self.assertEqual(self.archive_count(), 0)

    def test_insert_failure_rolls_back(self):

        self.publish()

        self.db.execute("""
            CREATE TRIGGER reject_archive_location
            BEFORE INSERT ON recording_locations
            WHEN NEW.volume_id = 'archive'
            BEGIN
                SELECT RAISE(ABORT, 'Simulated failure');
            END
        """)
        self.db.commit()

        with self.assertRaises(sqlite3.IntegrityError):
            self.register()

        self.assertEqual(self.archive_count(), 0)
        self.assertFalse(self.db.in_transaction)

        self.db.execute(
            "DROP TRIGGER reject_archive_location"
        )
        self.db.commit()

        result = self.register()

        self.assertEqual(result.status, "CREATED")

    def test_registration_persists_after_reopening(self):

        self.publish()

        first = self.register()

        database = self.root / "persistent.db"

        with closing(connect_catalog(database)) as db:
            self.db.backup(db)

        with closing(connect_catalog(database)) as db:

            initialize_catalog(db)

            second = self.register(db)

            self.assertEqual(
                second.status, "UNCHANGED"
            )
            self.assertEqual(
                first.location_id,
                second.location_id,
            )

    def test_concurrent_registration_creates_one_location(self):

        self.publish()

        database = self.root / "concurrent.db"

        with closing(connect_catalog(database)) as db:
            self.db.backup(db)

        barrier = Barrier(2)

        def worker():

            with closing(connect_catalog(database)) as db:

                barrier.wait(timeout=10)

                return self.register(db)

        with ThreadPoolExecutor(max_workers=2) as pool:

            tasks = [
                pool.submit(worker),
                pool.submit(worker),
            ]

            results = [
                task.result(timeout=15)
                for task in tasks
            ]

        self.assertEqual(
            {result.status for result in results},
            {"CREATED", "UNCHANGED"},
        )

        self.assertEqual(
            results[0].location_id,
            results[1].location_id,
        )

        with closing(connect_catalog(database)) as db:

            count = db.execute(
                """
                SELECT COUNT(*)
                FROM recording_locations
                WHERE volume_id = 'archive'
                AND ended_at IS NULL
                """
            ).fetchone()[0]

            self.assertEqual(count, 1)

    def test_active_transaction_rejected(self):

        self.publish()
        self.db.execute("BEGIN")

        try:
            with self.assertRaises(ValueError):
                self.register()
        finally:
            self.db.rollback()

    def test_protected_handle_required(self):

        with self.assertRaises(ValueError):

            register_archive_location(
                self.db,
                None,
                self.operation_id,
            )


if __name__ == "__main__":
    unittest.main()