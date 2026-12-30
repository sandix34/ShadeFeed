"""Tests for transactional discovery cursor persistence."""

import sqlite3
import tempfile
import unittest

from contextlib import closing
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from wildlife_station.storage.catalog_store import (
    connect_catalog,
    initialize_catalog,
)

from wildlife_station.storage.catalog_registration import (
    register_volume,
)

from wildlife_station.storage.archive_discovery import (
    ArchiveDiscoveryCursor,
)

from wildlife_station.storage.archive_discovery_store import (
    ArchiveDiscoveryScope,
    ArchiveDiscoveryStoreError,
    DiscoveryCursorWriteStatus,
    load_archive_discovery_cursor,
    save_archive_discovery_cursor,
)


class ArchiveDiscoveryStoreTests(unittest.TestCase):

    def setUp(self):

        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)

        self.path = Path(temporary.name) / "catalog.db"
        self.db = connect_catalog(self.path)
        self.addCleanup(self.db.close)

        initialize_catalog(self.db)

        for volume in ("incoming", "archive", "secondary"):

            register_volume(
                self.db, volume, volume, f"{volume}-uuid"
            )

        self.root = Path("/srv/shadefeed/umbra/incoming")

        self.scope = ArchiveDiscoveryScope(
            source_id=str(uuid4()),
            source_volume_id="incoming",
            destination_volume_id="archive",
            camera_id="umbra",
            incoming_root=self.root,
        )

        self.first = ArchiveDiscoveryCursor(
            1, 100, self.root / "first.mp4"
        )

        self.second = ArchiveDiscoveryCursor(
            1, 200, self.root / "second.mp4"
        )

        self.third = ArchiveDiscoveryCursor(
            0, 50, self.root / "third.mp4"
        )

    def save(self, cursor, expected=None, scope=None):

        return save_archive_discovery_cursor(
            self.db,
            self.scope if scope is None else scope,
            cursor,
            expected_cursor=expected,
        )

    def load(self, scope=None):

        return load_archive_discovery_cursor(
            self.db,
            self.scope if scope is None else scope,
        )

    def test_missing_cursor_returns_none(self):

        self.assertIsNone(self.load())
        self.assertFalse(self.db.in_transaction)

    def test_cursor_created(self):

        result = self.save(self.first)

        self.assertEqual(
            result.status,
            DiscoveryCursorWriteStatus.CREATED,
        )
        self.assertEqual(result.cursor, self.first)
        self.assertEqual(self.load(), self.first)

    def test_cursor_updated(self):

        self.save(self.first)

        result = self.save(
            self.second, expected=self.first
        )

        self.assertEqual(
            result.status,
            DiscoveryCursorWriteStatus.UPDATED,
        )
        self.assertEqual(self.load(), self.second)

    def test_cursor_survives_reopen(self):

        self.save(self.first)

        with closing(connect_catalog(self.path)) as db:

            initialize_catalog(db)

            self.assertEqual(
                load_archive_discovery_cursor(db, self.scope),
                self.first,
            )

    def test_identical_update_is_idempotent(self):

        self.save(self.first)
        changes = self.db.total_changes

        result = self.save(self.first)

        self.assertEqual(
            result.status,
            DiscoveryCursorWriteStatus.UNCHANGED,
        )
        self.assertEqual(self.db.total_changes, changes)

    def test_update_retry_is_idempotent(self):

        self.save(self.first)

        self.save(self.second, expected=self.first)

        changes = self.db.total_changes

        result = self.save(self.second, expected=self.first)

        self.assertEqual(
            result.status,
            DiscoveryCursorWriteStatus.UNCHANGED,
        )
        self.assertEqual(self.db.total_changes, changes)

    def test_stale_update_rejected(self):

        self.save(self.first)
        self.save(self.second, expected=self.first)

        with self.assertRaises(ArchiveDiscoveryStoreError):

            self.save(self.third, expected=self.first)

        self.assertEqual(self.load(), self.second)
        self.assertFalse(self.db.in_transaction)

    def test_existing_cursor_cannot_be_overwritten(self):

        self.save(self.first)

        with self.assertRaises(ArchiveDiscoveryStoreError):

            self.save(self.second)

        self.assertEqual(self.load(), self.first)

    def test_missing_expected_cursor_rejected(self):

        with self.assertRaises(ArchiveDiscoveryStoreError):

            self.save(self.second, expected=self.first)

        self.assertIsNone(self.load())

    def test_rotation_to_earlier_cursor_allowed(self):

        self.save(self.second)

        result = self.save(self.third, expected=self.second)

        self.assertEqual(
            result.status,
            DiscoveryCursorWriteStatus.UPDATED,
        )
        self.assertEqual(self.load(), self.third)

    def test_concurrent_connection_conflict(self):

        self.save(self.first)

        with closing(connect_catalog(self.path)) as db:

            observed = load_archive_discovery_cursor(
                db, self.scope
            )

            self.save(self.second, expected=self.first)

            with self.assertRaises(
                ArchiveDiscoveryStoreError
            ):
                save_archive_discovery_cursor(
                    db,
                    self.scope,
                    self.third,
                    expected_cursor=observed,
                )

            self.assertFalse(db.in_transaction)

        self.assertEqual(self.load(), self.second)

    def test_different_scopes_are_independent(self):

        self.save(self.first)

        scopes = (
            replace(self.scope, source_id=str(uuid4())),
            replace(self.scope, camera_id="other-camera"),
            replace(self.scope, source_volume_id="secondary"),
            replace(self.scope, destination_volume_id="secondary"),
        )

        for scope in scopes:

            self.assertIsNone(self.load(scope))
            self.save(self.second, scope=scope)
            self.assertEqual(self.load(scope), self.second)

        self.assertEqual(self.load(), self.first)

    def test_different_root_has_independent_cursor(self):

        self.save(self.first)

        root = Path("/another/incoming")

        scope = replace(self.scope, incoming_root=root)

        cursor = ArchiveDiscoveryCursor(
            1, 100, root / "other.mp4"
        )

        self.assertIsNone(self.load(scope))
        self.save(cursor, scope=scope)
        self.assertEqual(self.load(scope), cursor)
        self.assertEqual(self.load(), self.first)

    def test_invalid_source_identifier_rejected(self):

        for value in ("invalid", "", None):

            with self.subTest(value=value):

                with self.assertRaises(ValueError):

                    replace(self.scope, source_id=value)

    def test_invalid_scope_identifiers_rejected(self):

        for field in (
            "source_volume_id",
            "destination_volume_id",
            "camera_id",
        ):

            for value in ("", " ", "bad\x00value"):

                with self.subTest(field=field, value=value):

                    with self.assertRaises(ValueError):

                        replace(self.scope, **{field: value})

    def test_identical_volumes_rejected(self):

        with self.assertRaises(ValueError):

            replace(
                self.scope,
                destination_volume_id="incoming",
            )

    def test_invalid_roots_rejected(self):

        for root in (
            Path("relative/path"),
            Path("/archive/../incoming"),
            Path("//archive/incoming"),
            Path("/bad\x00root"),
            "/not-a-path-object",
        ):

            with self.subTest(root=root):

                with self.assertRaises(ValueError):

                    replace(self.scope, incoming_root=root)

    def test_unknown_volume_rejected(self):

        scope = replace(
            self.scope,
            destination_volume_id="unknown",
        )

        with self.assertRaises(ArchiveDiscoveryStoreError):

            self.load(scope)

        with self.assertRaises(ArchiveDiscoveryStoreError):

            self.save(self.first, scope=scope)

        self.assertFalse(self.db.in_transaction)

    def test_wrong_cursor_root_rejected(self):

        cursor = ArchiveDiscoveryCursor(
            1, 100, Path("/wrong/first.mp4")
        )

        with self.assertRaises(ValueError):

            self.save(cursor)

    def test_invalid_expected_cursor_rejected(self):

        with self.assertRaises(ValueError):

            self.save(self.first, expected="invalid")

    def test_invalid_cursor_timestamp_rejected(self):

        for timestamp in (-(2**63) - 1, 2**63):

            cursor = ArchiveDiscoveryCursor(
                1, timestamp, self.root / "first.mp4"
            )

            with self.assertRaises(ValueError):

                self.save(cursor)

    def test_null_filename_rejected(self):

        cursor = ArchiveDiscoveryCursor(
            1, 100, self.root / "bad\x00name.mp4"
        )

        with self.assertRaises(ValueError):

            self.save(cursor)

    def test_read_only_loading(self):

        self.save(self.first)

        with closing(sqlite3.connect(
            self.path.as_uri() + "?mode=ro",
            uri=True,
        )) as db:

            db.execute("PRAGMA foreign_keys = ON")
            db.execute("PRAGMA query_only = ON")

            self.assertEqual(
                load_archive_discovery_cursor(db, self.scope),
                self.first,
            )

            self.assertEqual(db.total_changes, 0)
            self.assertFalse(db.in_transaction)

    def test_read_only_write_rejected(self):

        self.db.execute("PRAGMA query_only = ON")

        with self.assertRaises(ValueError):

            self.save(self.first)

        self.assertIsNone(self.load())

    def test_active_transaction_rejected(self):

        self.db.execute("BEGIN")

        try:

            with self.assertRaises(ValueError):

                self.load()

            with self.assertRaises(ValueError):

                self.save(self.first)

            self.assertTrue(self.db.in_transaction)

        finally:

            self.db.rollback()

    def test_invalid_catalog_rejected(self):

        with closing(connect_catalog(":memory:")) as db:

            with self.assertRaises(ValueError):

                load_archive_discovery_cursor(db, self.scope)

    def test_failed_write_verification_rolls_back(self):

        with patch(
            "wildlife_station.storage."
            "archive_discovery_store._read_cursor",
            side_effect=(None, None),
        ):

            with self.assertRaises(
                ArchiveDiscoveryStoreError
            ):
                self.save(self.first)

        self.assertIsNone(self.load())
        self.assertFalse(self.db.in_transaction)

    def test_corrupted_cursor_rejected(self):

        self.save(self.first)

        self.db.execute("PRAGMA ignore_check_constraints = ON")

        with self.db:

            self.db.execute(
                """
                UPDATE archive_discovery_state
                SET cursor_priority = 9
                """
            )

        self.db.execute("PRAGMA ignore_check_constraints = OFF")

        with self.assertRaises(ArchiveDiscoveryStoreError):

            self.load()

        self.assertFalse(self.db.in_transaction)

    def test_catalog_integrity(self):

        self.save(self.first)
        self.save(self.second, expected=self.first)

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


if __name__ == "__main__":
    unittest.main()
