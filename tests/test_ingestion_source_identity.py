"""Tests for persistent ingestion source identity verification."""

import os
import shutil
import sqlite3
import tempfile
import unittest

from contextlib import closing
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from wildlife_station.ingestion.sqlite_store import (
    initialize_database,
)
from wildlife_station.ingestion.transfer_store import (
    initialize_transfer_store,
)
from wildlife_station.ingestion.qualification_store import (
    initialize_qualification_store,
    QUALIFICATION_VERSION,
)
from wildlife_station.storage.block_device import (
    BlockDeviceTopology,
    FilesystemIdentity,
)
from wildlife_station.storage.ingestion_source_identity import (
    IngestionSourceError,
    enroll_ingestion_source,
    open_bound_ingestion,
    _read_anchor,
)


MODULE = "wildlife_station.storage.ingestion_source_identity"


class IngestionSourceIdentityTests(unittest.TestCase):

    def setUp(self):

        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)

        self.root = Path(directory.name)

        self.path = self.root / "ingestion.db"
        self.source_id = str(uuid4())
        self.filesystem_uuid = "test-uuid"

        with closing(sqlite3.connect(self.path)) as db:

            db.execute("PRAGMA journal_mode = WAL")

            initialize_database(db)

            initialize_transfer_store(
                db, "/incoming"
            )

            initialize_qualification_store(db)

            self.insert_qualification(db)
            self.insert_qualification(db)

        info = self.path.stat()

        self.identity = FilesystemIdentity(
            filesystem_uuid=self.filesystem_uuid,
            device_path=Path("/dev/test"),
            topology=BlockDeviceTopology(
                device=(
                    os.major(info.st_dev),
                    os.minor(info.st_dev),
                ),
                disk_device=(8, 0),
                kernel_name="test1",
                disk_name="test",
            ),
        )

        patcher = patch(
            MODULE + ".resolve_filesystem_uuid",
            return_value=self.identity,
        )

        self.resolver = patcher.start()
        self.addCleanup(patcher.stop)

    def insert_qualification(self, db):

        db.execute(
            """
            INSERT INTO qualification_results (
                path, device, inode, size,
                mtime_ns, ctime_ns,
                transfer_evidence,
                received_bytes,
                start_event_id,
                outcome_event_id,
                action,
                plan_reason,
                status,
                result_json,
                qualification_version
            )
            VALUES (
                '/incoming/video.mp4',
                1, 10, 100, 1000, 1000,
                'UNKNOWN', NULL, NULL, NULL,
                'PROBE_AND_DECODE',
                'Synthetic qualification',
                'DECODE_OK', '{}', ?
            )
            """,
            (QUALIFICATION_VERSION,),
        )

        db.commit()

    def enroll(self):

        return enroll_ingestion_source(
            self.path,
            self.filesystem_uuid,
            self.source_id,
        )

    def verify(self, binding):

        with open_bound_ingestion(binding) as db:

            return db.execute(
                "SELECT COUNT(*) FROM qualification_results"
            ).fetchone()[0]

    def test_enrollment_captures_latest_anchor(self):

        binding = self.enroll()

        self.assertEqual(binding.source_id, self.source_id)
        self.assertEqual(binding.database_path, self.path)
        self.assertEqual(
            binding.inode, self.path.stat().st_ino
        )
        self.assertEqual(binding.anchor_id, 2)
        self.assertEqual(len(binding.anchor_sha256), 64)

    def test_verified_connection_is_read_only(self):

        binding = self.enroll()

        with open_bound_ingestion(binding) as db:

            self.assertEqual(
                db.execute(
                    "PRAGMA query_only"
                ).fetchone()[0],
                1,
            )

            with self.assertRaises(
                sqlite3.OperationalError
            ):
                db.execute("DELETE FROM qualification_results")

            db.rollback()

            self.assertEqual(db.total_changes, 0)

    def test_new_qualifications_do_not_invalidate_source(self):

        binding = self.enroll()

        with closing(sqlite3.connect(self.path)) as db:

            self.insert_qualification(db)

        self.assertEqual(self.verify(binding), 3)

    def test_modified_anchor_rejected(self):

        binding = self.enroll()

        with closing(sqlite3.connect(self.path)) as db:

            db.execute(
                """
                UPDATE qualification_results
                SET plan_reason = 'Modified history'
                WHERE id = ?
                """,
                (binding.anchor_id,),
            )
            db.commit()

        with self.assertRaises(IngestionSourceError):
            self.verify(binding)

    def test_missing_anchor_rejected(self):

        binding = self.enroll()

        with closing(sqlite3.connect(self.path)) as db:

            db.execute(
                """
                DELETE FROM qualification_results
                WHERE id = ?
                """,
                (binding.anchor_id,),
            )
            db.commit()

        with self.assertRaises(IngestionSourceError):
            self.verify(binding)

    def test_replaced_database_rejected(self):

        binding = self.enroll()

        held = self.root / "old.db"

        self.path.rename(held)
        shutil.copyfile(held, self.path)

        self.assertNotEqual(
            self.path.stat().st_ino,
            binding.inode,
        )

        with self.assertRaises(IngestionSourceError):
            self.verify(binding)

    def test_symbolic_link_database_rejected(self):

        binding = self.enroll()

        held = self.root / "old.db"

        self.path.rename(held)
        self.path.symlink_to(held)

        with self.assertRaises(IngestionSourceError):
            self.verify(binding)

    def test_wrong_filesystem_rejected(self):

        binding = self.enroll()

        self.resolver.return_value = replace(
            self.identity,
            topology=replace(
                self.identity.topology,
                device=(99, 99),
            ),
        )

        with self.assertRaises(IngestionSourceError):
            self.verify(binding)

    def test_invalid_source_identifier(self):

        for identifier in (
            "",
            None,
            "invalid",
            self.source_id.upper(),
        ):
            with self.subTest(identifier=identifier):

                with self.assertRaises(ValueError):

                    enroll_ingestion_source(
                        self.path,
                        self.filesystem_uuid,
                        identifier,
                    )

    def test_relative_database_path_rejected(self):

        with self.assertRaises(ValueError):

            enroll_ingestion_source(
                Path("relative.db"),
                self.filesystem_uuid,
                self.source_id,
            )

    def test_missing_database_rejected(self):

        with self.assertRaises(IngestionSourceError):

            enroll_ingestion_source(
                self.root / "missing.db",
                self.filesystem_uuid,
                self.source_id,
            )

    def test_nonregular_database_rejected(self):

        directory = self.root / "directory.db"
        directory.mkdir()

        with self.assertRaises(IngestionSourceError):

            enroll_ingestion_source(
                directory,
                self.filesystem_uuid,
                self.source_id,
            )

    def test_incomplete_ingestion_schema_rejected(self):

        with closing(sqlite3.connect(self.path)) as db:

            db.execute("DROP TABLE unmatched_candidates")
            db.commit()

        with self.assertRaises(IngestionSourceError):
            self.enroll()

    def test_unexpected_table_rejected(self):

        with closing(sqlite3.connect(self.path)) as db:

            db.execute(
                "CREATE TABLE unexpected_table (id INTEGER)"
            )
            db.commit()

        with self.assertRaises(IngestionSourceError):
            self.enroll()

    def test_unexpected_schema_version_rejected(self):

        for pragma in (
            "application_id",
            "user_version",
        ):
            with self.subTest(pragma=pragma):

                with closing(sqlite3.connect(self.path)) as db:

                    db.execute(f"PRAGMA {pragma} = 99")
                    db.commit()

                with self.assertRaises(IngestionSourceError):
                    self.enroll()

                with closing(sqlite3.connect(self.path)) as db:

                    db.execute(f"PRAGMA {pragma} = 0")
                    db.commit()

    def test_empty_qualification_history_rejected(self):

        with closing(sqlite3.connect(self.path)) as db:

            db.execute("DELETE FROM qualification_results")
            db.commit()

        with self.assertRaises(IngestionSourceError):
            self.enroll()

    def test_invalid_binding_fields_rejected(self):

        binding = self.enroll()

        for invalid in (
            replace(binding, source_id="invalid"),
            replace(binding, inode=0),
            replace(binding, anchor_id=0),
            replace(binding, anchor_id=True),
            replace(binding, anchor_sha256="wrong"),
        ):
            with self.subTest(binding=invalid):

                with self.assertRaises(ValueError):
                    self.verify(invalid)

    def test_anchor_changes_during_access(self):

        binding = self.enroll()

        with self.assertRaises(IngestionSourceError):

            with open_bound_ingestion(binding):

                with closing(
                    sqlite3.connect(self.path)
                ) as writer:

                    writer.execute(
                        """
                        UPDATE qualification_results
                        SET status = 'REVIEW'
                        WHERE id = ?
                        """,
                        (binding.anchor_id,),
                    )

                    writer.commit()

    def test_database_path_changes_during_access(self):

        binding = self.enroll()

        with self.assertRaises(IngestionSourceError):

            with open_bound_ingestion(binding):

                self.path.rename(
                    self.root / "held.db"
                )

    def test_filesystem_changes_during_access(self):

        binding = self.enroll()

        with self.assertRaises(IngestionSourceError):

            with open_bound_ingestion(binding):

                self.resolver.return_value = replace(
                    self.identity,
                    topology=replace(
                        self.identity.topology,
                        device=(99, 99),
                    ),
                )

    def test_unclosed_read_transaction_rejected(self):

        binding = self.enroll()

        with self.assertRaises(IngestionSourceError):

            with open_bound_ingestion(binding) as db:

                db.execute("BEGIN")

    def test_anchor_changes_during_enrollment(self):

        calls = 0

        def changed_anchor(db, anchor_id=None):

            nonlocal calls
            calls += 1

            identity = _read_anchor(db, anchor_id)

            if calls == 2:
                return identity[0], "b" * 64

            return identity

        with patch(
            MODULE + "._read_anchor",
            side_effect=changed_anchor,
        ):
            with self.assertRaises(IngestionSourceError):
                self.enroll()

    def test_no_descriptor_leak(self):

        binding = self.enroll()

        descriptors = Path("/proc/self/fd")

        before = len(list(descriptors.iterdir()))

        for _ in range(5):

            self.verify(binding)

        invalid = replace(
            binding,
            anchor_sha256="b" * 64,
        )

        with self.assertRaises(IngestionSourceError):
            self.verify(invalid)

        after = len(list(descriptors.iterdir()))

        self.assertEqual(before, after)

    def test_incorrect_expected_inode_rejected(self):

        binding = self.enroll()

        invalid = replace(
            binding,
            inode=binding.inode + 1,
        )

        with self.assertRaises(IngestionSourceError):
            self.verify(invalid)


if __name__ == "__main__":
    unittest.main()