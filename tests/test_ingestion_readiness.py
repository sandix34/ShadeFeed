"""Tests for read-only operational ingestion readiness."""

import os
import tempfile
import unittest

from pathlib import Path
from unittest.mock import patch

from wildlife_station.ingestion.sqlite_store import (
    connect_database,
    initialize_database,
)

from wildlife_station.ingestion.log_reader import (
    ingest_log_path,
)

from wildlife_station.ingestion.transfer_store import (
    initialize_transfer_store,
    process_transfer_batch,
)

from wildlife_station.storage.qualification_reader import (
    open_ingestion_readonly,
)

from wildlife_station.storage import ingestion_readiness as readiness

from wildlife_station.storage.ingestion_readiness import (
    ReadinessState,
    assess_ingestion_readiness,
)


class IngestionReadinessTests(unittest.TestCase):

    def setUp(self):

        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)

        self.root = Path(self.temporary.name)

        self.database = self.root / "ingestion.db"
        self.log = self.root / "vsftpd.log"

        self.original = b"fixture log line\n"
        self.log.write_bytes(self.original)

        self.writer = connect_database(self.database)
        self.addCleanup(self.writer.close)

        self.writer.execute("PRAGMA journal_mode = WAL")

        initialize_database(self.writer)

        initialize_transfer_store(
            self.writer, "/incoming"
        )

        ingest_log_path(self.writer, self.log)
        process_transfer_batch(self.writer)

        self.reader = open_ingestion_readonly(
            self.database
        )

        self.addCleanup(self.reader.close)

    def assess(self):

        result = assess_ingestion_readiness(
            self.reader, self.log
        )

        self.assertFalse(self.reader.in_transaction)
        self.assertEqual(self.reader.total_changes, 0)

        return result

    def assert_state(self, state):

        result = self.assess()

        self.assertEqual(result.state, state)

        self.assertEqual(
            result.ready,
            state == ReadinessState.READY,
        )

        return result

    def update(self, sql):

        with self.writer:
            self.writer.execute(sql)

    def append(self, data):

        with self.log.open("ab") as stream:
            stream.write(data)

    def test_synchronized_log_is_ready(self):

        result = self.assert_state(ReadinessState.READY)

        self.assertEqual(len(result.logs), 1)
        self.assertEqual(result.latest_event_id, 1)
        self.assertEqual(result.transfer_cursor, 1)
        self.assertEqual(result.active_transfers, 0)

        self.assertEqual(
            result.logs[0].checkpoint,
            len(self.original),
        )

        self.assertEqual(
            self.log.read_bytes(),
            self.original,
        )

    def test_registered_empty_active_log_is_ready(self):

        archive = self.root / "vsftpd.log.1"

        self.log.rename(archive)
        self.log.touch()

        ingest_log_path(self.writer, archive)
        ingest_log_path(self.writer, self.log)

        result = self.assert_state(ReadinessState.READY)

        self.assertEqual(len(result.logs), 2)
        self.assertEqual(result.logs[-1].checkpoint, 0)

    def test_missing_active_log_is_unavailable(self):

        self.log.unlink()

        self.assert_state(ReadinessState.UNAVAILABLE)

    def test_unregistered_archive_is_pending(self):

        archive = self.root / "vsftpd.log.1"
        archive.write_bytes(b"unregistered\n")

        self.assert_state(ReadinessState.PENDING)

    def test_unread_complete_line_is_pending(self):

        self.append(b"new complete line\n")

        self.assert_state(ReadinessState.PENDING)

    def test_unread_partial_line_is_pending(self):

        self.append(b"partial")

        self.assert_state(ReadinessState.PENDING)

    def test_truncated_log_is_inconsistent(self):

        self.log.write_bytes(b"")

        self.assert_state(ReadinessState.INCONSISTENT)

    def test_modified_historical_anchor_is_inconsistent(self):

        self.log.write_bytes(
            b"x" * (len(self.original) - 1) + b"\n"
        )

        self.assert_state(ReadinessState.INCONSISTENT)

    def test_missing_historical_anchor_is_inconsistent(self):

        self.update("DELETE FROM log_events")

        self.assert_state(ReadinessState.INCONSISTENT)

    def test_zero_checkpoint_with_anchor_is_inconsistent(self):

        self.update(
            "UPDATE log_checkpoints SET next_offset = 0"
        )

        self.assert_state(ReadinessState.INCONSISTENT)

    def test_unregistered_rotation_is_pending(self):

        self.log.rename(
            self.root / "vsftpd.log.1"
        )

        self.log.touch()

        self.assert_state(ReadinessState.PENDING)

    def test_unsupported_archive_is_rejected(self):

        archive = self.root / "vsftpd.log.2.gz"
        archive.write_bytes(b"unsupported")

        self.assert_state(ReadinessState.UNSUPPORTED)

    def test_symbolic_link_log_is_rejected(self):

        target = self.root / "actual.log"

        self.log.rename(target)
        self.log.symlink_to(target)

        self.assert_state(ReadinessState.UNAVAILABLE)

    def test_fifo_log_is_rejected_without_blocking(self):

        self.log.unlink()
        os.mkfifo(self.log)

        self.assert_state(ReadinessState.UNAVAILABLE)

    def test_directory_as_log_is_rejected(self):

        self.log.unlink()
        self.log.mkdir()

        self.assert_state(ReadinessState.UNAVAILABLE)

    def test_duplicate_physical_logs_are_rejected(self):

        os.link(
            self.log,
            self.root / "vsftpd.log.1",
        )

        self.assert_state(ReadinessState.INCONSISTENT)

    def test_transfer_cursor_ahead_is_inconsistent(self):

        self.update(
            "UPDATE transfer_cursor SET last_event_id = 999"
        )

        self.assert_state(ReadinessState.INCONSISTENT)

    def test_transfer_correlation_backlog_is_pending(self):

        self.update(
            "UPDATE transfer_cursor SET last_event_id = 0"
        )

        self.assert_state(ReadinessState.PENDING)

    def test_missing_transfer_cursor_is_inconsistent(self):

        self.update("DELETE FROM transfer_cursor")

        self.assert_state(ReadinessState.INCONSISTENT)

    def test_active_transfers_are_reported(self):

        self.update(
            """
            INSERT INTO transfer_attempts (
                start_event_id, state
            )
            VALUES (1, 'IN_PROGRESS')
            """
        )

        result = self.assert_state(ReadinessState.READY)

        self.assertEqual(result.active_transfers, 1)

    def test_writable_connection_is_rejected(self):

        with self.assertRaises(ValueError):

            assess_ingestion_readiness(
                self.writer, self.log
            )

    def test_existing_transaction_is_rejected(self):

        self.reader.execute("BEGIN")

        try:

            with self.assertRaises(ValueError):

                assess_ingestion_readiness(
                    self.reader, self.log
                )

        finally:
            self.reader.rollback()

    def test_relative_log_path_is_rejected(self):

        with self.assertRaises(ValueError):

            assess_ingestion_readiness(
                self.reader,
                Path("vsftpd.log"),
            )

    def test_log_append_during_assessment_is_detected(self):

        original_inspect = readiness._inspect_log

        def changing_inspection(*args):

            result = original_inspect(*args)
            self.append(b"late event\n")

            return result

        with patch.object(
            readiness,
            "_inspect_log",
            side_effect=changing_inspection,
        ):
            self.assert_state(ReadinessState.CHANGED)

    def test_log_removal_during_assessment_is_detected(self):

        original_inspect = readiness._inspect_log

        def changing_inspection(*args):

            result = original_inspect(*args)
            self.log.unlink()

            return result

        with patch.object(
            readiness,
            "_inspect_log",
            side_effect=changing_inspection,
        ):
            self.assert_state(ReadinessState.CHANGED)

    def test_log_discovery_change_is_detected(self):

        original_inspect = readiness._inspect_log

        def changing_inspection(*args):

            result = original_inspect(*args)

            archive = self.root / "vsftpd.log.1"
            archive.write_bytes(b"new archive\n")

            return result

        with patch.object(
            readiness,
            "_inspect_log",
            side_effect=changing_inspection,
        ):
            self.assert_state(ReadinessState.CHANGED)

    def test_database_change_during_assessment_is_detected(self):

        original_inspect = readiness._inspect_log

        def changing_inspection(*args):

            result = original_inspect(*args)

            self.update(
                "UPDATE transfer_cursor SET last_event_id = 0"
            )

            return result

        with patch.object(
            readiness,
            "_inspect_log",
            side_effect=changing_inspection,
        ):
            self.assert_state(ReadinessState.CHANGED)

    def test_log_access_failure_is_unavailable(self):

        with patch.object(
            os,
            "open",
            side_effect=PermissionError("Access denied"),
        ):
            self.assert_state(ReadinessState.UNAVAILABLE)

    def test_missing_transfer_schema_is_unavailable(self):

        self.update("DROP TABLE transfer_cursor")

        self.assert_state(ReadinessState.UNAVAILABLE)

    def test_no_descriptor_leak(self):

        self.assess()

        before = len(os.listdir("/proc/self/fd"))

        for _ in range(20):

            self.assert_state(ReadinessState.READY)

        self.log.unlink()

        for _ in range(20):

            self.assert_state(ReadinessState.UNAVAILABLE)

        after = len(os.listdir("/proc/self/fd"))

        self.assertEqual(before, after)


if __name__ == "__main__":
    unittest.main()
