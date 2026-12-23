"""Persist transfer correlation results for ShadeFeed."""

from .transfer_expiry import EXPIRY_REASON
from pathlib import PurePosixPath
import sqlite3

from .transfer_manager import (
    event_context,
    is_transfer_candidate,
)


def initialize_transfer_store(connection, upload_directory):
    """Initialize the persistent transfer tracking schema."""

    directory = PurePosixPath(upload_directory)

    if not directory.is_absolute() or ".." in directory.parts:
        raise ValueError("Invalid FTPS upload directory")

    with connection:
        connection.execute("BEGIN")

        connection.execute("""
            CREATE TABLE IF NOT EXISTS transfer_attempts (
                start_event_id INTEGER PRIMARY KEY,
                outcome_event_id INTEGER UNIQUE,
                state TEXT NOT NULL,
                reason TEXT,

                FOREIGN KEY (start_event_id)
                    REFERENCES log_events(id),

                FOREIGN KEY (outcome_event_id)
                    REFERENCES log_events(id),

                CHECK (
                    (state = 'IN_PROGRESS'
                        AND outcome_event_id IS NULL
                        AND reason IS NULL)

                    OR

                    (state IN ('SUCCESS', 'FAILED')
                        AND outcome_event_id IS NOT NULL
                        AND reason IS NULL)

                    OR

                    (state = 'UNKNOWN'
                        AND outcome_event_id IS NULL
                        AND reason IS NOT NULL)
                )
            )
        """)

        connection.execute("""
            CREATE TABLE IF NOT EXISTS unmatched_outcomes (
                event_id INTEGER PRIMARY KEY,
                reason TEXT NOT NULL,

                FOREIGN KEY (event_id)
                    REFERENCES log_events(id)
            )
        """)

        connection.execute("""
            CREATE TABLE IF NOT EXISTS unmatched_candidates (
                outcome_event_id INTEGER NOT NULL,
                start_event_id INTEGER NOT NULL,

                PRIMARY KEY (outcome_event_id, start_event_id),

                FOREIGN KEY (outcome_event_id)
                    REFERENCES unmatched_outcomes(event_id),

                FOREIGN KEY (start_event_id)
                    REFERENCES transfer_attempts(start_event_id)
            )
        """)

        connection.execute("""
            CREATE TABLE IF NOT EXISTS transfer_cursor (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                last_event_id INTEGER NOT NULL DEFAULT 0,
                upload_directory TEXT NOT NULL,

                CHECK (last_event_id >= 0)
            )
        """)

        connection.execute("""
            CREATE INDEX IF NOT EXISTS idx_transfer_state
            ON transfer_attempts(state)
        """)

        connection.execute("""
            INSERT INTO transfer_cursor (
                id, last_event_id, upload_directory
            )
            VALUES (1, 0, ?)
            ON CONFLICT (id) DO NOTHING
        """, (str(directory),))

        stored_directory = connection.execute("""
            SELECT upload_directory
            FROM transfer_cursor
            WHERE id = 1
        """).fetchone()[0]

        if stored_directory != str(directory):
            raise ValueError("FTPS upload directory changed")

def get_transfer_cursor(connection):
    """Return the last processed log event ID."""

    result = connection.execute("""
        SELECT last_event_id
        FROM transfer_cursor
        WHERE id = 1
    """).fetchone()

    if result is None:
        raise ValueError("Transfer store not initialized")

    return result[0]


def fetch_events(connection, query, parameters):
    """Return selected log events as dictionaries."""

    cursor = connection.cursor()
    cursor.row_factory = sqlite3.Row

    try:
        return [
            dict(row)
            for row in cursor.execute(query, parameters)
        ]
    finally:
        cursor.close()

def find_pending_starts(connection, event):
    """Find pending or expired attempts in the same context."""

    context = event_context(event)

    if context is None:
        return []

    return fetch_events(connection, """
        SELECT e.*
        FROM transfer_attempts AS t
        JOIN log_events AS e
            ON e.id = t.start_event_id
        WHERE (
            t.state = 'IN_PROGRESS'
            OR (
                t.state = 'UNKNOWN'
                AND t.reason = ?
            )
        )
          AND e.source_id = ?
          AND e.pid = ?
          AND e.username = ?
          AND e.client_ip = ?
          AND e.byte_offset < ?
        ORDER BY e.byte_offset
    """, (EXPIRY_REASON, *context, event["byte_offset"]))


