import os
import unittest

from unittest.mock import patch

import test_archive_execution as fixture

from wildlife_station.ingestion.file_snapshot import FileChangedError
from wildlife_station.storage import archive_partial_copy as module
from wildlife_station.storage.archive_evidence import inspect_archive_evidence
from wildlife_station.storage.verified_copy import CopyVerificationError
from wildlife_station.storage.volume_access import open_verified_volume


class ArchivePartialCopyTests(unittest.TestCase):

    def setUp(self):
        self.f = fixture.ArchiveExecutionTests(
            "test_complete_execution"
        )
        self.addCleanup(self.f.doCleanups)
        self.f.setUp()

    def partial(self, data=None):
        if data is None:
            data = self.f.data[:10]

        self.f.temporary_file.write_bytes(data)
        self.f.temporary_file.chmod(0o600)
        return data

    def evidence(self):
        with open_verified_volume(self.f.spec) as handle:
            return inspect_archive_evidence(
                handle, self.f.current().plan
            )

    def resume(self, evidence=None):
        record = self.f.current()

        with open_verified_volume(self.f.spec) as handle:
            if evidence is None:
                evidence = inspect_archive_evidence(
                    handle, record.plan
                )

            return module.resume_partial_copy(
                handle, self.f.path, self.f.identity,
                record, evidence,
            )

    def test_correct_prefix(self):
        self.partial()
        inode = self.f.temporary_file.stat().st_ino

        result = self.resume()

        self.assertEqual(self.f.temporary_file.read_bytes(), self.f.data)
        self.assertEqual(self.f.temporary_file.stat().st_ino, inode)
        self.assertEqual(result.sha256, self.f.identity.sha256)
        self.assertFalse(self.f.final_file.exists())
        self.f.assert_planned()

    def test_empty_partial(self):
        self.partial(b"")
        self.resume()
        self.assertEqual(self.f.temporary_file.read_bytes(), self.f.data)
        self.f.assert_original()

    def test_wrong_prefix(self):
        original = self.partial(b"incorrect")

        with self.assertRaises(CopyVerificationError):
            self.resume()

        self.assertEqual(self.f.temporary_file.read_bytes(), original)
        self.f.assert_planned()

    def test_oversized_partial(self):
        original = self.partial(self.f.data + b"extra")

        with self.assertRaises(CopyVerificationError):
            self.resume()

        self.assertEqual(self.f.temporary_file.read_bytes(), original)

    def test_completed_copy_not_resumed(self):
        self.partial(self.f.data)

        with self.assertRaises(CopyVerificationError):
            self.resume()

    def test_existing_final_rejected(self):
        original = self.partial()
        self.f.final_file.write_bytes(b"existing")

        with self.assertRaises(CopyVerificationError):
            self.resume()

        self.assertEqual(self.f.temporary_file.read_bytes(), original)
        self.assertEqual(self.f.final_file.read_bytes(), b"existing")

    def test_final_appears_after_assessment(self):
        original = self.partial()
        evidence = self.evidence()
        self.f.final_file.write_bytes(b"new")

        with self.assertRaises(CopyVerificationError):
            self.resume(evidence)

        self.assertEqual(self.f.temporary_file.read_bytes(), original)

    def test_hardlinked_partial_rejected(self):
        original = self.partial()
        alias = self.f.destination / "alias"
        os.link(self.f.temporary_file, alias)

        with self.assertRaises(CopyVerificationError):
            self.resume()

        self.assertEqual(alias.read_bytes(), original)

    def test_symlink_rejected(self):
        target = self.f.root / "unrelated"
        target.write_bytes(b"unrelated")
        self.f.temporary_file.symlink_to(target)

        with self.assertRaises(CopyVerificationError):
            self.resume()

        self.assertEqual(target.read_bytes(), b"unrelated")

    def test_source_change_rejected(self):
        original = self.partial()
        self.f.path.write_bytes(b"changed source")

        with self.assertRaises(FileChangedError):
            self.resume()

        self.assertEqual(self.f.temporary_file.read_bytes(), original)

    def test_stale_partial_evidence_rejected(self):
        self.partial()
        evidence = self.evidence()
        changed = self.partial(b"different!")

        with self.assertRaises(CopyVerificationError):
            self.resume(evidence)

        self.assertEqual(self.f.temporary_file.read_bytes(), changed)

    def test_group_writable_partial_rejected(self):
        original = self.partial()
        self.f.temporary_file.chmod(0o660)

        with self.assertRaises(CopyVerificationError):
            self.resume()

        self.assertEqual(self.f.temporary_file.read_bytes(), original)

    def test_interrupted_resume_can_be_resumed_again(self):
        first = self.partial()
        original_write = module._write_all

        def interrupted(fd, data):
            original_write(fd, data[:len(data) // 2])
            raise OSError("Simulated interruption")

        with patch.object(module, "_write_all", new=interrupted):
            with self.assertRaises(OSError):
                self.resume()

        second = self.f.temporary_file.read_bytes()

        self.assertGreater(len(second), len(first))
        self.assertEqual(second, self.f.data[:len(second)])

        result = self.resume()

        self.assertEqual(result.sha256, self.f.identity.sha256)
        self.assertEqual(self.f.temporary_file.read_bytes(), self.f.data)
        self.f.assert_original()


if __name__ == "__main__":
    unittest.main()
