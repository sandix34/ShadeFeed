"""Persistent SQLite schema for the ShadeFeed recording catalog."""

import sqlite3


CATALOG_APPLICATION_ID = 0x53465354
CATALOG_SCHEMA_VERSION = 2

SCHEMA_V1_OBJECTS = {
    "storage_volumes",
    "contents",
    "recordings",
    "recording_locations",
    "idx_current_location",
    "idx_current_recording",
}


SCHEMA_OBJECTS = SCHEMA_V1_OBJECTS | {
    "recording_qualifications",
    "idx_recording_qualifications_location",
}


def connect_catalog(db_path):
    """Open a catalog connection with foreign keys enabled."""

    connection = sqlite3.connect(db_path)
    connection.execute("PRAGMA foreign_keys = ON")
    connection.execute("PRAGMA busy_timeout = 5000")

    return connection


def _create_qualification_schema(connection):
    """Create the version 2 qualification linkage schema."""

    connection.execute("""
        CREATE TABLE recording_qualifications (
            link_id INTEGER PRIMARY KEY,

            location_id INTEGER NOT NULL,

            source_id TEXT NOT NULL,
            source_qualification_id INTEGER NOT NULL,
            source_path TEXT NOT NULL,

            transfer_evidence TEXT NOT NULL,
            received_bytes INTEGER,

            start_event_id INTEGER,
            outcome_event_id INTEGER,

            action TEXT NOT NULL,
            qualification_status TEXT NOT NULL,
            storage_state TEXT NOT NULL,
            assessment_reason TEXT NOT NULL,

            qualification_version INTEGER NOT NULL,
            source_created_at TEXT NOT NULL,
            result_json TEXT NOT NULL,

            linked_at TEXT NOT NULL DEFAULT (
                strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
            ),

            FOREIGN KEY (location_id)
                REFERENCES recording_locations(location_id)
                ON DELETE RESTRICT,

            UNIQUE (source_id, source_qualification_id),

            CHECK (length(trim(source_id)) > 0),
            CHECK (instr(source_id, char(0)) = 0),

            CHECK (
                typeof(source_qualification_id) = 'integer'
                AND source_qualification_id > 0
            ),

            CHECK (substr(source_path, 1, 1) = '/'),
            CHECK (instr(source_path, char(0)) = 0),
            CHECK (
                source_path || '/' NOT LIKE '%/../%'
            ),

            CHECK (
                received_bytes IS NULL
                OR (
                    typeof(received_bytes) = 'integer'
                    AND received_bytes >= 0
                )
            ),

            CHECK (
                start_event_id IS NULL
                OR (
                    typeof(start_event_id) = 'integer'
                    AND start_event_id > 0
                )
            ),

            CHECK (
                outcome_event_id IS NULL
                OR (
                    typeof(outcome_event_id) = 'integer'
                    AND outcome_event_id > 0
                )
            ),

            CHECK (
                storage_state IN (
                    'QUALIFIED',
                    'UNCERTAIN',
                    'PENDING',
                    'REVIEW'
                )
            ),

            CHECK (
                typeof(qualification_version) = 'integer'
                AND qualification_version > 0
            ),

            CHECK (length(trim(transfer_evidence)) > 0),
            CHECK (length(trim(action)) > 0),
            CHECK (length(trim(qualification_status)) > 0),
            CHECK (length(trim(assessment_reason)) > 0),
            CHECK (length(trim(source_created_at)) > 0),
            CHECK (length(trim(result_json)) > 0),

            CHECK (
                storage_state != 'QUALIFIED'
                OR (
                    transfer_evidence = 'SUCCESS'
                    AND (
                        (qualification_status = 'METADATA_OK'
                            AND action = 'PROBE')
                        OR
                        (qualification_status = 'DECODE_OK'
                            AND action = 'PROBE_AND_DECODE')
                    )
                    AND received_bytes IS NOT NULL
                    AND received_bytes > 0
                    AND start_event_id IS NOT NULL
                    AND outcome_event_id IS NOT NULL
                    AND start_event_id != outcome_event_id
                )
            )
        )
    """)

    connection.execute("""
        CREATE INDEX idx_recording_qualifications_location
        ON recording_qualifications (location_id, link_id)
    """)


