"""Tests for protected ingestion source configuration."""

import json
import os
import stat
import tempfile
import unittest

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from wildlife_station.storage.ingestion_source_config import (
    MAX_CONFIG_BYTES,
    SourceConfigError,
    load_ingestion_source_binding,
    save_ingestion_source_binding,
)

from wildlife_station.storage.ingestion_source_identity import (
    IngestionSourceBinding,
)


class IngestionSourceConfigTests(unittest.TestCase):

    def setUp(self):

        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)

        self.root = Path(self.temporary.name)
        self.directory = self.root / "private"
        self.directory.mkdir(mode=0o700)

        self.path = self.directory / "ingestion-source.json"

        self.binding = IngestionSourceBinding(
            source_id="12345678-1234-4234-8234-123456789abc",
            database_path=Path("/example/ingestion.db"),
            filesystem_uuid="11111111-2222-3333-4444-555555555555",
            inode=12345,
            anchor_id=169,
            anchor_sha256="a" * 64,
        )

        self.data = {
            "version": 1,
            "source_id": self.binding.source_id,
            "database_path": str(self.binding.database_path),
            "filesystem_uuid": self.binding.filesystem_uuid,
            "inode": self.binding.inode,
            "anchor_id": self.binding.anchor_id,
            "anchor_sha256": self.binding.anchor_sha256,
        }

    def write_raw(self, payload):

        self.path.write_bytes(payload)
        self.path.chmod(0o600)

    def write_json(self, data):

        self.write_raw(json.dumps(data).encode("utf-8"))

    def save(self):

        save_ingestion_source_binding(
            self.path, self.binding
        )

    def assert_no_temporary_files(self):

        self.assertEqual(
            list(self.directory.glob(".source-binding-*.tmp")),
            [],
        )

    def test_round_trip(self):

        self.save()

        for _ in range(3):
            self.assertEqual(
                load_ingestion_source_binding(self.path),
                self.binding,
            )

        self.assert_no_temporary_files()

    def test_private_permissions(self):

        self.save()

        self.assertEqual(
            stat.S_IMODE(self.path.stat().st_mode),
            0o600,
        )

        self.assertEqual(
            stat.S_IMODE(self.directory.stat().st_mode),
            0o700,
        )

    def test_existing_binding_is_never_overwritten(self):

        self.save()

        original = self.path.read_bytes()
        original_inode = self.path.stat().st_ino

        for binding in (
            self.binding,
            replace(self.binding, anchor_id=170),
        ):

            with self.assertRaises(SourceConfigError):

                save_ingestion_source_binding(
                    self.path, binding
                )

        self.assertEqual(self.path.read_bytes(), original)
        self.assertEqual(self.path.stat().st_ino, original_inode)
        self.assert_no_temporary_files()

    def test_missing_directory_rejected(self):

        path = self.root / "missing" / "config.json"

        with self.assertRaises(SourceConfigError):

            save_ingestion_source_binding(
                path, self.binding
            )

        self.assertFalse(path.parent.exists())

    def test_missing_file_rejected(self):

        with self.assertRaises(SourceConfigError):
            load_ingestion_source_binding(self.path)

    def test_insecure_directory_rejects_save(self):

        self.directory.chmod(0o755)

        with self.assertRaises(SourceConfigError):
            self.save()

        self.assertFalse(self.path.exists())

    def test_insecure_directory_rejects_load(self):

        self.save()
        self.directory.chmod(0o755)

        with self.assertRaises(SourceConfigError):
            load_ingestion_source_binding(self.path)

    def test_symbolic_link_directory_rejected(self):

        alias = self.root / "alias"
        alias.symlink_to(self.directory)

        with self.assertRaises(SourceConfigError):

            save_ingestion_source_binding(
                alias / self.path.name,
                self.binding,
            )

        self.assertFalse(self.path.exists())

    def test_symbolic_link_ancestor_rejected(self):

        parent = self.root / "parent"
        parent.mkdir(mode=0o700)

        directory = parent / "private"
        directory.mkdir(mode=0o700)

        alias = self.root / "alias"
        alias.symlink_to(parent)

        with self.assertRaises(SourceConfigError):

            save_ingestion_source_binding(
                alias / "private" / self.path.name,
                self.binding,
            )

    def test_symbolic_link_destination_rejects_save(self):

        target = self.root / "target"
        target.write_bytes(b"original")
        self.path.symlink_to(target)

        with self.assertRaises(SourceConfigError):
            self.save()

        self.assertEqual(target.read_bytes(), b"original")
        self.assertTrue(self.path.is_symlink())
        self.assert_no_temporary_files()

    def test_symbolic_link_configuration_rejects_load(self):

        self.save()

        target = self.directory / "target.json"
        self.path.rename(target)
        self.path.symlink_to(target)

        with self.assertRaises(SourceConfigError):
            load_ingestion_source_binding(self.path)

    def test_hard_link_configuration_rejected(self):

        self.save()

        os.link(
            self.path,
            self.directory / "duplicate.json",
        )

        with self.assertRaises(SourceConfigError):
            load_ingestion_source_binding(self.path)

    def test_fifo_rejected_without_blocking(self):

        os.mkfifo(self.path, mode=0o600)

        with self.assertRaises(SourceConfigError):
            load_ingestion_source_binding(self.path)

    def test_directory_as_configuration_rejected(self):

        self.path.mkdir(mode=0o700)

        with self.assertRaises(SourceConfigError):
            load_ingestion_source_binding(self.path)

    def test_insecure_file_permissions_rejected(self):

        self.save()
        self.path.chmod(0o644)

        with self.assertRaises(SourceConfigError):
            load_ingestion_source_binding(self.path)

    def test_invalid_json_rejected(self):

        self.write_raw(b'{"version":')

        with self.assertRaises(SourceConfigError):
            load_ingestion_source_binding(self.path)

    def test_duplicate_json_fields_rejected(self):

        payload = json.dumps(self.data)

        payload = payload.replace(
            '"version": 1',
            '"version": 1, "version": 1',
        )

        self.write_raw(payload.encode("utf-8"))

        with self.assertRaises(SourceConfigError):
            load_ingestion_source_binding(self.path)

    def test_invalid_schema_rejected(self):

        missing_field = dict(self.data)
        missing_field.pop("anchor_id")

        scenarios = (
            missing_field,
            dict(self.data, unknown_field=1),
            dict(self.data, version=2),
            dict(self.data, version=True),
            [],
        )

        for data in scenarios:

            with self.subTest(data=data):

                self.write_json(data)

                with self.assertRaises(SourceConfigError):
                    load_ingestion_source_binding(self.path)

    def test_invalid_binding_fields_rejected(self):

        scenarios = (
            ("source_id", "not-a-uuid"),
            ("database_path", "relative/path.db"),
            ("database_path", "/example/../ingestion.db"),
            ("database_path", "/example//ingestion.db"),
            ("filesystem_uuid", "../device"),
            ("inode", -1),
            ("inode", True),
            ("inode", 2**64),
            ("anchor_id", 0),
            ("anchor_id", True),
            ("anchor_id", 2**63),
            ("anchor_sha256", "a" * 63),
            ("anchor_sha256", "z" * 64),
        )

        for field, value in scenarios:

            with self.subTest(field=field, value=value):

                data = dict(self.data)
                data[field] = value

                self.write_json(data)

                with self.assertRaises(SourceConfigError):
                    load_ingestion_source_binding(self.path)

    def test_oversized_configuration_rejected(self):

        self.write_raw(b"x" * (MAX_CONFIG_BYTES + 1))

        with self.assertRaises(SourceConfigError):
            load_ingestion_source_binding(self.path)

    def test_empty_configuration_rejected(self):

        self.write_raw(b"")

        with self.assertRaises(SourceConfigError):
            load_ingestion_source_binding(self.path)

    def test_invalid_utf8_rejected(self):

        self.write_raw(b"\xff\xfe")

        with self.assertRaises(SourceConfigError):
            load_ingestion_source_binding(self.path)

    def test_invalid_binding_object_rejected(self):

        with self.assertRaises(SourceConfigError):

            save_ingestion_source_binding(
                self.path,
                {"source_id": "invalid"},
            )

        self.assertFalse(self.path.exists())

    def test_relative_configuration_path_rejected(self):

        path = Path("ingestion-source.json")

        with self.assertRaises(SourceConfigError):

            save_ingestion_source_binding(
                path, self.binding
            )

        with self.assertRaises(SourceConfigError):
            load_ingestion_source_binding(path)

    def test_partial_writes_are_completed(self):

        original_write = os.write

        def partial_write(fd, data):

            return original_write(fd, data[:7])

        with patch.object(
            os, "write", side_effect=partial_write
        ):
            self.save()

        self.assertEqual(
            load_ingestion_source_binding(self.path),
            self.binding,
        )

    def test_write_failure_preserves_destination(self):

        with patch.object(
            os, "write", side_effect=OSError("Write failed")
        ):

            with self.assertRaises(SourceConfigError):
                self.save()

        self.assertFalse(self.path.exists())
        self.assert_no_temporary_files()

    def test_file_sync_failure_rejects_publication(self):

        with patch.object(
            os, "fsync", side_effect=OSError("Sync failed")
        ):

            with self.assertRaises(SourceConfigError):
                self.save()

        self.assertFalse(self.path.exists())
        self.assert_no_temporary_files()

    def test_link_failure_rejects_publication(self):

        with patch.object(
            os, "link", side_effect=OSError("Link failed")
        ):

            with self.assertRaises(SourceConfigError):
                self.save()

        self.assertFalse(self.path.exists())
        self.assert_no_temporary_files()

    def test_directory_sync_failure_preserves_published_file(self):

        original_sync = os.fsync

        def failing_directory_sync(fd):

            if stat.S_ISDIR(os.fstat(fd).st_mode):
                raise OSError("Directory sync failed")

            return original_sync(fd)

        with patch.object(
            os, "fsync", side_effect=failing_directory_sync
        ):

            with self.assertRaises(SourceConfigError):
                self.save()

        self.assertEqual(
            load_ingestion_source_binding(self.path),
            self.binding,
        )

        self.assert_no_temporary_files()

    def test_configuration_change_during_read_rejected(self):

        self.save()

        original_read = os.read
        changed = False

        def changing_read(fd, size):

            nonlocal changed

            result = original_read(fd, size)

            if result and not changed:

                changed = True

                with self.path.open("ab") as stream:
                    stream.write(b" ")

            return result

        with patch.object(
            os, "read", side_effect=changing_read
        ):

            with self.assertRaises(SourceConfigError):
                load_ingestion_source_binding(self.path)

        self.assertTrue(changed)

    def test_concurrent_writers_cannot_overwrite(self):

        alternative = replace(
            self.binding, anchor_id=170
        )

        def writer(binding):

            try:

                save_ingestion_source_binding(
                    self.path, binding
                )

                return True, binding

            except SourceConfigError:

                return False, binding

        with ThreadPoolExecutor(max_workers=2) as executor:

            results = list(executor.map(
                writer,
                (self.binding, alternative),
            ))

        successful = [
            binding
            for success, binding in results
            if success
        ]

        self.assertEqual(len(successful), 1)

        self.assertEqual(
            load_ingestion_source_binding(self.path),
            successful[0],
        )

        self.assert_no_temporary_files()

    def test_no_descriptor_leak(self):

        before = len(os.listdir("/proc/self/fd"))

        self.save()

        for _ in range(20):

            load_ingestion_source_binding(self.path)

            with self.assertRaises(SourceConfigError):
                self.save()

        after = len(os.listdir("/proc/self/fd"))

        self.assertEqual(before, after)


if __name__ == "__main__":
    unittest.main()
