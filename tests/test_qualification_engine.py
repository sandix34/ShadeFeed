import unittest

from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import patch

from src.wildlife_station.ingestion.sqlite_store import (
    connect_database,
    initialize_database,
)

from src.wildlife_station.ingestion.transfer_store import (
    initialize_transfer_store,
    process_transfer_batch,
)

from src.wildlife_station.ingestion.qualification_policy import (
    QualificationAction,
)

from src.wildlife_station.ingestion.qualification_runner import (
    QualificationResult,
    QualificationStatus,
)

from src.wildlife_station.ingestion.qualification_engine import (
    QualificationEngine,
)


class TestQualificationEngine(unittest.TestCase):

    def setUp(self):
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)

        base = Path(self.directory.name)

        self.root = base / "incoming"
        self.root.mkdir()

        self.connection = connect_database(
            base / "test.db"
        )
        self.addCleanup(self.connection.close)

        initialize_database(self.connection)

        initialize_transfer_store(
            self.connection,
            "/incoming",
        )

        with self.connection:
            self.source_id = self.connection.execute("""
                INSERT INTO log_sources (
                    device, inode, generation, path
                )
                VALUES (?, ?, ?, ?)
            """, (
                1, 2, 0, "/var/log/vsftpd.log"
            )).lastrowid

        self.offset = 0
        self.now = 0.0

        self.engine = self.make_engine()

        self.runner = patch(
            "src.wildlife_station.ingestion."
            "qualification_engine.run_qualification",
            side_effect=self.successful_result,
        ).start()

        self.addCleanup(patch.stopall)

    def make_engine(self, **overrides):
        arguments = {
            "incoming_root": self.root,
            "stability_seconds": 15,
            "retry_seconds": 60,
            "clock": lambda: self.now,
        }

        arguments.update(overrides)

        return QualificationEngine(
            self.connection,
            **arguments,
        )

    def successful_result(
        self,
        path,
        plan,
        snapshot,
    ):
        status = (
            QualificationStatus.DECODE_OK
            if plan.action
            == QualificationAction.PROBE_AND_DECODE
            else QualificationStatus.METADATA_OK
        )

        return QualificationResult(
            status=status,
            reason="Simulated successful qualification",
            snapshot=snapshot,
        )

    def event(
        self,
        event_type,
        filename=None,
        path=None,
        received_bytes=None,
        status=None,
    ):
        self.offset += 100

        with self.connection:
            return self.connection.execute("""
                INSERT INTO log_events (
                    source_id, byte_offset,
                    raw_line, event_type,
                    username, filename, path,
                    bytes_received, status,
                    pid, client_ip
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                self.source_id,
                self.offset,
                event_type,
                event_type,
                "umbra_ftp",
                filename,
                path,
                received_bytes,
                status,
                1000,
                "192.0.2.1",
            )).lastrowid

    def create_file(
        self,
        filename="video.mp4",
        state="SUCCESS",
        received_bytes=1024,
    ):
        path = self.root / filename
        path.write_bytes(b"\x00" * 1024)

        if state != "NO_LOG":

            self.event(
                "STOR",
                filename=filename,
            )

            if state in ("SUCCESS", "FAILED"):
                self.event(
                    "UPLOAD",
                    path=f"/incoming/{filename}",
                    received_bytes=received_bytes,
                    status=(
                        "OK"
                        if state == "SUCCESS"
                        else "FAIL"
                    ),
                )

        while process_transfer_batch(
            self.connection,
            limit=100,
        ):
            pass

        return path

    def cycle(self, now, logs_ready=True, **kwargs):
        self.now = now

        return self.engine.run_cycle(
            logs_ready=logs_ready,
            **kwargs,
        )

    def record_count(self):
        return self.connection.execute("""
            SELECT COUNT(*)
            FROM qualification_results
        """).fetchone()[0]

    def test_first_cycle_waits_for_stability(self):
        self.create_file()

        report = self.cycle(0)

        self.assertEqual(report["waiting"], 1)
        self.assertEqual(report["qualified"], 0)

        self.runner.assert_not_called()

    def test_stable_file_is_qualified(self):
        self.create_file()

        self.cycle(0)
        report = self.cycle(15)

        self.assertEqual(report["qualified"], 1)
        self.assertEqual(report["METADATA_OK"], 1)

        self.assertEqual(self.record_count(), 1)

        self.runner.assert_called_once()

    def test_cache_prevents_duplicate_qualification(self):
        self.create_file()

        self.cycle(0)
        self.cycle(15)

        report = self.cycle(20)

        self.assertEqual(report["cache_hits"], 1)
        self.assertEqual(report["qualified"], 0)

        self.assertEqual(self.record_count(), 1)

        self.runner.assert_called_once()

    def test_active_transfer_is_not_qualified(self):
        self.create_file(
            state="IN_PROGRESS"
        )

        self.cycle(0)
        report = self.cycle(15)

        self.assertEqual(report["waiting"], 1)

        self.runner.assert_not_called()

    def test_no_log_file_requires_recovery(self):
        self.create_file(
            state="NO_LOG"
        )

        self.cycle(0)
        report = self.cycle(15)

        self.assertEqual(report["unconfirmed"], 1)

        self.runner.assert_not_called()

    def test_failed_transfer_requires_deep_decode(self):
        self.create_file(
            state="FAILED"
        )

        self.cycle(0)
        report = self.cycle(15)

        self.assertEqual(report["deep_decodes"], 1)
        self.assertEqual(report["DECODE_OK"], 1)

    def test_size_mismatch_requires_deep_decode(self):
        self.create_file(
            received_bytes=2048
        )

        self.cycle(0)
        report = self.cycle(15)

        self.assertEqual(report["deep_decodes"], 1)
        self.assertEqual(report["DECODE_OK"], 1)

    def test_qualification_budget(self):
        for number in range(6):
            self.create_file(
                filename=f"video_{number}.mp4"
            )

        self.cycle(0)
        report = self.cycle(15)

        self.assertEqual(report["qualified"], 4)
        self.assertEqual(report["budget_skipped"], 2)

        self.assertEqual(self.record_count(), 4)

    def test_deep_decoding_budget(self):
        for number in range(3):
            self.create_file(
                filename=f"video_{number}.mp4",
                state="FAILED",
            )

        self.cycle(0)
        report = self.cycle(15)

        self.assertEqual(report["qualified"], 1)
        self.assertEqual(report["deep_decodes"], 1)
        self.assertEqual(report["budget_skipped"], 2)

    def test_processing_rotates_between_files(self):
        self.engine = self.make_engine(
            max_jobs=1,
            max_deep_decodes=1,
        )

        first = self.create_file("a.mp4")
        second = self.create_file("b.mp4")

        self.cycle(0)
        self.cycle(15)
        self.cycle(20)

        processed = [
            call.args[0]
            for call in self.runner.call_args_list
        ]

        self.assertEqual(
            processed,
            [first, second],
        )

    def test_retry_respects_cooldown(self):
        self.create_file()

        def retry_result(path, plan, snapshot):
            return QualificationResult(
                status=QualificationStatus.RETRY,
                reason="Temporary tool failure",
                snapshot=snapshot,
            )

        self.runner.side_effect = retry_result

        self.cycle(0)
        self.cycle(15)

        report = self.cycle(20)

        self.assertEqual(report["deferred"], 1)
        self.assertEqual(self.runner.call_count, 1)

        report = self.cycle(75)

        self.assertEqual(report["qualified"], 1)
        self.assertEqual(self.runner.call_count, 2)

    def test_review_is_not_repeated(self):
        self.create_file()

        def review_result(path, plan, snapshot):
            return QualificationResult(
                status=QualificationStatus.REVIEW,
                reason="Invalid media",
                snapshot=snapshot,
            )

        self.runner.side_effect = review_result

        self.cycle(0)
        self.cycle(15)

        report = self.cycle(20)

        self.assertEqual(report["deferred"], 1)
        self.assertEqual(self.record_count(), 1)

        self.runner.assert_called_once()

    def test_unavailable_logs_reset_stability(self):
        self.create_file()

        self.cycle(0)

        report = self.cycle(
            10,
            logs_ready=False,
        )

        self.assertEqual(report["blocked"], 1)

        report = self.cycle(15)

        self.assertEqual(report["waiting"], 1)

        self.runner.assert_not_called()

    def test_transfer_backlog_blocks_qualification(self):
        self.create_file()

        self.cycle(0)

        self.event(
            "STOR",
            filename="other.mp4",
        )

        report = self.cycle(15)

        self.assertEqual(report["blocked"], 1)
        self.assertEqual(report["qualified"], 0)

        self.runner.assert_not_called()

    def test_missing_incoming_directory(self):
        self.root.rmdir()

        report = self.cycle(0)

        self.assertEqual(report["blocked"], 1)
        self.assertEqual(report["inspection_errors"], 1)

        self.runner.assert_not_called()

    def test_non_video_files_are_ignored(self):
        self.create_file(
            filename="test.txt"
        )

        self.cycle(0)
        report = self.cycle(15)

        self.assertEqual(report["inspected"], 0)

        self.runner.assert_not_called()

    def test_changed_file_requires_new_stability(self):
        path = self.create_file()

        self.cycle(0)
        self.cycle(15)

        with path.open("ab") as file:
            file.write(b"\x00" * 1024)

        report = self.cycle(20)

        self.assertEqual(report["waiting"], 1)
        self.assertEqual(report["qualified"], 0)

        report = self.cycle(35)

        self.assertEqual(report["qualified"], 1)
        self.assertEqual(report["deep_decodes"], 1)

        self.assertEqual(self.record_count(), 2)

    def test_stop_request_prevents_processing(self):
        self.create_file()

        stop_event = Event()
        stop_event.set()

        report = self.cycle(
            0,
            stop_event=stop_event,
        )

        self.assertEqual(report["qualified"], 0)

        self.runner.assert_not_called()


    def test_persistent_retry_after_engine_restart(self):
        self.create_file()

        def retry_result(path, plan, snapshot):
            return QualificationResult(
                status=QualificationStatus.RETRY,
                reason="Temporary tool failure",
                snapshot=snapshot,
            )

        self.runner.side_effect = retry_result

        self.cycle(0)
        self.cycle(15)

        self.engine = self.make_engine()

        self.cycle(20)
        report = self.cycle(35)

        self.assertEqual(report["retry_cooldown"], 1)
        self.assertEqual(report["qualified"], 0)

        report = self.cycle(94)

        self.assertEqual(report["retry_cooldown"], 1)

        report = self.cycle(95)

        self.assertEqual(report["qualified"], 1)
        self.assertEqual(self.record_count(), 2)

    def test_retry_limit_blocks_further_processing(self):
        self.create_file()

        def retry_result(path, plan, snapshot):
            return QualificationResult(
                status=QualificationStatus.RETRY,
                reason="Repeated tool failure",
                snapshot=snapshot,
            )

        self.runner.side_effect = retry_result

        self.cycle(0)
        self.cycle(15)
        self.cycle(75)
        self.cycle(135)

        report = self.cycle(195)

        self.assertEqual(report["retry_limit"], 1)
        self.assertEqual(report["qualified"], 0)
        self.assertEqual(self.record_count(), 3)
        self.assertEqual(self.runner.call_count, 3)

        self.engine = self.make_engine()

        self.cycle(200)
        report = self.cycle(215)

        self.assertEqual(report["retry_limit"], 1)
        self.assertEqual(self.runner.call_count, 3)

    def test_review_persists_after_engine_restart(self):
        self.create_file()

        def review_result(path, plan, snapshot):
            return QualificationResult(
                status=QualificationStatus.REVIEW,
                reason="Media requires manual review",
                snapshot=snapshot,
            )

        self.runner.side_effect = review_result

        self.cycle(0)
        self.cycle(15)

        self.engine = self.make_engine()

        self.cycle(20)
        report = self.cycle(35)

        self.assertEqual(report["review_hold"], 1)
        self.assertEqual(report["qualified"], 0)
        self.assertEqual(self.record_count(), 1)

        self.runner.assert_called_once()

    def test_changed_file_releases_review_hold(self):
        path = self.create_file()

        def review_result(path, plan, snapshot):
            return QualificationResult(
                status=QualificationStatus.REVIEW,
                reason="Media requires manual review",
                snapshot=snapshot,
            )

        self.runner.side_effect = review_result

        self.cycle(0)
        self.cycle(15)

        with path.open("ab") as file:
            file.write(b"\\x00" * 1024)

        self.runner.side_effect = self.successful_result

        self.cycle(20)
        report = self.cycle(35)

        self.assertEqual(report["review_hold"], 0)
        self.assertEqual(report["qualified"], 1)
        self.assertEqual(report["DECODE_OK"], 1)

        self.assertEqual(self.record_count(), 2)

    def test_configurable_retry_limit(self):
        self.engine = self.make_engine(
            max_retries=1,
        )

        self.create_file()

        def retry_result(path, plan, snapshot):
            return QualificationResult(
                status=QualificationStatus.RETRY,
                reason="Temporary failure",
                snapshot=snapshot,
            )

        self.runner.side_effect = retry_result

        self.cycle(0)
        self.cycle(15)

        report = self.cycle(20)

        self.assertEqual(report["retry_limit"], 1)
        self.assertEqual(report["qualified"], 0)

        self.runner.assert_called_once()


    def recovery_cycle(self, now, logs_ready=True):
        return self.cycle(
            now,
            logs_ready=logs_ready,
            recovery_only=True,
            offline_confirmed=True,
        )

    def test_recovery_requires_explicit_confirmation(self):
        self.create_file(state="NO_LOG")

        with self.assertRaises(ValueError):
            self.cycle(
                0,
                recovery_only=True,
            )

        self.runner.assert_not_called()

    def test_recovery_preserves_no_log_evidence(self):
        self.create_file(state="NO_LOG")

        self.recovery_cycle(0)
        report = self.recovery_cycle(15)

        self.assertEqual(report["qualified"], 1)
        self.assertEqual(report["deep_decodes"], 1)
        self.assertEqual(report["DECODE_OK"], 1)

        row = self.connection.execute("""
            SELECT transfer_evidence, status
            FROM qualification_results
        """).fetchone()

        self.assertEqual(
            tuple(row),
            ("NO_LOG", "DECODE_OK"),
        )

    def test_recovery_cache_survives_restart(self):
        self.create_file(state="NO_LOG")

        self.recovery_cycle(0)
        self.recovery_cycle(15)

        self.engine = self.make_engine()

        self.recovery_cycle(20)
        report = self.recovery_cycle(35)

        self.assertEqual(report["cache_hits"], 1)
        self.assertEqual(report["qualified"], 0)
        self.assertEqual(self.record_count(), 1)

        self.runner.assert_called_once()

    def test_normal_mode_does_not_reuse_recovery_cache(self):
        self.create_file(state="NO_LOG")

        self.recovery_cycle(0)
        self.recovery_cycle(15)

        report = self.cycle(20)

        self.assertEqual(report["stable"], 0)
        self.assertEqual(report["waiting"], 1)

        report = self.cycle(35)

        self.assertEqual(report["unconfirmed"], 1)
        self.assertEqual(report["cache_hits"], 0)
        self.assertEqual(report["qualified"], 0)

        self.runner.assert_called_once()

    def test_recovery_skips_unsupported_transfer_states(self):
        self.create_file("success.mp4", state="SUCCESS")
        self.create_file("failed.mp4", state="FAILED")
        self.create_file("active.mp4", state="IN_PROGRESS")

        self.create_file("ambiguous.mp4", state="SUCCESS")
        self.create_file("ambiguous.mp4", state="SUCCESS")

        self.recovery_cycle(0)
        report = self.recovery_cycle(15)

        self.assertEqual(report["recovery_skipped"], 2)
        self.assertEqual(report["waiting"], 1)
        self.assertEqual(report["unconfirmed"], 1)
        self.assertEqual(report["qualified"], 0)

        self.runner.assert_not_called()

    def test_unknown_transfer_can_be_recovered(self):
        self.create_file(state="IN_PROGRESS")

        with self.connection:
            self.connection.execute("""
                UPDATE transfer_attempts
                SET state = 'UNKNOWN',
                    reason = 'No upload outcome before timeout'
                WHERE state = 'IN_PROGRESS'
            """)

        self.recovery_cycle(0)
        report = self.recovery_cycle(15)

        self.assertEqual(report["DECODE_OK"], 1)

        row = self.connection.execute("""
            SELECT transfer_evidence, status
            FROM qualification_results
        """).fetchone()

        self.assertEqual(
            tuple(row),
            ("UNKNOWN", "DECODE_OK"),
        )

    def test_recovery_respects_decoding_budget(self):
        for number in range(3):
            self.create_file(
                filename=f"unknown_{number}.mp4",
                state="NO_LOG",
            )

        self.recovery_cycle(0)
        report = self.recovery_cycle(15)

        self.assertEqual(report["qualified"], 1)
        self.assertEqual(report["deep_decodes"], 1)
        self.assertEqual(report["budget_skipped"], 2)

        report = self.recovery_cycle(20)

        self.assertEqual(report["qualified"], 1)
        self.assertEqual(report["cache_hits"], 1)
        self.assertEqual(report["budget_skipped"], 1)

    def test_recovery_requires_available_logs(self):
        self.create_file(state="NO_LOG")

        self.recovery_cycle(0)

        report = self.recovery_cycle(
            15,
            logs_ready=False,
        )

        self.assertEqual(report["blocked"], 1)
        self.assertEqual(report["qualified"], 0)

        self.runner.assert_not_called()


if __name__ == "__main__":
    unittest.main()