def mark_unknown(connection, start_event_id, reason):
    """Mark an unresolved attempt as indeterminate."""

    connection.execute("""
        UPDATE transfer_attempts
        SET state = 'UNKNOWN', reason = ?
        WHERE start_event_id = ?
          AND (
              state = 'IN_PROGRESS'
              OR (
                  state = 'UNKNOWN'
                  AND reason = ?
              )
          )
    """, (reason, start_event_id, EXPIRY_REASON))

def apply_transfer_event(connection, event, upload_directory):
    """Apply one log event within the current transaction."""

    kind = event["event_type"]
    event_id = event["id"]

    if kind == "STOR":
        if event_context(event) is None or not event.get("filename"):
            state = "UNKNOWN"
            reason = "Missing transfer context"
        else:
            state = "IN_PROGRESS"
            reason = None

        connection.execute("""
            INSERT INTO transfer_attempts (
                start_event_id, state, reason
            )
            VALUES (?, ?, ?)
        """, (event_id, state, reason))

    elif kind == "UPLOAD":
        candidates = [
            start
            for start in find_pending_starts(connection, event)
            if is_transfer_candidate(
                start, event, upload_directory
            )
        ]

        if len(candidates) == 1:
            state = (
                "SUCCESS"
                if event["status"] == "OK"
                else "FAILED"
            )

            connection.execute("""
                UPDATE transfer_attempts
                SET state = ?,
                    outcome_event_id = ?,
                    reason = NULL
                WHERE start_event_id = ?
                  AND (
                      state = 'IN_PROGRESS'
                      OR (
                          state = 'UNKNOWN'
                          AND reason = ?
                      )
                  )
            """, (
                state,
                event_id,
                candidates[0]["id"],
                EXPIRY_REASON,
            ))

        else:
            reason = (
                "Ambiguous STOR candidates"
                if candidates
                else "No matching STOR"
            )

            connection.execute("""
                INSERT INTO unmatched_outcomes (
                    event_id, reason
                )
                VALUES (?, ?)
            """, (event_id, reason))

            for start in candidates:
                connection.execute("""
                    INSERT INTO unmatched_candidates (
                        outcome_event_id, start_event_id
                    )
                    VALUES (?, ?)
                """, (event_id, start["id"]))

                mark_unknown(
                    connection, start["id"], reason
                )

    elif (
        kind == "FTP_RESPONSE"
        and event.get("response_code") in (221, 421)
    ):
        for start in find_pending_starts(connection, event):
            mark_unknown(
                connection,
                start["id"],
                "Session ended without upload outcome",
            )


def process_transfer_batch(connection, limit=500):
    """Process a bounded batch and advance the cursor atomically."""

    if type(limit) is not int or limit <= 0:
        raise ValueError("Invalid batch limit")

    if connection.in_transaction:
        raise ValueError("An active transaction already exists")

    with connection:
        connection.execute("BEGIN IMMEDIATE")

        last_event_id = get_transfer_cursor(connection)

        upload_directory = connection.execute("""
            SELECT upload_directory
            FROM transfer_cursor
            WHERE id = 1
        """).fetchone()[0]

        events = fetch_events(connection, """
            SELECT *
            FROM log_events
            WHERE id > ?
            ORDER BY id
            LIMIT ?
        """, (last_event_id, limit))

        if not events:
            return 0

        for event in events:
            apply_transfer_event(
                connection, event, upload_directory
            )

        connection.execute("""
            UPDATE transfer_cursor
            SET last_event_id = ?
            WHERE id = 1
        """, (events[-1]["id"],))

        return len(events)

def expire_pending_attempts(
    connection,
    expiry,
    eligible_source_ids,
):
    """Expire observed attempts after log processing catches up."""

    if connection.in_transaction:
        raise ValueError("An active transaction already exists")

    eligible = set(eligible_source_ids)

    with connection:
        connection.execute("BEGIN IMMEDIATE")

        cursor = get_transfer_cursor(connection)

        latest_event = connection.execute("""
            SELECT COALESCE(MAX(id), 0)
            FROM log_events
        """).fetchone()[0]

        if cursor != latest_event:
            expiry.observe([])
            return 0

        pending = connection.execute("""
            SELECT t.start_event_id, e.source_id
            FROM transfer_attempts AS t
            JOIN log_events AS e
                ON e.id = t.start_event_id
            WHERE t.state = 'IN_PROGRESS'
        """).fetchall()

        observed = [
            event_id
            for event_id, source_id in pending
            if source_id in eligible
        ]

        expired = expiry.observe(observed)

        for event_id in expired:
            mark_unknown(
                connection,
                event_id,
                EXPIRY_REASON,
            )

        return len(expired)