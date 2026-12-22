"""Resolve persistent transfer evidence for local media files."""

from dataclasses import dataclass
from pathlib import Path

from .file_resolver import (
    DEFAULT_INCOMING_ROOT,
    DEFAULT_FTP_DIRECTORY,
    resolve_stor_filename,
    resolve_upload_path,
)

from .qualification_policy import TransferEvidence


DEFAULT_FTP_USERNAME = "umbra_ftp"


@dataclass(frozen=True)
class FileTransferEvidence:
    evidence: TransferEvidence
    received_bytes: int | None = None
    start_event_id: int | None = None
    outcome_event_id: int | None = None


@dataclass(frozen=True)
class TransferEvidenceIndex:
    incoming_root: Path
    caught_up: bool
    entries: dict

    def lookup(self, path):
        """Return transfer evidence for a configured local file."""

        path = Path(path)

        if (
            path.parent != self.incoming_root
            or ".." in path.parts
        ):
            raise ValueError(
                "File outside configured incoming directory"
            )

        if not self.caught_up:
            raise RuntimeError(
                "Transfer correlation has not caught up"
            )

        return self.entries.get(
            path,
            FileTransferEvidence(
                evidence=TransferEvidence.NO_LOG,
            ),
        )


def _resolve_path(resolver, value, root, directory):
    """Resolve a logged path without trusting invalid input."""

    try:
        return resolver(value, root, directory)

    except ValueError:
        return None


def _resolve_candidates(candidates):
    """Choose evidence conservatively when attempts overlap."""

    for candidate in candidates:
        if candidate.evidence == TransferEvidence.IN_PROGRESS:
            return candidate

    if len(candidates) != 1:
        return FileTransferEvidence(
            evidence=TransferEvidence.AMBIGUOUS,
        )

    return candidates[0]


def build_transfer_evidence_index(
    connection,
    incoming_root=DEFAULT_INCOMING_ROOT,
    ftp_directory=DEFAULT_FTP_DIRECTORY,
    ftp_username=DEFAULT_FTP_USERNAME,
):
    """Build a consistent, read-only view of transfer evidence."""

    root = Path(incoming_root)

    if not root.is_absolute() or ".." in root.parts:
        raise ValueError("Invalid incoming directory")

    if (
        not isinstance(ftp_username, str)
        or not ftp_username
    ):
        raise ValueError("Invalid FTP username")

    # Validate the configured FTP directory.
    resolve_stor_filename(
        "validation.mp4",
        root,
        ftp_directory,
    )

    if connection.in_transaction:
        raise ValueError(
            "An active transaction already exists"
        )

    candidates = {}

    def add(path, evidence):
        if path is not None:
            candidates.setdefault(path, []).append(
                evidence
            )

    connection.execute("BEGIN")

    try:
        cursor = connection.execute("""
            SELECT last_event_id, upload_directory
            FROM transfer_cursor
            WHERE id = 1
        """).fetchone()

        if cursor is None:
            raise ValueError(
                "Transfer store not initialized"
            )

        last_event_id, stored_directory = cursor

        if stored_directory != str(ftp_directory):
            raise ValueError(
                "FTP directory does not match transfer store"
            )

        latest_event = connection.execute("""
            SELECT COALESCE(MAX(id), 0)
            FROM log_events
        """).fetchone()[0]

        if last_event_id != latest_event:
            return TransferEvidenceIndex(
                incoming_root=root,
                caught_up=False,
                entries={},
            )

        rows = connection.execute("""
            SELECT t.state,
                   t.start_event_id,
                   t.outcome_event_id,
                   s.filename,
                   s.username,
                   o.path,
                   o.username,
                   o.bytes_received
            FROM transfer_attempts AS t
            JOIN log_events AS s
                ON s.id = t.start_event_id
            LEFT JOIN log_events AS o
                ON o.id = t.outcome_event_id
            WHERE s.username = ?
               OR s.username IS NULL
               OR o.username = ?
        """, (
            ftp_username,
            ftp_username,
        ))

        for row in rows:

            (
                state,
                start_id,
                outcome_id,
                filename,
                start_username,
                upload_path,
                outcome_username,
                received_bytes,
            ) = row

            start_path = _resolve_path(
                resolve_stor_filename,
                filename,
                root,
                ftp_directory,
            )

            outcome_path = _resolve_path(
                resolve_upload_path,
                upload_path,
                root,
                ftp_directory,
            )

            if start_username != ftp_username:

                ambiguous = FileTransferEvidence(
                    evidence=TransferEvidence.AMBIGUOUS,
                )

                for path in {start_path, outcome_path}:
                    add(path, ambiguous)

                continue

            evidence = TransferEvidence(state)

            if evidence in (
                TransferEvidence.SUCCESS,
                TransferEvidence.FAILED,
            ):
                if (
                    start_path is None
                    or start_path != outcome_path
                    or outcome_username != ftp_username
                ):
                    ambiguous = FileTransferEvidence(
                        evidence=TransferEvidence.AMBIGUOUS,
                    )

                    for path in {start_path, outcome_path}:
                        add(path, ambiguous)

                    continue

            if (
                type(received_bytes) is not int
                or received_bytes < 0
            ):
                received_bytes = None

            add(
                start_path,
                FileTransferEvidence(
                    evidence=evidence,
                    received_bytes=received_bytes,
                    start_event_id=start_id,
                    outcome_event_id=outcome_id,
                ),
            )

        # Upload results without a correlated transfer
        # must not be interpreted as confirmed transfers.
        unmatched = connection.execute("""
            SELECT e.path
            FROM log_events AS e
            LEFT JOIN transfer_attempts AS t
                ON t.outcome_event_id = e.id
            WHERE e.event_type = 'UPLOAD'
              AND t.outcome_event_id IS NULL
              AND (
                  e.username = ?
                  OR e.username IS NULL
              )
        """, (ftp_username,))

        for (upload_path,) in unmatched:

            path = _resolve_path(
                resolve_upload_path,
                upload_path,
                root,
                ftp_directory,
            )

            add(
                path,
                FileTransferEvidence(
                    evidence=TransferEvidence.AMBIGUOUS,
                ),
            )

        entries = {
            path: _resolve_candidates(items)
            for path, items in candidates.items()
        }

        return TransferEvidenceIndex(
            incoming_root=root,
            caught_up=True,
            entries=entries,
        )

    finally:
        # End the read transaction without changing data.
        connection.rollback()