def initialize_catalog(connection):
    """Initialize a new catalog or verify an existing schema."""

    if connection.in_transaction:
        raise ValueError("An active transaction already exists")

    if connection.execute(
        "PRAGMA foreign_keys"
    ).fetchone()[0] != 1:
        raise ValueError("Foreign keys must be enabled")

    with connection:
        connection.execute("BEGIN IMMEDIATE")

        application_id = connection.execute(
            "PRAGMA application_id"
        ).fetchone()[0]

        version = connection.execute(
            "PRAGMA user_version"
        ).fetchone()[0]

        objects = {
            row[0]
            for row in connection.execute("""
                SELECT name
                FROM sqlite_schema
                WHERE name NOT GLOB 'sqlite_*'
            """)
        }

        if application_id == CATALOG_APPLICATION_ID:

            if version == 1:
                if objects != SCHEMA_V1_OBJECTS:
                    raise ValueError(
                        "Incomplete or unexpected version 1 schema"
                    )

                _create_qualification_schema(connection)

                connection.execute(
                    f"PRAGMA user_version = {CATALOG_SCHEMA_VERSION}"
                )

                return
            if version != CATALOG_SCHEMA_VERSION:
                raise ValueError("Unsupported catalog schema version")

            if objects != SCHEMA_OBJECTS:
                raise ValueError("Incomplete or unexpected catalog schema")

            return

        if application_id != 0 or version != 0 or objects:
            raise ValueError("Database is not an empty ShadeFeed catalog")

        connection.execute("""
            CREATE TABLE storage_volumes (
                volume_id TEXT PRIMARY KEY NOT NULL,
                label TEXT NOT NULL,
                filesystem_uuid TEXT UNIQUE,
                created_at TEXT NOT NULL DEFAULT (
                    strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                ),
                CHECK (length(trim(volume_id)) > 0),
                CHECK (length(trim(label)) > 0),
                CHECK (
                    filesystem_uuid IS NULL
                    OR length(trim(filesystem_uuid)) > 0
                )
            )
        """)

        connection.execute("""
            CREATE TABLE contents (
                sha256 TEXT PRIMARY KEY NOT NULL,
                size_bytes INTEGER NOT NULL,
                created_at TEXT NOT NULL DEFAULT (
                    strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                ),
                CHECK (length(sha256) = 64),
                CHECK (sha256 NOT GLOB '*[^0-9a-f]*'),
                CHECK (
                    typeof(size_bytes) = 'integer'
                    AND size_bytes > 0
                )
            )
        """)

        connection.execute("""
            CREATE TABLE recordings (
                recording_id TEXT PRIMARY KEY NOT NULL,
                camera_id TEXT NOT NULL,
                original_filename TEXT NOT NULL,
                sha256 TEXT NOT NULL,
                protected INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL DEFAULT (
                    strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                ),
                FOREIGN KEY (sha256)
                    REFERENCES contents(sha256)
                    ON DELETE RESTRICT,
                CHECK (length(trim(recording_id)) > 0),
                CHECK (length(trim(camera_id)) > 0),
                CHECK (length(original_filename) > 0),
                CHECK (original_filename NOT IN ('.', '..')),
                CHECK (instr(original_filename, '/') = 0),
                CHECK (instr(original_filename, char(0)) = 0),
                CHECK (protected IN (0, 1))
            )
        """)

        connection.execute("""
            CREATE TABLE recording_locations (
                location_id INTEGER PRIMARY KEY,
                recording_id TEXT NOT NULL,
                volume_id TEXT NOT NULL,
                relative_path TEXT NOT NULL,
                device INTEGER NOT NULL,
                inode INTEGER NOT NULL,
                size_bytes INTEGER NOT NULL,
                mtime_ns INTEGER NOT NULL,
                ctime_ns INTEGER NOT NULL,
                observed_at TEXT NOT NULL DEFAULT (
                    strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                ),
                ended_at TEXT,
                FOREIGN KEY (recording_id)
                    REFERENCES recordings(recording_id)
                    ON DELETE RESTRICT,
                FOREIGN KEY (volume_id)
                    REFERENCES storage_volumes(volume_id)
                    ON DELETE RESTRICT,
                CHECK (length(relative_path) > 0),
                CHECK (substr(relative_path, 1, 1) != '/'),
                CHECK (substr(relative_path, -1, 1) != '/'),
                CHECK (instr(relative_path, '//') = 0),
                CHECK (instr(relative_path, char(0)) = 0),
                CHECK (
                    '/' || relative_path || '/' NOT LIKE '%/../%'
                ),
                CHECK (
                    '/' || relative_path || '/' NOT LIKE '%/./%'
                ),
                CHECK (typeof(device) = 'integer' AND device >= 0),
                CHECK (typeof(inode) = 'integer' AND inode > 0),
                CHECK (
                    typeof(size_bytes) = 'integer'
                    AND size_bytes > 0
                ),
                CHECK (typeof(mtime_ns) = 'integer'),
                CHECK (typeof(ctime_ns) = 'integer')
            )
        """)

        connection.execute("""
            CREATE UNIQUE INDEX idx_current_location
            ON recording_locations (volume_id, relative_path)
            WHERE ended_at IS NULL
        """)

        connection.execute("""
            CREATE UNIQUE INDEX idx_current_recording
            ON recording_locations (recording_id)
            WHERE ended_at IS NULL
        """)

        _create_qualification_schema(connection)

        connection.execute(
            f"PRAGMA application_id = {CATALOG_APPLICATION_ID}"
        )

        connection.execute(
            f"PRAGMA user_version = {CATALOG_SCHEMA_VERSION}"
        )
