"""Tests for transactional archive cleanup authorization."""

import sqlite3
import tempfile
import unittest

from contextlib import closing
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
from uuid import uuid4

from wildlife_station.ingestion.file_snapshot import FileSnapshot

from wildlife_station.storage.catalog_store import (
    connect_catalog, initialize_catalog,
)

from wildlife_station.storage.catalog_registration import (
    register_volume, register_recording,
)

from wildlife_station.storage.content_identity import (
    ContentIdentity,
)

from wildlife_station.storage.archive_journal import plan_archive

from wildlife_station.storage.archive_evidence import (
    ArchiveEvidence, FileEvidence, EvidenceState,
)

from wildlife_station.storage.archive_cleanup_policy import (
    ArchiveCleanupAction, ArchiveCleanupState,
)

from wildlife_station.storage import archive_cleanup_store as module

from wildlife_station.storage.archive_cleanup_store import (
    ArchiveCleanupStoreError,
    CleanupWriteStatus,
    inspect_archive_cleanup,
    authorize_archive_cleanup,
    complete_archive_cleanup,
)

from wildlife_station.storage.volume_access import VerifiedVolumeHandle


class ArchiveCleanupStoreTests(unittest.TestCase):

    def setUp(self):

        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)

        self.path = Path(temporary.name) / "catalog.db"
        self.db = connect_catalog(self.path)
        self.addCleanup(self.db.close)

        initialize_catalog(self.db)

        for volume in ("incoming", "archive"):

            register_volume(
                self.db, volume, volume, f"{volume}-uuid"
            )

        self.digest = "a" * 64

        registration = register_recording(
            self.db,
            volume_id="incoming",
            camera_id="umbra",
            relative_path="recording.mp4",
            identity=ContentIdentity(
                sha256=self.digest,
                snapshot=FileSnapshot(
                    1, 10, 100, 1000, 1000
                ),
            ),
        )

        record = plan_archive(
            self.db,
            operation_id=str(uuid4()),
            recording_id=registration.recording_id,
            destination_volume_id="archive",
            destination_filename="recording.mp4",
        )

        self.plan = record.plan
        self.operation_id = record.plan.operation_id

        self.published = FileSnapshot(
            2, 20, 100, 2000, 3000
        )

        with self.db:

            event = self.db.execute(
                """
                INSERT INTO archive_events (
                    operation_id, state, reason,
                    verified_sha256, device, inode,
                    size_bytes, mtime_ns, ctime_ns
                )
                VALUES (?, 'PUBLISHED', 'Test publication',
                        ?, 2, 20, 100, 2000, 3000)
                """,
                (self.operation_id, self.digest),
            )

            location = self.db.execute(
                """
                INSERT INTO recording_locations (
                    recording_id, volume_id, relative_path,
                    device, inode, size_bytes, mtime_ns, ctime_ns
                )
                VALUES (?, 'archive', 'recording.mp4',
                        2, 20, 100, 2000, 3000)
                """,
                (registration.recording_id,),
            )

        self.event_id = event.lastrowid
        self.location_id = location.lastrowid

        self.report = SimpleNamespace(
            mount=SimpleNamespace(
                device=(2, 0), mount_id=20
            ),
            identity=SimpleNamespace(
                filesystem_uuid="archive-uuid",
                topology=SimpleNamespace(device=(2, 0)),
            ),
        )

        self.handle = Mock(spec=VerifiedVolumeHandle)
        self.handle.revalidate.return_value = self.report

        self.pair = ArchiveEvidence(
            temporary=FileEvidence(
                self.plan.temporary_name,
                EvidenceState.VERIFIED,
                "Verified temporary file",
                self.published,
                self.digest,
                2,
            ),
            final=FileEvidence(
                "recording.mp4",
                EvidenceState.VERIFIED,
                "Verified final file",
                self.published,
                self.digest,
                2,
            ),
        )

        self.cleaned = replace(
            self.published, ctime_ns=4000
        )

        self.removed = ArchiveEvidence(
            temporary=FileEvidence(
                self.plan.temporary_name,
                EvidenceState.MISSING,
                "Temporary link removed",
            ),
            final=replace(
                self.pair.final,
                link_count=1,
                snapshot=self.cleaned,
            ),
        )

        patcher = patch.object(
            module,
            "inspect_archive_evidence",
            return_value=self.pair,
        )

        self.inspector = patcher.start()
        self.addCleanup(patcher.stop)

    def inspect(self):

        return inspect_archive_cleanup(
            self.db, self.handle, self.operation_id
        )

    def authorize(self):

        return authorize_archive_cleanup(
            self.db, self.handle, self.operation_id
        )

    def rows(self):

        return self.db.execute(
            "SELECT * FROM archive_cleanup_state"
        ).fetchall()

    def test_initial_inspection_is_read_only(self):

        changes = self.db.total_changes
        observation = self.inspect()

        self.assertEqual(
            observation.decision.action,
            ArchiveCleanupAction.AUTHORIZE,
        )

        self.assertIsNone(observation.authorization)
        self.assertEqual(self.db.total_changes, changes)
        self.assertFalse(self.db.in_transaction)

    def test_authorization_created(self):

        result = self.authorize()

        self.assertEqual(
            result.status, CleanupWriteStatus.CREATED
        )

        self.assertEqual(
            result.authorization.state,
            ArchiveCleanupState.AUTHORIZED,
        )

        self.assertEqual(
            result.authorization.location_id,
            self.location_id,
        )

        self.assertEqual(len(self.rows()), 1)

    def test_after_authorization_removal_is_allowed(self):

        self.authorize()

        self.assertEqual(
            self.inspect().decision.action,
            ArchiveCleanupAction.REMOVE_TEMPORARY,
        )

    def test_authorization_retry_is_idempotent(self):

        first = self.authorize()
        changes = self.db.total_changes

        second = self.authorize()

        self.assertEqual(
            second.status, CleanupWriteStatus.UNCHANGED
        )

        self.assertEqual(
            first.authorization, second.authorization
        )

        self.assertEqual(self.db.total_changes, changes)

    def test_authorization_survives_reopen(self):

        expected = self.authorize().authorization

        with closing(connect_catalog(self.path)) as db:

            observation = inspect_archive_cleanup(
                db, self.handle, self.operation_id
            )

            self.assertEqual(
                observation.authorization, expected
            )

    def test_unauthorized_removal_rejected(self):

        self.inspector.return_value = self.removed

        with self.assertRaises(ArchiveCleanupStoreError):

            self.authorize()

        self.assertEqual(self.rows(), [])

    def test_authorized_removal_can_be_recovered(self):

        first = self.authorize()

        self.inspector.return_value = self.removed

        observation = self.inspect()

        self.assertEqual(
            observation.decision.action,
            ArchiveCleanupAction.VERIFY_REMOVED,
        )

        retry = self.authorize()

        self.assertEqual(
            retry.status, CleanupWriteStatus.UNCHANGED
        )

        self.assertEqual(
            retry.authorization, first.authorization
        )

    def test_completed_state_can_be_restored(self):

        self.authorize()

        with self.db:

            self.db.execute(
                """
                UPDATE archive_cleanup_state
                SET state = 'COMPLETE',
                    final_ctime_ns = 4000,
                    completed_at = '2026-12-30T12:00:00Z'
                """
            )

            self.db.execute(
                """
                UPDATE recording_locations SET ctime_ns = 4000
                WHERE location_id = ?
                """,
                (self.location_id,),
            )

        self.inspector.return_value = self.removed

        observation = self.inspect()

        self.assertEqual(
            observation.decision.action,
            ArchiveCleanupAction.CONFIRM_COMPLETE,
        )

        self.assertEqual(
            observation.authorization.final_snapshot,
            self.cleaned,
        )

    def test_wrong_volume_rejected_before_inspection(self):

        self.report.identity.filesystem_uuid = "wrong-uuid"

        with self.assertRaises(ArchiveCleanupStoreError):

            self.authorize()

        self.inspector.assert_not_called()
        self.assertEqual(self.rows(), [])

    def test_missing_location_rejected(self):

        with self.db:

            self.db.execute(
                "DELETE FROM recording_locations WHERE location_id = ?",
                (self.location_id,),
            )

        with self.assertRaises(ArchiveCleanupStoreError):

            self.authorize()

        self.assertEqual(self.rows(), [])

    def test_ended_location_rejected(self):

        with self.db:

            self.db.execute(
                """
                UPDATE recording_locations
                SET ended_at = '2026-12-30T12:00:00Z'
                WHERE location_id = ?
                """,
                (self.location_id,),
            )

        with self.assertRaises(ArchiveCleanupStoreError):

            self.authorize()

        self.assertEqual(self.rows(), [])

    def test_conflicting_location_snapshot_rejected(self):

        with self.db:

            self.db.execute(
                """
                UPDATE recording_locations SET inode = 99
                WHERE location_id = ?
                """,
                (self.location_id,),
            )

        with self.assertRaises(ArchiveCleanupStoreError):

            self.authorize()

        self.assertEqual(self.rows(), [])

    def test_unknown_operation_rejected(self):

        with self.assertRaises(ArchiveCleanupStoreError):

            authorize_archive_cleanup(
                self.db, self.handle, str(uuid4())
            )

    def test_stale_authorization_rejected(self):

        self.authorize()

        with self.db:

            self.db.execute(
                """
                INSERT INTO archive_events (
                    operation_id, state, reason,
                    verified_sha256, device, inode,
                    size_bytes, mtime_ns, ctime_ns
                )
                VALUES (?, 'PUBLISHED', 'New event',
                        ?, 2, 20, 100, 2000, 3000)
                """,
                (self.operation_id, self.digest),
            )

        self.assertEqual(
            self.inspect().decision.action,
            ArchiveCleanupAction.REVIEW,
        )

        with self.assertRaises(ArchiveCleanupStoreError):

            self.authorize()

    def test_unstable_evidence_prevents_authorization(self):

        self.inspector.return_value = replace(
            self.pair,
            final=replace(
                self.pair.final,
                state=EvidenceState.CHANGED,
            ),
        )

        self.assertEqual(
            self.inspect().decision.action,
            ArchiveCleanupAction.WAIT,
        )

        with self.assertRaises(ArchiveCleanupStoreError):

            self.authorize()

        self.assertEqual(self.rows(), [])

    def test_failed_authorization_verification_rolls_back(self):

        with patch.object(
            module,
            "_read_authorization",
            side_effect=(None, None),
        ):

            with self.assertRaises(ArchiveCleanupStoreError):

                self.authorize()

        self.assertEqual(self.rows(), [])
        self.assertFalse(self.db.in_transaction)

    def test_read_only_inspection_allowed(self):

        self.db.execute("PRAGMA query_only = ON")

        observation = self.inspect()

        self.assertEqual(
            observation.decision.action,
            ArchiveCleanupAction.AUTHORIZE,
        )

    def test_read_only_authorization_rejected(self):

        self.db.execute("PRAGMA query_only = ON")

        with self.assertRaises(ValueError):

            self.authorize()

    def test_active_transaction_rejected(self):

        self.db.execute("BEGIN")

        try:

            with self.assertRaises(ValueError):

                self.inspect()

            with self.assertRaises(ValueError):

                self.authorize()

            self.assertTrue(self.db.in_transaction)

        finally:

            self.db.rollback()

    def test_catalog_integrity(self):

        self.authorize()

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


    def complete(self):

        return complete_archive_cleanup(
            self.db,
            self.handle,
            self.operation_id,
        )

    def location_ctime(self):

        return self.db.execute(
            """
            SELECT ctime_ns FROM recording_locations
            WHERE location_id = ?
            """,
            (self.location_id,),
        ).fetchone()[0]

    def prepare_completion(self):

        self.authorize()
        self.inspector.return_value = self.removed

    def test_completion_updates_location_and_state(self):

        self.prepare_completion()

        with patch.object(
            module,
            "synchronize_removed_archive",
            return_value=self.removed,
        ) as sync:

            result = self.complete()

        sync.assert_called_once()

        self.assertEqual(
            result.status, CleanupWriteStatus.COMPLETED
        )

        self.assertEqual(
            result.authorization.state,
            ArchiveCleanupState.COMPLETE,
        )

        self.assertEqual(self.location_ctime(), 4000)

        self.assertEqual(
            self.inspect().decision.action,
            ArchiveCleanupAction.CONFIRM_COMPLETE,
        )

    def test_completion_preserves_original_and_journal(self):

        before_source = self.db.execute(
            """
            SELECT * FROM recording_locations
            WHERE volume_id = 'incoming'
            """
        ).fetchall()

        before_events = self.db.execute(
            "SELECT * FROM archive_events"
        ).fetchall()

        self.prepare_completion()

        with patch.object(
            module,
            "synchronize_removed_archive",
            return_value=self.removed,
        ):

            self.complete()

        self.assertEqual(
            self.db.execute(
                """
                SELECT * FROM recording_locations
                WHERE volume_id = 'incoming'
                """
            ).fetchall(),
            before_source,
        )

        self.assertEqual(
            self.db.execute(
                "SELECT * FROM archive_events"
            ).fetchall(),
            before_events,
        )

    def test_completion_without_authorization_rejected(self):

        self.inspector.return_value = self.removed

        with self.assertRaises(ArchiveCleanupStoreError):

            self.complete()

        self.assertEqual(self.rows(), [])
        self.assertEqual(self.location_ctime(), 3000)

    def test_completion_before_removal_rejected(self):

        self.authorize()

        with self.assertRaises(ArchiveCleanupStoreError):

            self.complete()

        self.assertEqual(self.location_ctime(), 3000)

    def test_completion_retry_is_idempotent(self):

        self.prepare_completion()

        with patch.object(
            module,
            "synchronize_removed_archive",
            return_value=self.removed,
        ) as sync:

            first = self.complete()

            changes = self.db.total_changes

            second = self.complete()

        sync.assert_called_once()

        self.assertEqual(
            second.status, CleanupWriteStatus.UNCHANGED
        )

        self.assertEqual(
            first.authorization, second.authorization
        )

        self.assertEqual(self.db.total_changes, changes)

    def test_failed_synchronization_preserves_authorization(self):

        self.prepare_completion()

        before = self.rows()

        with patch.object(
            module,
            "synchronize_removed_archive",
            side_effect=module.ArchiveCleanupDurabilityError(
                "Simulated synchronization failure"
            ),
        ):

            with self.assertRaises(ArchiveCleanupStoreError):

                self.complete()

        self.assertEqual(self.rows(), before)
        self.assertEqual(self.location_ctime(), 3000)
        self.assertFalse(self.db.in_transaction)

    def test_changed_durability_evidence_rejected(self):

        self.prepare_completion()

        before = self.rows()

        with patch.object(
            module,
            "synchronize_removed_archive",
            return_value=self.pair,
        ):

            with self.assertRaises(ArchiveCleanupStoreError):

                self.complete()

        self.assertEqual(self.rows(), before)
        self.assertEqual(self.location_ctime(), 3000)

    def test_failure_after_updates_rolls_back_both(self):

        self.prepare_completion()

        before = self.rows()

        self.inspector.side_effect = (
            self.removed,
            self.pair,
        )

        with patch.object(
            module,
            "synchronize_removed_archive",
            return_value=self.removed,
        ):

            with self.assertRaises(ArchiveCleanupStoreError):

                self.complete()

        self.assertEqual(self.rows(), before)
        self.assertEqual(self.location_ctime(), 3000)
        self.assertFalse(self.db.in_transaction)

    def test_sql_failure_rolls_back_location_update(self):

        self.prepare_completion()

        before = self.rows()

        with self.db:

            self.db.execute(
                """
                CREATE TRIGGER fail_completion
                BEFORE UPDATE ON archive_cleanup_state
                BEGIN
                    SELECT RAISE(ABORT, 'Simulated SQL failure');
                END
                """
            )

        with patch.object(
            module,
            "synchronize_removed_archive",
            return_value=self.removed,
        ):

            with self.assertRaises(sqlite3.IntegrityError):

                self.complete()

        self.assertEqual(self.rows(), before)
        self.assertEqual(self.location_ctime(), 3000)
        self.assertFalse(self.db.in_transaction)

    def test_completion_survives_reopen(self):

        self.prepare_completion()

        with patch.object(
            module,
            "synchronize_removed_archive",
            return_value=self.removed,
        ):

            expected = self.complete().authorization

        with closing(connect_catalog(self.path)) as db:

            observation = inspect_archive_cleanup(
                db, self.handle, self.operation_id
            )

            self.assertEqual(
                observation.authorization, expected
            )

            self.assertEqual(
                observation.decision.action,
                ArchiveCleanupAction.CONFIRM_COMPLETE,
            )

    def test_completion_with_unchanged_ctime_allowed(self):

        self.authorize()

        evidence = replace(
            self.removed,
            final=replace(
                self.removed.final,
                snapshot=self.published,
            ),
        )

        self.inspector.return_value = evidence

        with patch.object(
            module,
            "synchronize_removed_archive",
            return_value=evidence,
        ):

            result = self.complete()

        self.assertEqual(
            result.status, CleanupWriteStatus.COMPLETED
        )

        self.assertEqual(self.location_ctime(), 3000)

    def test_read_only_completion_rejected(self):

        self.prepare_completion()

        self.db.execute("PRAGMA query_only = ON")

        with self.assertRaises(ValueError):

            self.complete()


if __name__ == "__main__":
    unittest.main()
