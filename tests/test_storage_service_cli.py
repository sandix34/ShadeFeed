"""Tests for protected Storage V1 service startup."""

import os
import tempfile
import unittest

from contextlib import closing
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from wildlife_station.storage import storage_service_cli as module

from wildlife_station.storage.catalog_store import (
    connect_catalog,
    initialize_catalog,
)
from wildlife_station.storage.catalog_registration import register_volume
from wildlife_station.storage.ingestion_source_config import (
    save_ingestion_source_binding,
)
from wildlife_station.storage.ingestion_source_identity import (
    IngestionSourceBinding,
)
from wildlife_station.storage.storage_service import (
    StorageServiceReport,
    StorageServiceState,
)


class StorageServiceCLITests(unittest.TestCase):

    def setUp(self):

        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)

        self.root = Path(temporary.name)

        self.state = self.root / "state"
        self.state.mkdir(mode=0o700)

        self.archive = self.root / "archive"
        self.archive.mkdir(mode=0o700)

        self.incoming = self.root / "incoming"
        self.incoming.mkdir(mode=0o700)

        self.catalog = self.state / "catalog.db"
        self.binding_path = self.state / "source.json"

        with closing(connect_catalog(self.catalog)) as db:

            initialize_catalog(db)
            register_volume(db, "incoming", "Incoming", "source-uuid")
            register_volume(db, "archive", "Archive", "archive-uuid")

        self.catalog.chmod(0o600)

        binding = IngestionSourceBinding(
            source_id=str(uuid4()),
            database_path=self.root / "ingestion.db",
            filesystem_uuid="source-uuid",
            inode=123,
            anchor_id=1,
            anchor_sha256="a" * 64,
        )

        save_ingestion_source_binding(self.binding_path, binding)

    def args(self, *extra):

        return [
            "--catalog", str(self.catalog),
            "--source-binding", str(self.binding_path),
            "--archive-mount", str(self.archive),
            "--archive-uuid", "archive-uuid",
            "--incoming-root", str(self.incoming),
            "--log-path", str(self.root / "vsftpd.log"),
            "--once",
            *extra,
        ]

    def test_existing_catalog_opened(self):

        with closing(module.open_existing_catalog(self.catalog)) as db:

            self.assertEqual(
                db.execute("PRAGMA user_version").fetchone()[0],
                8,
            )

    def test_real_unmounted_destination_prevents_writes(self):

        catalog_before = self.catalog.read_bytes()
        binding_before = self.binding_path.read_bytes()

        with self.assertLogs(module.LOG, level="INFO") as logs:

            code = module.main(self.args())

        self.assertEqual(code, 0)
        self.assertEqual(list(self.archive.iterdir()), [])
        self.assertEqual(self.catalog.read_bytes(), catalog_before)
        self.assertEqual(self.binding_path.read_bytes(), binding_before)

        self.assertTrue(any(
            "state=UNAVAILABLE" in line for line in logs.output
        ))

        self.assertFalse((self.root / "ingestion.db").exists())

    def test_missing_catalog_never_created(self):

        missing = self.state / "missing.db"

        with self.assertLogs(module.LOG, level="ERROR"):

            code = module.main(
                self.args("--catalog", str(missing))
            )

        self.assertEqual(code, 1)
        self.assertFalse(missing.exists())

    def test_public_catalog_permissions_rejected(self):

        self.catalog.chmod(0o644)

        with self.assertRaises(ValueError):

            module.open_existing_catalog(self.catalog)

    def test_public_catalog_directory_rejected(self):

        self.state.chmod(0o755)

        with self.assertRaises(ValueError):

            module.open_existing_catalog(self.catalog)

    def test_catalog_symbolic_link_rejected(self):

        link = self.state / "link.db"
        link.symlink_to(self.catalog)

        with self.assertRaises(ValueError):

            module.open_existing_catalog(link)

    def test_catalog_hard_link_rejected(self):

        os.link(self.catalog, self.state / "other.db")

        with self.assertRaises(ValueError):

            module.open_existing_catalog(self.catalog)

    def test_uninitialized_catalog_rejected(self):

        empty = self.state / "empty.db"
        empty.touch(mode=0o600)

        with self.assertRaises(ValueError):

            module.open_existing_catalog(empty)

        self.assertEqual(empty.stat().st_size, 0)

    def test_destination_uuid_mismatch_rejected(self):

        with patch.object(
            module, "run_storage_service"
        ) as service, self.assertLogs(module.LOG, level="ERROR"):

            code = module.main(
                self.args("--archive-uuid", "wrong-uuid")
            )

        self.assertEqual(code, 1)
        service.assert_not_called()

    def test_archive_cannot_overlap_catalog(self):

        with patch.object(
            module, "run_storage_service"
        ) as service, self.assertLogs(module.LOG, level="ERROR"):

            code = module.main(
                self.args("--archive-mount", str(self.state))
            )

        self.assertEqual(code, 1)
        service.assert_not_called()

    def test_invalid_interval_rejected(self):

        with patch.object(
            module, "run_storage_service"
        ) as service, self.assertLogs(module.LOG, level="ERROR"):

            code = module.main(self.args("--interval", "0"))

        self.assertEqual(code, 1)
        service.assert_not_called()

    def test_failed_service_returns_nonzero(self):

        report = StorageServiceReport(
            state=StorageServiceState.FAILED,
            reason="Synthetic failure",
            completed_cycles=1,
            last_cycle=None,
        )

        with patch.object(
            module, "run_storage_service", return_value=report
        ):

            code = module.main(self.args())

        self.assertEqual(code, 1)


    def test_review_service_returns_two(self):

        report = StorageServiceReport(
            state=StorageServiceState.REVIEW_REQUIRED,
            reason="Manual review required",
            completed_cycles=1,
            last_cycle=None,
        )

        with patch.object(
            module, "run_storage_service", return_value=report
        ):

            code = module.main(self.args())

        self.assertEqual(code, 2)


if __name__ == "__main__":
    unittest.main()
