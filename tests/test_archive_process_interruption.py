"""Process interruption tests on isolated archive fixtures."""

import os
import signal
import time
import traceback
import unittest

from unittest.mock import patch

import test_archive_execution as fixture

from wildlife_station.storage import archive_execution
from wildlife_station.storage import archive_cleanup_removal
from wildlife_station.storage import verified_copy
from wildlife_station.storage import archive_partial_copy

from wildlife_station.storage.archive_cleanup_execution import (
    execute_archive_cleanup_step,
)
from wildlife_station.storage.archive_execution import (
    ArchiveExecutionState,
)
from wildlife_station.storage.archive_reconciliation import (
    ReconciliationAction,
)
from wildlife_station.storage.catalog_store import connect_catalog
from wildlife_station.storage.volume_access import open_verified_volume


def crash(*args, **kwargs):
    os.kill(os.getpid(), signal.SIGKILL)


class ArchiveProcessInterruptionTests(unittest.TestCase):

    def setUp(self):
        self.f = fixture.ArchiveExecutionTests(
            "test_complete_execution"
        )
        self.addCleanup(self.f.doCleanups)
        self.f.setUp()

    def interrupt(self, operation):
        self.f.db.close()

        pid = os.fork()

        if pid == 0:
            try:
                self.f.db = connect_catalog(self.f.database)
                operation()
            except BaseException:
                traceback.print_exc()
                os._exit(70)

            os._exit(71)

        deadline = time.monotonic() + 15
        status = None
        timed_out = False

        while status is None:
            finished, result = os.waitpid(pid, os.WNOHANG)

            if finished:
                status = result
                break

            if time.monotonic() >= deadline:
                os.kill(pid, signal.SIGKILL)
                _, status = os.waitpid(pid, 0)
                timed_out = True
                break

            time.sleep(0.02)

        self.f.db = connect_catalog(self.f.database)
        self.addCleanup(self.f.db.close)

        self.assertFalse(timed_out, "Child timed out")
        self.assertTrue(os.WIFSIGNALED(status), status)
        self.assertEqual(os.WTERMSIG(status), signal.SIGKILL)

    def verify_integrity(self):
        self.assertEqual(
            self.f.db.execute(
                "PRAGMA integrity_check"
            ).fetchall(),
            [("ok",)],
        )
        self.assertEqual(
            self.f.db.execute(
                "PRAGMA foreign_key_check"
            ).fetchall(),
            [],
        )
        self.f.assert_original()

    def finish_archive(self):
        for _ in range(4):
            result = self.f.execute()

            if result.complete:
                break

        self.assertTrue(result.complete, result.reason)
        self.assertEqual(self.f.event_count(), 3)
        self.assertEqual(self.f.location_count(), 2)
        self.assertEqual(
            self.f.final_file.read_bytes(),
            self.f.data,
        )
        self.verify_integrity()

    def cleanup(self):
        with open_verified_volume(self.f.spec) as handle:
            return execute_archive_cleanup_step(
                self.f.db,
                handle,
                self.f.operation_id,
            )

    def test_sigkill_during_partial_copy_recovers(self):
        original_write = verified_copy._write_all

        def partial_write(fd, data):
            original_write(fd, data[:len(data) // 2])
            os.fsync(fd)
            crash()

        def operation():
            with patch.object(
                verified_copy,
                "_write_all",
                new=partial_write,
            ):
                self.f.execute()

        self.interrupt(operation)

        partial = self.f.temporary_file.read_bytes()

        self.assertGreater(len(partial), 0)
        self.assertLess(len(partial), len(self.f.data))
        self.assertFalse(self.f.final_file.exists())

        inode = self.f.temporary_file.stat().st_ino
        self.f.assert_planned()

        recovered = self.f.execute()

        self.assertEqual(
            recovered.action,
            ReconciliationAction.VERIFY_PARTIAL_STAGING,
        )
        self.assertEqual(
            recovered.state, ArchiveExecutionState.ADVANCED
        )
        self.assertEqual(
            self.f.temporary_file.read_bytes(), self.f.data
        )
        self.assertEqual(self.f.temporary_file.stat().st_ino, inode)
        self.finish_archive()

    def test_sigkill_during_resume_recovers_again(self):

        self.f.temporary_file.write_bytes(self.f.data[:10])
        self.f.temporary_file.chmod(0o600)

        inode = self.f.temporary_file.stat().st_ino
        original_write = archive_partial_copy._write_all

        def partial_write(fd, data):
            original_write(fd, data[:len(data) // 2])
            os.fsync(fd)
            crash()

        def operation():
            with patch.object(
                archive_partial_copy,
                "_write_all",
                new=partial_write,
            ):
                self.f.execute()

        self.interrupt(operation)

        partial = self.f.temporary_file.read_bytes()
        self.assertGreater(len(partial), 10)
        self.assertEqual(partial, self.f.data[:len(partial)])
        self.assertEqual(self.f.temporary_file.stat().st_ino, inode)

        self.f.assert_planned()
        self.finish_archive()
        self.assertEqual(self.f.final_file.stat().st_ino, inode)

    def test_sigkill_after_staging_before_journal(self):
        def operation():
            with patch.object(
                archive_execution,
                "record_staged",
                new=crash,
            ):
                self.f.execute()

        self.interrupt(operation)
        self.f.assert_planned()

        result = self.f.execute()

        self.assertEqual(
            result.action,
            ReconciliationAction.VERIFY_STAGED,
        )
        self.finish_archive()

    def test_sigkill_after_publication_before_journal(self):
        self.f.execute()

        def operation():
            with patch.object(
                archive_execution,
                "record_published",
                new=crash,
            ):
                self.f.execute()

        self.interrupt(operation)

        self.assertTrue(self.f.final_file.exists())

        result = self.f.execute()

        self.assertEqual(
            result.action,
            ReconciliationAction.VERIFY_PUBLISHED,
        )
        self.finish_archive()

    def test_sigkill_after_unlink_during_cleanup(self):
        self.finish_archive()
        self.cleanup()

        original_remove = (
            archive_cleanup_removal._remove_verified_link
        )

        def remove_then_crash(*args, **kwargs):
            original_remove(*args, **kwargs)
            crash()

        def operation():
            with patch.object(
                archive_cleanup_removal,
                "_remove_verified_link",
                new=remove_then_crash,
            ):
                self.cleanup()

        self.interrupt(operation)

        self.assertFalse(self.f.temporary_file.exists())
        self.assertTrue(self.f.final_file.exists())

        completed = self.cleanup()
        self.assertTrue(completed.complete, completed.reason)

        retry = self.f.execute()
        self.assertTrue(retry.complete, retry.reason)
        self.assertEqual(
            retry.action,
            ReconciliationAction.CONFIRM_CLEANED,
        )
        self.assertEqual(retry.location.status, "UNCHANGED")
        self.assertEqual(self.f.event_count(), 3)
        self.assertEqual(self.f.location_count(), 2)
        self.assertEqual(
            self.f.final_file.read_bytes(),
            self.f.data,
        )
        self.verify_integrity()


if __name__ == "__main__":
    unittest.main()
