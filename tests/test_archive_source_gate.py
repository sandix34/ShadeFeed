"""Integration tests for conservative archive source verification."""

import hashlib
import os
import sqlite3
import tempfile
import unittest

from dataclasses import replace
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from wildlife_station.ingestion.sqlite_store import (
    connect_database,
    initialize_database,
    register_source,
    get_checkpoint,
    store_event,
)

from wildlife_station.ingestion.transfer_store import (
    initialize_transfer_store,
    process_transfer_batch,
)

from wildlife_station.ingestion.qualification_store import (
    initialize_qualification_store,
    QUALIFICATION_VERSION,
)

from wildlife_station.ingestion.file_snapshot import (
    FileChangedError,
    inspect_file,
)

from wildlife_station.storage.block_device import (
    BlockDeviceTopology,
    FilesystemIdentity,
)

from wildlife_station.storage.ingestion_source_identity import (
    enroll_ingestion_source,
)

from wildlife_station.storage.archive_eligibility import (
    ArchiveEligibility,
    ArchiveEligibilityState,
)

from wildlife_station.storage.content_identity import (
    ContentIdentity,
    calculate_content_identity,
)

from wildlife_station.storage import archive_source_gate as gate

from wildlife_station.storage.archive_source_gate import (
    ArchiveSourceState,
    assess_archive_source,
)


IDENTITY_MODULE = (
    "wildlife_station.storage.ingestion_source_identity"
)


