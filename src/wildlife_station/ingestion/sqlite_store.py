"""Manage persistent ingestion data for ShadeFeed."""

import sqlite3


def connect_database(db_path):
    """Open a SQLite database connection."""
    connection = sqlite3.connect(db_path)
    connection.execute("PRAGMA foreign_keys = ON")

    return connection

def initialize_database(connection):
    """Initialize the ingestion database schema."""
    with connection:
        connection.execute("""
            CREATE TABLE IF NOT EXISTS log_sources (
                id INTEGER PRIMARY KEY,
                device INTEGER NOT NULL,
                inode INTEGER NOT NULL,
                generation INTEGER NOT NULL,
                path TEXT NOT NULL,
                UNIQUE (device, inode, generation)
            )
        """)
        connection.execute("""
            CREATE TABLE IF NOT EXISTS log_events (
                id INTEGER PRIMARY KEY,
                source_id INTEGER NOT NULL,
                byte_offset INTEGER NOT NULL,
                raw_line TEXT NOT NULL,
                event_type TEXT NOT NULL,
                timestamp TEXT,
                pid INTEGER,
                username TEXT,
                client_ip TEXT,
                filename TEXT,
                path TEXT,
                status TEXT,
                bytes_received INTEGER,
                speed REAL,
                response_code INTEGER,
                response_text TEXT,
                FOREIGN KEY (source_id)
                    REFERENCES log_sources(id),
                UNIQUE (source_id, byte_offset),
                CHECK (byte_offset >= 0)
            )
        """)

        connection.execute("""
            CREATE TABLE IF NOT EXISTS log_checkpoints (
                source_id INTEGER PRIMARY KEY,
                next_offset INTEGER NOT NULL DEFAULT 0,
                updated_at TEXT NOT NULL,
                FOREIGN KEY (source_id)
                    REFERENCES log_sources(id),
                CHECK (next_offset >= 0)
            )
        """)

def register_source(connection, device, inode, generation, path):
    """Register a log source and return its database ID."""
    with connection:
        connection.execute("""
            INSERT INTO log_sources
                (device, inode, generation, path)
            VALUES (?, ?, ?, ?)
            ON CONFLICT (device, inode, generation)
            DO UPDATE SET path = excluded.path
        """, (device, inode, generation, path))

        result = connection.execute("""
            SELECT id FROM log_sources
            WHERE device = ? AND inode = ? AND generation = ?
        """, (device, inode, generation)).fetchone()

    return result[0]

def find_latest_source(connection, device, inode):
    """Return the latest known generation of a log source."""
    return connection.execute("""
        SELECT id, generation, path
        FROM log_sources
        WHERE device = ? AND inode = ?
        ORDER BY generation DESC
        LIMIT 1
    """, (device, inode)).fetchone()

def get_checkpoint(connection, source_id):
    """Return the next byte offset for a log source."""
    result = connection.execute("""
        SELECT next_offset
        FROM log_checkpoints
        WHERE source_id = ?
    """, (source_id,)).fetchone()

    if result is None:
        return 0

    return result[0]

def get_log_anchor(connection, source_id):
    """Return the last stored log line and its byte offset."""
    return connection.execute("""
        SELECT byte_offset, raw_line
        FROM log_events
        WHERE source_id = ?
        ORDER BY byte_offset DESC
        LIMIT 1
    """, (source_id,)).fetchone()

def _update_checkpoint(connection, source_id, next_offset):
    """Advance a checkpoint within the current transaction."""
    connection.execute("""
        INSERT INTO log_checkpoints
            (source_id, next_offset, updated_at)
        VALUES (?, ?, strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
        ON CONFLICT (source_id)
        DO UPDATE SET
            next_offset = excluded.next_offset,
            updated_at = excluded.updated_at
        WHERE excluded.next_offset > log_checkpoints.next_offset
    """, (source_id, next_offset))

def _insert_event(connection, source_id, byte_offset, raw_line, event):
    """Insert a parsed log event within the current transaction."""
    connection.execute("""
        INSERT INTO log_events (
            source_id, byte_offset, raw_line, event_type,
            timestamp, pid, username, client_ip,
            filename, path, status, bytes_received,
            speed, response_code, response_text
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT (source_id, byte_offset) DO NOTHING
    """, (
        source_id,
        byte_offset,
        raw_line,
        event["event"],
        event.get("timestamp"),
        event.get("pid"),
        event.get("username"),
        event.get("client_ip"),
        event.get("filename"),
        event.get("path"),
        event.get("status"),
        event.get("bytes_received"),
        event.get("speed"),
        event.get("response_code"),
        event.get("response_text"),
    ))

def store_event(
    connection, source_id, byte_offset,
    next_offset, raw_line, event
):
    """Store an event and its checkpoint atomically."""
    if byte_offset < 0 or next_offset <= byte_offset:
        raise ValueError("Invalid byte offsets")

    if next_offset - byte_offset != len(raw_line.encode("utf-8")):
        raise ValueError("Invalid log line length")

    if event is None:
        event = {"event": "UNPARSED"}

    with connection:
        checkpoint = get_checkpoint(connection, source_id)

        if byte_offset > checkpoint:
            raise ValueError("Gap detected in log offsets")

        if byte_offset < checkpoint:
            if next_offset > checkpoint:
                raise ValueError("Overlapping log offsets")

            existing = connection.execute("""
                SELECT raw_line FROM log_events
                WHERE source_id = ? AND byte_offset = ?
            """, (source_id, byte_offset)).fetchone()

            if existing is None or existing[0] != raw_line:
                raise ValueError("Conflicting log event")

            return


        _insert_event(
            connection, source_id,
            byte_offset, raw_line, event
        )

        _update_checkpoint(
            connection, source_id, next_offset
        )
