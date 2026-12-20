
import sqlite3
import unittest

from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from src.wildlife_station.ingestion.sqlite_store import (
    connect_database,
    initialize_database,
    register_source,
    get_checkpoint,
    store_event,
)

from src.wildlife_station.ingestion.transfer_store import (
    initialize_transfer_store,
    get_transfer_cursor,
    process_transfer_batch,
)


class TestTransferStore(unittest.TestCase):

    def setUp(self):
        self.connection = connect_database(":memory:")
        self.addCleanup(self.connection.close)

        initialize_database(self.connection)

        self.source_id = register_source(
            self.connection, 1, 100, 1, "test.log"
        )

        initialize_transfer_store(
            self.connection, "/incoming"
        )

    def add_event(self, kind, source_id=None, **fields):
        source_id = (
            self.source_id if source_id is None else source_id
        )

        offset = get_checkpoint(self.connection, source_id)
        raw_line = f"event {offset}\n"

        event = {
            "event": kind,
            "pid": 42,
            "username": "umbra",
            "client_ip": "192.0.2.1",
        }

        if kind == "STOR":
            event["filename"] = "video.mp4"

        elif kind == "UPLOAD":
            event["path"] = "/incoming/video.mp4"
            event["status"] = "OK"

        event.update(fields)

        store_event(
            self.connection,
            source_id,
            offset,
            offset + len(raw_line.encode("utf-8")),
            raw_line,
            event,
        )

        return self.connection.execute("""
            SELECT id FROM log_events
            WHERE source_id = ? AND byte_offset = ?
        """, (source_id, offset)).fetchone()[0]

    def attempts(self):
        return self.connection.execute("""
            SELECT start_event_id, state,
                   outcome_event_id, reason
            FROM transfer_attempts
            ORDER BY start_event_id
        """).fetchall()

    def test_initial_cursor(self):
        self.assertEqual(
            get_transfer_cursor(self.connection), 0
        )

    def test_schema_idempotence(self):
        before = self.connection.total_changes

        initialize_transfer_store(
            self.connection, "/incoming"
        )

        self.assertEqual(
            self.connection.total_changes, before
        )

    def test_directory_change_rejected(self):
        with self.assertRaises(ValueError):
            initialize_transfer_store(
                self.connection, "/different"
            )

    def test_invalid_directory(self):
        with self.assertRaises(ValueError):
            initialize_transfer_store(
                self.connection, "incoming"
            )

    def test_successful_transfer(self):
        start = self.add_event("STOR")
        outcome = self.add_event("UPLOAD")

        self.assertEqual(
            process_transfer_batch(self.connection), 2
        )

        self.assertEqual(
            self.attempts(),
            [(start, "SUCCESS", outcome, None)],
        )

        self.assertEqual(
            get_transfer_cursor(self.connection), outcome
        )

    def test_failed_transfer(self):
        start = self.add_event("STOR")
        outcome = self.add_event("UPLOAD", status="FAIL")

        process_transfer_batch(self.connection)

        self.assertEqual(
            self.attempts(),
            [(start, "FAILED", outcome, None)],
        )

    def test_pending_transfer(self):
        start = self.add_event("STOR")

        process_transfer_batch(self.connection)

        self.assertEqual(
            self.attempts(),
            [(start, "IN_PROGRESS", None, None)],
        )

    def test_transfer_across_batches(self):
        start = self.add_event("STOR")

        process_transfer_batch(self.connection, limit=1)

        outcome = self.add_event("UPLOAD")

        process_transfer_batch(self.connection, limit=1)

        self.assertEqual(
            self.attempts(),
            [(start, "SUCCESS", outcome, None)],
        )

    def test_retry(self):
        first = self.add_event("STOR")
        failed = self.add_event("UPLOAD", status="FAIL")

        second = self.add_event("STOR")
        success = self.add_event("UPLOAD")

        process_transfer_batch(self.connection)

        self.assertEqual(self.attempts(), [
            (first, "FAILED", failed, None),
            (second, "SUCCESS", success, None),
        ])

    def test_replay_without_changes(self):
        self.add_event("STOR")
        self.add_event("UPLOAD")

        process_transfer_batch(self.connection)

        before = self.connection.total_changes

        self.assertEqual(
            process_transfer_batch(self.connection), 0
        )

        self.assertEqual(
            self.connection.total_changes, before
        )

    def test_unmatched_outcome(self):
        outcome = self.add_event("UPLOAD")

        process_transfer_batch(self.connection)

        result = self.connection.execute("""
            SELECT event_id, reason
            FROM unmatched_outcomes
        """).fetchone()

        self.assertEqual(
            result, (outcome, "No matching STOR")
        )

    def test_ambiguous_candidates(self):
        first = self.add_event("STOR")
        second = self.add_event("STOR")
        outcome = self.add_event("UPLOAD")

        process_transfer_batch(self.connection)

        self.assertEqual(self.attempts(), [
            (first, "UNKNOWN", None,
             "Ambiguous STOR candidates"),
            (second, "UNKNOWN", None,
             "Ambiguous STOR candidates"),
        ])

        candidates = self.connection.execute("""
            SELECT outcome_event_id, start_event_id
            FROM unmatched_candidates
            ORDER BY start_event_id
        """).fetchall()

        self.assertEqual(candidates, [
            (outcome, first),
            (outcome, second),
        ])

    def test_session_ended(self):
        start = self.add_event("STOR")

        self.add_event(
            "FTP_RESPONSE", response_code=221
        )

        process_transfer_batch(self.connection)

        self.assertEqual(self.attempts(), [
            (start, "UNKNOWN", None,
             "Session ended without upload outcome"),
        ])

    def test_missing_context(self):
        start = self.add_event("STOR", pid=None)

        process_transfer_batch(self.connection)

        self.assertEqual(self.attempts(), [
            (start, "UNKNOWN", None,
             "Missing transfer context"),
        ])

    def test_cross_source_not_matched(self):
        second_source = register_source(
            self.connection, 1, 200, 1, "other.log"
        )

        start = self.add_event("STOR")
        outcome = self.add_event(
            "UPLOAD", source_id=second_source
        )

        process_transfer_batch(self.connection)

        self.assertEqual(
            self.attempts(),
            [(start, "IN_PROGRESS", None, None)],
        )

        result = self.connection.execute("""
            SELECT event_id FROM unmatched_outcomes
        """).fetchone()

        self.assertEqual(result, (outcome,))

    def test_batch_limit_and_ignored_events(self):
        self.add_event("UNPARSED")
        start = self.add_event("STOR")
        outcome = self.add_event("UPLOAD")

        self.assertEqual(
            process_transfer_batch(self.connection, limit=2),
            2,
        )

        self.assertEqual(
            get_transfer_cursor(self.connection), start
        )

        self.assertEqual(
            process_transfer_batch(self.connection, limit=2),
            1,
        )

        self.assertEqual(
            self.attempts(),
            [(start, "SUCCESS", outcome, None)],
        )

        with self.assertRaises(ValueError):
            process_transfer_batch(self.connection, limit=0)

    def test_atomic_rollback(self):
        self.add_event("STOR")
        self.add_event("UPLOAD")

        self.connection.execute("""
            CREATE TEMP TRIGGER abort_cursor
            BEFORE UPDATE ON transfer_cursor
            BEGIN
                SELECT RAISE(ABORT, 'Simulated failure');
            END
        """)

        with self.assertRaises(sqlite3.IntegrityError):
            process_transfer_batch(self.connection)

        self.assertEqual(self.attempts(), [])
        self.assertEqual(
            get_transfer_cursor(self.connection), 0
        )

        self.connection.execute(
            "DROP TRIGGER abort_cursor"
        )

        self.assertEqual(
            process_transfer_batch(self.connection), 2
        )

        self.assertEqual(
            self.attempts()[0][1], "SUCCESS"
        )

    def test_disk_persistence(self):
        start = self.add_event("STOR")
        outcome = self.add_event("UPLOAD")

        with TemporaryDirectory() as directory:
            db_path = Path(directory) / "test.db"

            with closing(connect_database(db_path)) as disk:
                self.connection.backup(disk)

                process_transfer_batch(disk, limit=1)

                self.assertEqual(
                    get_transfer_cursor(disk), start
                )

            with closing(connect_database(db_path)) as disk:
                self.assertEqual(
                    get_transfer_cursor(disk), start
                )

                self.assertEqual(
                    process_transfer_batch(disk), 1
                )

                result = disk.execute("""
                    SELECT state, outcome_event_id
                    FROM transfer_attempts
                """).fetchone()

                self.assertEqual(
                    result, ("SUCCESS", outcome)
                )

                self.assertEqual(
                    process_transfer_batch(disk), 0
                )


if __name__ == "__main__":
    unittest.main()