class ArchiveSourceGateTests(unittest.TestCase):

    def setUp(self):

        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)

        self.root = Path(self.temporary.name)

        self.incoming = self.root / "incoming"
        self.incoming.mkdir()

        self.path = self.incoming / "video.mp4"

        self.original = b"ShadeFeed synthetic recording"
        self.path.write_bytes(self.original)

        self.snapshot = inspect_file(self.path)

        self.log = self.root / "vsftpd.log"
        self.log.touch()

        self.database = self.root / "ingestion.db"

        self.writer = connect_database(self.database)
        self.addCleanup(self.writer.close)

        self.writer.execute("PRAGMA journal_mode = WAL")

        initialize_database(self.writer)

        initialize_transfer_store(
            self.writer, "/incoming"
        )

        initialize_qualification_store(self.writer)

        info = self.log.stat()

        self.log_source_id = register_source(
            self.writer,
            info.st_dev,
            info.st_ino,
            1,
            str(self.log),
        )

        self.start_id = self.add_event(
            "STOR",
            filename=self.path.name,
        )

        self.outcome_id = self.add_event(
            "UPLOAD",
            path="/incoming/video.mp4",
            status="OK",
            bytes_received=self.snapshot.size,
        )

        process_transfer_batch(self.writer)

        self.insert_qualification()

        database_info = self.database.stat()

        filesystem = FilesystemIdentity(
            filesystem_uuid="test-uuid",
            device_path=Path("/dev/test"),
            topology=BlockDeviceTopology(
                device=(
                    os.major(database_info.st_dev),
                    os.minor(database_info.st_dev),
                ),
                disk_device=(8, 0),
                kernel_name="test1",
                disk_name="test",
            ),
        )

        patcher = patch(
            IDENTITY_MODULE + ".resolve_filesystem_uuid",
            return_value=filesystem,
        )

        patcher.start()
        self.addCleanup(patcher.stop)

        self.binding = enroll_ingestion_source(
            self.database,
            "test-uuid",
            str(uuid4()),
        )

    def add_event(self, kind, **fields):

        offset = get_checkpoint(
            self.writer,
            self.log_source_id,
        )

        raw = f"synthetic event {offset}\n"

        event = {
            "event": kind,
            "pid": 42,
            "username": "umbra_ftp",
            "client_ip": "192.0.2.1",
        }

        event.update(fields)

        with self.log.open("ab") as stream:
            stream.write(raw.encode("utf-8"))

        store_event(
            self.writer,
            self.log_source_id,
            offset,
            offset + len(raw.encode("utf-8")),
            raw,
            event,
        )

        return self.writer.execute(
            """
            SELECT MAX(id)
            FROM log_events
            """
        ).fetchone()[0]

    def insert_qualification(
        self,
        *,
        path=None,
        evidence="SUCCESS",
    ):

        if path is None:
            path = self.path

        successful = evidence == "SUCCESS"

        snapshot = self.snapshot

        with self.writer:

            self.writer.execute(
                """
                INSERT INTO qualification_results (
                    path,
                    device,
                    inode,
                    size,
                    mtime_ns,
                    ctime_ns,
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
                    ?, ?, ?, ?, ?, ?, ?, ?,
                    ?, ?, ?, ?, ?, ?, ?
                )
                """,
                (
                    str(path),
                    snapshot.device,
                    snapshot.inode,
                    snapshot.size,
                    snapshot.mtime_ns,
                    snapshot.ctime_ns,
                    evidence,
                    snapshot.size if successful else None,
                    self.start_id if successful else None,
                    self.outcome_id if successful else None,
                    "PROBE" if successful else "PROBE_AND_DECODE",
                    "Synthetic qualification",
                    "METADATA_OK" if successful else "DECODE_OK",
                    "{}",
                    QUALIFICATION_VERSION,
                ),
            )

    def append(self, path, data):

        with path.open("ab") as stream:
            stream.write(data)

    def assess(self, *, binding=None, path=None):

        return assess_archive_source(
            self.binding if binding is None else binding,
            self.path if path is None else path,
            incoming_root=self.incoming,
            log_path=self.log,
        )

    def assert_state(self, state, **kwargs):

        result = self.assess(**kwargs)

        self.assertEqual(result.state, state)

        self.assertEqual(
            result.ready,
            state == ArchiveSourceState.READY,
        )

        if state != ArchiveSourceState.READY:
            self.assertIsNone(result.identity)

        return result

    def test_complete_source_is_ready(self):

        result = self.assert_state(
            ArchiveSourceState.READY
        )

        expected = hashlib.sha256(
            self.original
        ).hexdigest()

        self.assertEqual(
            result.identity.sha256,
            expected,
        )

        self.assertEqual(
            result.identity.snapshot,
            self.snapshot,
        )

        self.assertEqual(
            result.source_id,
            self.binding.source_id,
        )

        self.assertEqual(
            inspect_file(self.path),
            self.snapshot,
        )

    def test_repeated_assessment_preserves_evidence(self):

        before = self.writer.execute(
            "SELECT * FROM qualification_results"
        ).fetchall()

        first = self.assess()
        second = self.assess()

        self.assertTrue(first.ready)
        self.assertEqual(first, second)

        after = self.writer.execute(
            "SELECT * FROM qualification_results"
        ).fetchall()

        self.assertEqual(before, after)
        self.assertEqual(self.path.read_bytes(), self.original)

    def test_unread_log_blocks_hashing(self):

        self.append(self.log, b"unread event\n")

        with patch.object(
            gate, "calculate_content_identity"
        ) as hashing:

            self.assert_state(ArchiveSourceState.WAIT)

            hashing.assert_not_called()

    def test_unsupported_archive_requires_review(self):

        (self.root / "vsftpd.log.1.gz").touch()

        self.assert_state(ArchiveSourceState.REVIEW)

    def test_inconsistent_log_requires_review(self):

        self.log.write_bytes(b"")

        self.assert_state(ArchiveSourceState.REVIEW)

    def test_missing_log_waits(self):

        self.log.unlink()

        self.assert_state(ArchiveSourceState.WAIT)

    def test_unqualified_recording_waits(self):

        path = self.incoming / "pending.mp4"
        path.write_bytes(b"pending recording")

        self.assert_state(
            ArchiveSourceState.WAIT,
            path=path,
        )

    def test_uncertain_recording_requires_review(self):

        self.insert_qualification(evidence="UNKNOWN")

        self.assert_state(ArchiveSourceState.REVIEW)

    def test_stale_snapshot_requires_review(self):

        self.append(self.path, b"changed")

        self.assert_state(ArchiveSourceState.REVIEW)

    def test_active_transfer_blocks_source(self):

        self.add_event(
            "STOR",
            filename=self.path.name,
        )

        process_transfer_batch(self.writer)

        self.assert_state(ArchiveSourceState.WAIT)

    def test_wrong_ingestion_inode_requires_review(self):

        binding = replace(
            self.binding,
            inode=self.binding.inode + 1,
        )

        with patch.object(
            gate, "calculate_content_identity"
        ) as hashing:

            self.assert_state(
                ArchiveSourceState.REVIEW,
                binding=binding,
            )

            hashing.assert_not_called()

    def test_wrong_ingestion_anchor_requires_review(self):

        digest = self.binding.anchor_sha256

        wrong_digest = (
            ("0" if digest[0] != "0" else "1")
            + digest[1:]
        )

        self.assert_state(
            ArchiveSourceState.REVIEW,
            binding=replace(
                self.binding,
                anchor_sha256=wrong_digest,
            ),
        )

    def test_symbolic_link_source_requires_review(self):

        target = self.incoming / "other.mp4"

        self.path.rename(target)
        self.path.symlink_to(target)

        self.assert_state(ArchiveSourceState.REVIEW)

    def test_missing_recording_waits(self):

        self.path.unlink()

        self.assert_state(ArchiveSourceState.WAIT)

    def test_invalid_source_paths_rejected(self):

        for path in (
            Path("relative.mp4"),
            self.root / "outside.mp4",
            self.incoming / ".hidden.mp4",
            self.incoming / "video.txt",
            self.incoming / "nested" / "video.mp4",
        ):

            with self.subTest(path=path):

                with self.assertRaises(ValueError):
                    self.assess(path=path)

    def test_invalid_binding_rejected(self):

        with self.assertRaises(ValueError):

            assess_archive_source(
                None,
                self.path,
                incoming_root=self.incoming,
                log_path=self.log,
            )

    def test_file_change_during_hash_waits(self):

        with patch.object(
            gate,
            "calculate_content_identity",
            side_effect=FileChangedError("Changed"),
        ):
            self.assert_state(ArchiveSourceState.WAIT)

    def test_hash_access_failure_waits(self):

        with patch.object(
            gate,
            "calculate_content_identity",
            side_effect=OSError("Read failed"),
        ):
            self.assert_state(ArchiveSourceState.WAIT)

    def test_invalid_file_during_hash_waits(self):

        with patch.object(
            gate,
            "calculate_content_identity",
            side_effect=ValueError("Invalid file"),
        ):
            self.assert_state(ArchiveSourceState.WAIT)

    def test_mismatched_hash_snapshot_requires_review(self):

        identity = ContentIdentity(
            sha256="a" * 64,
            snapshot=replace(
                self.snapshot,
                inode=self.snapshot.inode + 1,
            ),
        )

        with patch.object(
            gate,
            "calculate_content_identity",
            return_value=identity,
        ):
            self.assert_state(ArchiveSourceState.REVIEW)

    def test_incomplete_candidate_requires_review(self):

        assessment = ArchiveEligibility(
            path=self.path,
            state=ArchiveEligibilityState.CANDIDATE,
            reason="Incomplete synthetic evidence",
            snapshot=self.snapshot,
        )

        with patch.object(
            gate,
            "inspect_archive_candidate",
            return_value=assessment,
        ):
            self.assert_state(ArchiveSourceState.REVIEW)

    def test_file_change_after_hash_blocks_source(self):

        def changing_hash(path, snapshot):

            result = calculate_content_identity(
                path, snapshot
            )

            self.append(path, b"changed")

            return result

        with patch.object(
            gate,
            "calculate_content_identity",
            side_effect=changing_hash,
        ):
            self.assert_state(ArchiveSourceState.REVIEW)

    def test_new_log_during_hash_blocks_source(self):

        def changing_hash(path, snapshot):

            result = calculate_content_identity(
                path, snapshot
            )

            self.append(
                self.log, b"new event\n"
            )

            return result

        with patch.object(
            gate,
            "calculate_content_identity",
            side_effect=changing_hash,
        ):
            self.assert_state(ArchiveSourceState.WAIT)

    def test_new_uncertain_qualification_during_hash(self):

        def changing_hash(path, snapshot):

            result = calculate_content_identity(
                path, snapshot
            )

            self.insert_qualification(
                evidence="UNKNOWN"
            )

            return result

        with patch.object(
            gate,
            "calculate_content_identity",
            side_effect=changing_hash,
        ):
            self.assert_state(ArchiveSourceState.REVIEW)

    def test_unrelated_database_commit_during_hash_waits(self):

        def changing_hash(path, snapshot):

            result = calculate_content_identity(
                path, snapshot
            )

            self.insert_qualification(
                path=self.incoming / "unrelated.mp4"
            )

            return result

        with patch.object(
            gate,
            "calculate_content_identity",
            side_effect=changing_hash,
        ):
            self.assert_state(ArchiveSourceState.WAIT)

    def test_anchor_change_during_hash_requires_review(self):

        def changing_hash(path, snapshot):

            result = calculate_content_identity(
                path, snapshot
            )

            with self.writer:

                self.writer.execute(
                    """
                    UPDATE qualification_results
                    SET plan_reason = 'Modified history'
                    WHERE id = ?
                    """,
                    (self.binding.anchor_id,),
                )

            return result

        with patch.object(
            gate,
            "calculate_content_identity",
            side_effect=changing_hash,
        ):
            self.assert_state(ArchiveSourceState.REVIEW)

    def test_final_snapshot_mismatch_waits(self):

        changed = replace(
            self.snapshot,
            mtime_ns=self.snapshot.mtime_ns + 1,
        )

        with patch.object(
            gate,
            "inspect_file",
            return_value=changed,
        ):
            self.assert_state(ArchiveSourceState.WAIT)

    def test_temporary_sqlite_failure_waits(self):

        with patch.object(
            gate,
            "open_bound_ingestion",
            side_effect=sqlite3.OperationalError(
                "Database unavailable"
            ),
        ):
            self.assert_state(ArchiveSourceState.WAIT)


if __name__ == "__main__":
    unittest.main()
