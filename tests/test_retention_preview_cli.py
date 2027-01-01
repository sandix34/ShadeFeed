import sqlite3
import unittest

from contextlib import closing
from dataclasses import replace

import test_archive_execution as fixture

from wildlife_station.ingestion.file_snapshot import inspect_file
from wildlife_station.storage.archive_cleanup_execution import (
    execute_archive_cleanup_step,
)
from wildlife_station.storage.volume_access import open_verified_volume
from wildlife_station.storage.volume_guard import VolumeState
from wildlife_station.storage.retention_preview_cli import (
    open_catalog_readonly,
    archive_timestamp,
    read_catalog_rows,
    archive_matches,
)


class RetentionPreviewTests(unittest.TestCase):

    def setUp(self):
        self.f = fixture.ArchiveExecutionTests(
            "test_complete_execution"
        )
        self.addCleanup(self.f.doCleanups)
        self.f.setUp()

    def catalog_row(self):
        with closing(open_catalog_readonly(self.f.database)) as db:
            return read_catalog_rows(db)[self.f.path.name]

    def finish(self):
        for _ in range(3):
            result = self.f.execute()

        self.assertTrue(result.complete)

        for _ in range(4):
            with open_verified_volume(self.f.spec) as handle:
                cleanup = execute_archive_cleanup_step(
                    self.f.db, handle, self.f.operation_id
                )
            if cleanup.complete:
                break

        self.assertTrue(cleanup.complete)

    def test_catalog_is_read_only(self):
        with closing(open_catalog_readonly(self.f.database)) as db:
            self.assertEqual(
                db.execute("PRAGMA query_only").fetchone()[0], 1
            )
            with self.assertRaises(sqlite3.OperationalError):
                db.execute("CREATE TABLE forbidden (id INTEGER)")

    def test_writable_catalog_rejected(self):
        with self.assertRaises(ValueError):
            read_catalog_rows(self.f.db)

    def test_missing_catalog_not_created(self):
        path = self.f.root / "missing.db"
        with self.assertRaises(FileNotFoundError):
            open_catalog_readonly(path)
        self.assertFalse(path.exists())

    def test_planned_archive_not_confirmed(self):
        self.assertFalse(archive_matches(
            self.catalog_row(), self.f.snapshot,
            self.f.spec, self.f.report,
        ))

    def test_completed_archive_confirmed(self):
        self.finish()
        row = self.catalog_row()

        self.assertTrue(archive_matches(
            row, self.f.snapshot, self.f.spec, self.f.report
        ))
        self.assertIsNotNone(archive_timestamp(row["completed_at"]))

    def test_changed_original_rejected(self):
        self.finish()
        self.f.path.write_bytes(b"modified source")

        self.assertFalse(archive_matches(
            self.catalog_row(), inspect_file(self.f.path),
            self.f.spec, self.f.report,
        ))

    def test_changed_archive_rejected(self):
        self.finish()
        self.f.final_file.write_bytes(b"modified archive")

        self.assertFalse(archive_matches(
            self.catalog_row(), self.f.snapshot,
            self.f.spec, self.f.report,
        ))

    def test_unavailable_volume_rejected(self):
        self.finish()
        report = replace(
            self.f.report, state=VolumeState.NOT_MOUNTED
        )

        self.assertFalse(archive_matches(
            self.catalog_row(), self.f.snapshot,
            self.f.spec, report,
        ))

    def test_invalid_archive_timestamps(self):
        for value in (None, "", "invalid", "2027-01-01"):
            with self.subTest(value=value):
                self.assertIsNone(archive_timestamp(value))

        self.assertIsNotNone(
            archive_timestamp("2027-01-01T12:00:00Z")
        )


if __name__ == "__main__":
    unittest.main()
