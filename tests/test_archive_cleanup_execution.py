"""Tests for recoverable archive cleanup execution."""

import sqlite3
import unittest

from contextlib import ExitStack, contextmanager
from types import SimpleNamespace
from unittest.mock import Mock, patch
from uuid import uuid4

from wildlife_station.storage import archive_cleanup_execution as module
from wildlife_station.storage.archive_cleanup_execution import (
    CleanupExecutionState,
    execute_archive_cleanup_step,
)
from wildlife_station.storage.archive_cleanup_policy import ArchiveCleanupAction


class ArchiveCleanupExecutionTests(unittest.TestCase):

    def setUp(self):

        self.db = Mock()
        self.handle = Mock()
        self.operation_id = str(uuid4())
        self.locked = False

        stack = ExitStack()
        self.addCleanup(stack.close)

        stack.enter_context(patch.object(module, "_check_catalog"))
        stack.enter_context(patch.object(module, "_validate_request"))

        @contextmanager
        def lock(handle):
            self.assertFalse(self.locked)
            self.locked = True
            try:
                yield
            finally:
                self.locked = False

        self.lock = stack.enter_context(
            patch.object(module, "_exclusive_volume", side_effect=lock)
        )

        for name in (
            "inspect_archive_cleanup",
            "authorize_archive_cleanup",
            "remove_archive_temporary_link",
            "complete_archive_cleanup",
        ):
            setattr(
                self, name,
                stack.enter_context(patch.object(module, name)),
            )

    def observation(self, action):
        return SimpleNamespace(
            decision=SimpleNamespace(
                action=action, reason="Test decision"
            )
        )

    def execute(self, action):

        self.inspect_archive_cleanup.return_value = self.observation(action)

        result = execute_archive_cleanup_step(
            self.db, self.handle, self.operation_id
        )

        self.assertFalse(self.locked)
        return result

    def test_authorize(self):

        result = self.execute(ArchiveCleanupAction.AUTHORIZE)

        self.assertEqual(result.state, CleanupExecutionState.ADVANCED)
        self.authorize_archive_cleanup.assert_called_once()
        self.remove_archive_temporary_link.assert_not_called()

    def test_remove(self):

        self.remove_archive_temporary_link.return_value = self.observation(
            ArchiveCleanupAction.VERIFY_REMOVED
        )

        result = self.execute(ArchiveCleanupAction.REMOVE_TEMPORARY)

        self.assertEqual(result.state, CleanupExecutionState.ADVANCED)
        self.remove_archive_temporary_link.assert_called_once()
        self.complete_archive_cleanup.assert_not_called()

    def test_complete_recovered_removal(self):

        result = self.execute(ArchiveCleanupAction.VERIFY_REMOVED)

        self.assertTrue(result.complete)
        self.complete_archive_cleanup.assert_called_once()
        self.remove_archive_temporary_link.assert_not_called()

    def test_confirm_existing_completion(self):

        result = self.execute(ArchiveCleanupAction.CONFIRM_COMPLETE)

        self.assertTrue(result.complete)
        self.authorize_archive_cleanup.assert_not_called()
        self.remove_archive_temporary_link.assert_not_called()
        self.complete_archive_cleanup.assert_not_called()

    def test_wait(self):

        result = self.execute(ArchiveCleanupAction.WAIT)

        self.assertEqual(result.state, CleanupExecutionState.WAIT)
        self.remove_archive_temporary_link.assert_not_called()

    def test_review(self):

        result = self.execute(ArchiveCleanupAction.REVIEW)

        self.assertEqual(result.state, CleanupExecutionState.REVIEW)
        self.remove_archive_temporary_link.assert_not_called()

    def test_concurrent_completion(self):

        self.remove_archive_temporary_link.return_value = self.observation(
            ArchiveCleanupAction.CONFIRM_COMPLETE
        )

        result = self.execute(ArchiveCleanupAction.REMOVE_TEMPORARY)
        self.assertTrue(result.complete)

    def test_unexpected_removal_evidence(self):

        self.remove_archive_temporary_link.return_value = self.observation(
            ArchiveCleanupAction.REVIEW
        )

        result = self.execute(ArchiveCleanupAction.REMOVE_TEMPORARY)
        self.assertEqual(result.state, CleanupExecutionState.REVIEW)

    def test_volume_unavailable(self):

        self.inspect_archive_cleanup.side_effect = module.VolumeAccessError(
            "Volume unavailable"
        )

        result = self.execute(ArchiveCleanupAction.AUTHORIZE)
        self.assertEqual(result.state, CleanupExecutionState.WAIT)

    def test_lock_contention(self):

        self.lock.side_effect = module.ArchiveExecutionWait("Busy")

        result = self.execute(ArchiveCleanupAction.AUTHORIZE)
        self.assertEqual(result.state, CleanupExecutionState.WAIT)
        self.inspect_archive_cleanup.assert_not_called()

    def test_database_temporarily_unavailable(self):

        self.inspect_archive_cleanup.side_effect = sqlite3.OperationalError(
            "Database busy"
        )

        result = self.execute(ArchiveCleanupAction.AUTHORIZE)
        self.assertEqual(result.state, CleanupExecutionState.WAIT)

    def test_authorization_holds_volume_lock(self):

        def authorize(*args):
            self.assertTrue(self.locked)

        self.authorize_archive_cleanup.side_effect = authorize
        self.execute(ArchiveCleanupAction.AUTHORIZE)

    def test_completion_holds_volume_lock(self):

        def complete(*args):
            self.assertTrue(self.locked)

        self.complete_archive_cleanup.side_effect = complete
        self.execute(ArchiveCleanupAction.VERIFY_REMOVED)

    def test_removal_acquires_its_own_lock(self):

        def remove(*args):
            self.assertFalse(self.locked)
            return self.observation(ArchiveCleanupAction.VERIFY_REMOVED)

        self.remove_archive_temporary_link.side_effect = remove
        self.execute(ArchiveCleanupAction.REMOVE_TEMPORARY)

    def test_cleanup_conflict_requires_review(self):

        self.complete_archive_cleanup.side_effect = (
            module.ArchiveCleanupStoreError("Conflicting evidence")
        )

        result = self.execute(ArchiveCleanupAction.VERIFY_REMOVED)
        self.assertEqual(result.state, CleanupExecutionState.REVIEW)

    def test_removal_io_failure_waits(self):

        self.remove_archive_temporary_link.side_effect = OSError(
            "Temporary failure"
        )

        result = self.execute(ArchiveCleanupAction.REMOVE_TEMPORARY)
        self.assertEqual(result.state, CleanupExecutionState.WAIT)


if __name__ == "__main__":
    unittest.main()
