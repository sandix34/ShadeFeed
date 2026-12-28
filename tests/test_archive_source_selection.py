"""Tests for explicit archive source location selection."""

import unittest

from uuid import uuid4

from wildlife_station.ingestion.file_snapshot import FileSnapshot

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
)
from wildlife_station.storage.archive_journal import (
    ArchiveJournalConflict,
    plan_archive,
)


class ArchiveSourceSelectionTests(unittest.TestCase):

    def setUp(self):

        self.db = connect_catalog(":memory:")
        self.addCleanup(self.db.close)

        initialize_catalog(self.db)

        for volume_id in (
            "incoming",
            "archive",
            "backup",
        ):
            register_volume(
                self.db,
                volume_id,
                volume_id,
                f"{volume_id}-uuid",
            )

        original = register_recording(
            self.db,
            volume_id="incoming",
            camera_id="umbra",
            relative_path="video.mp4",
            identity=ContentIdentity(
                "a" * 64,
                FileSnapshot(
                    1, 10, 100, 1000, 1000
                ),
            ),
        )

        other = register_recording(
            self.db,
            volume_id="incoming",
            camera_id="umbra",
            relative_path="other.mp4",
            identity=ContentIdentity(
                "b" * 64,
                FileSnapshot(
                    1, 11, 100, 1000, 1000
                ),
            ),
        )

        self.recording_id = original.recording_id
        self.other_recording_id = other.recording_id

        self.location_id = self.db.execute(
            """
            SELECT location_id
            FROM recording_locations
            WHERE recording_id = ?
            """,
            (self.recording_id,),
        ).fetchone()[0]

        self.other_location_id = self.db.execute(
            """
            SELECT location_id
            FROM recording_locations
            WHERE recording_id = ?
            """,
            (self.other_recording_id,),
        ).fetchone()[0]

        self.operation_id = str(uuid4())

    def plan(self, **overrides):

        arguments = {
            "operation_id": self.operation_id,
            "recording_id": self.recording_id,
            "destination_volume_id": "archive",
            "destination_filename": "video.mp4",
        }

        arguments.update(overrides)

        return plan_archive(
            self.db,
            **arguments,
        )

    def add_active_copy(self, volume_id="backup"):

        # Allow multiple volumes in this isolated test catalog
        # while the production schema remains at version 3.

        columns = [
            row[2]
            for row in self.db.execute(
                "PRAGMA index_info(idx_current_recording)"
            )
        ]

        if columns == ["recording_id"]:

            self.db.execute(
                "DROP INDEX idx_current_recording"
            )

            self.db.execute(
                """
                CREATE UNIQUE INDEX idx_current_recording
                ON recording_locations (
                    recording_id,
                    volume_id
                )
                WHERE ended_at IS NULL
                """
            )

        cursor = self.db.execute(
            """
            INSERT INTO recording_locations (
                recording_id,
                volume_id,
                relative_path,
                device,
                inode,
                size_bytes,
                mtime_ns,
                ctime_ns
            )
            VALUES (?, ?, 'copy.mp4', 2, 20, 100, 2000, 2000)
            """,
            (
                self.recording_id,
                volume_id,
            ),
        )

        self.db.commit()

        return cursor.lastrowid

    def test_single_source_selected_implicitly(self):

        result = self.plan()

        self.assertEqual(
            result.plan.source_location_id,
            self.location_id,
        )

    def test_single_source_selected_explicitly(self):

        result = self.plan(
            source_location_id=self.location_id
        )

        self.assertEqual(
            result.plan.source_location_id,
            self.location_id,
        )

    def test_invalid_source_identifiers_rejected(self):

        for value in (0, -1, True, 1.5, "1"):

            with self.subTest(value=value):

                with self.assertRaises(ValueError):

                    self.plan(
                        source_location_id=value
                    )

    def test_unknown_source_location_rejected(self):

        with self.assertRaises(ArchiveJournalConflict):

            self.plan(
                source_location_id=999
            )

    def test_source_for_another_recording_rejected(self):

        with self.assertRaises(ArchiveJournalConflict):

            self.plan(
                source_location_id=self.other_location_id
            )

    def test_inactive_source_location_rejected(self):

        backup_id = self.add_active_copy()

        self.db.execute(
            """
            UPDATE recording_locations
            SET ended_at = '2026-12-28T17:00:00Z'
            WHERE location_id = ?
            """,
            (self.location_id,),
        )
        self.db.commit()

        with self.assertRaises(ArchiveJournalConflict):

            self.plan(
                source_location_id=self.location_id
            )

        result = self.plan()

        self.assertEqual(
            result.plan.source_location_id,
            backup_id,
        )

    def test_multiple_active_sources_require_selection(self):

        self.add_active_copy()

        with self.assertRaises(ArchiveJournalConflict):
            self.plan()

    def test_original_selected_among_multiple_sources(self):

        self.add_active_copy()

        result = self.plan(
            source_location_id=self.location_id
        )

        self.assertEqual(
            result.plan.source_volume_id,
            "incoming",
        )
        self.assertEqual(
            result.plan.source_location_id,
            self.location_id,
        )

    def test_backup_selected_among_multiple_sources(self):

        backup_id = self.add_active_copy()

        result = self.plan(
            source_location_id=backup_id
        )

        self.assertEqual(
            result.plan.source_volume_id,
            "backup",
        )
        self.assertEqual(
            result.plan.source_location_id,
            backup_id,
        )
        self.assertEqual(
            result.plan.source_relative_path,
            "copy.mp4",
        )

    def test_existing_plan_reuses_original_selection(self):

        first = self.plan()

        self.add_active_copy()

        second = self.plan()

        self.assertEqual(first, second)

        self.assertEqual(
            self.db.execute(
                "SELECT COUNT(*) FROM archive_operations"
            ).fetchone()[0],
            1,
        )

        self.assertEqual(
            self.db.execute(
                "SELECT COUNT(*) FROM archive_events"
            ).fetchone()[0],
            1,
        )

    def test_existing_plan_cannot_switch_source(self):

        self.plan()

        backup_id = self.add_active_copy()

        with self.assertRaises(ArchiveJournalConflict):

            self.plan(
                source_location_id=backup_id
            )

    def test_same_source_volume_rejected(self):

        with self.assertRaises(ArchiveJournalConflict):

            self.plan(
                destination_volume_id="incoming",
                destination_filename="different.mp4",
            )

    def test_destination_occupied_by_other_recording(self):

        register_recording(
            self.db,
            volume_id="archive",
            camera_id="umbra",
            relative_path="video.mp4",
            identity=ContentIdentity(
                "c" * 64,
                FileSnapshot(
                    2, 30, 100, 3000, 3000
                ),
            ),
        )

        with self.assertRaises(ArchiveJournalConflict):
            self.plan()

    def test_historical_destination_requires_review(self):

        previous = register_recording(
            self.db,
            volume_id="archive",
            camera_id="umbra",
            relative_path="video.mp4",
            identity=ContentIdentity(
                "c" * 64,
                FileSnapshot(
                    2, 30, 100, 3000, 3000
                ),
            ),
        )

        self.db.execute(
            """
            UPDATE recording_locations
            SET ended_at = '2026-12-28T17:00:00Z'
            WHERE recording_id = ?
            """,
            (previous.recording_id,),
        )
        self.db.commit()

        with self.assertRaises(ArchiveJournalConflict):
            self.plan()

    def test_existing_copy_on_destination_volume(self):

        self.add_active_copy("archive")

        with self.assertRaises(ArchiveJournalConflict):

            self.plan(
                source_location_id=self.location_id,
                destination_filename="different.mp4",
            )


if __name__ == "__main__":
    unittest.main()