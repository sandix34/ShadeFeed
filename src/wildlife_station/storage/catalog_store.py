"""Persistent SQLite schema for the ShadeFeed recording catalog."""

import sqlite3


CATALOG_APPLICATION_ID = 0x53465354
CATALOG_SCHEMA_VERSION = 8

SCHEMA_V1_OBJECTS = {
    "storage_volumes",
    "contents",
    "recordings",
    "recording_locations",
    "idx_current_location",
    "idx_current_recording",
}


SCHEMA_V2_OBJECTS = SCHEMA_V1_OBJECTS | {
    "recording_qualifications",
    "idx_recording_qualifications_location",
}


SCHEMA_V3_OBJECTS = SCHEMA_V2_OBJECTS | {
    "archive_operations",
    "archive_events",
    "idx_archive_events_operation",
}


SCHEMA_V4_OBJECTS = (
    SCHEMA_V3_OBJECTS - {"idx_current_recording"}
) | {
    "idx_current_recording_volume",
}


SCHEMA_V5_OBJECTS = SCHEMA_V4_OBJECTS | {
    "archive_retry_state",
    "idx_archive_event_identity",
}


SCHEMA_V6_OBJECTS = SCHEMA_V5_OBJECTS | {
    "archive_discovery_state",
}


SCHEMA_V7_OBJECTS = SCHEMA_V6_OBJECTS | {
    "archive_cleanup_state",
}


SCHEMA_OBJECTS = SCHEMA_V7_OBJECTS | {
    "archive_cleanup_cursor",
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


def _create_archive_schema(connection):
    """Create the version 3 archival operation journal."""

    connection.execute("""
        CREATE TABLE archive_operations (
            operation_id TEXT PRIMARY KEY NOT NULL,

            source_location_id INTEGER NOT NULL,
            destination_volume_id TEXT NOT NULL,
            destination_filename TEXT NOT NULL,

            expected_sha256 TEXT NOT NULL,
            expected_size_bytes INTEGER NOT NULL,

            created_at TEXT NOT NULL DEFAULT (
                strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
            ),

            FOREIGN KEY (source_location_id)
                REFERENCES recording_locations(location_id)
                ON DELETE RESTRICT,

            FOREIGN KEY (destination_volume_id)
                REFERENCES storage_volumes(volume_id)
                ON DELETE RESTRICT,

            FOREIGN KEY (expected_sha256)
                REFERENCES contents(sha256)
                ON DELETE RESTRICT,

            UNIQUE (
                destination_volume_id,
                destination_filename
            ),

            UNIQUE (
                source_location_id,
                destination_volume_id
            ),

            CHECK (length(operation_id) = 36),
            CHECK (length(replace(operation_id, '-', '')) = 32),

            CHECK (
                operation_id NOT GLOB '*[^0-9a-f-]*'
            ),

            CHECK (substr(operation_id, 9, 1) = '-'),
            CHECK (substr(operation_id, 14, 1) = '-'),
            CHECK (substr(operation_id, 19, 1) = '-'),
            CHECK (substr(operation_id, 24, 1) = '-'),

            CHECK (length(destination_filename) > 4),
            CHECK (substr(destination_filename, 1, 1) != '.'),
            CHECK (instr(destination_filename, '/') = 0),
            CHECK (instr(destination_filename, char(92)) = 0),
            CHECK (instr(destination_filename, char(0)) = 0),
            CHECK (
                lower(substr(destination_filename, -4)) = '.mp4'
            ),

            CHECK (
                typeof(expected_size_bytes) = 'integer'
                AND expected_size_bytes > 0
            )
        )
    """)

    connection.execute("""
        CREATE TABLE archive_events (
            event_id INTEGER PRIMARY KEY,

            operation_id TEXT NOT NULL,
            state TEXT NOT NULL,
            reason TEXT NOT NULL,

            verified_sha256 TEXT,

            device INTEGER,
            inode INTEGER,
            size_bytes INTEGER,
            mtime_ns INTEGER,
            ctime_ns INTEGER,

            created_at TEXT NOT NULL DEFAULT (
                strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
            ),

            FOREIGN KEY (operation_id)
                REFERENCES archive_operations(operation_id)
                ON DELETE RESTRICT,

            FOREIGN KEY (verified_sha256)
                REFERENCES contents(sha256)
                ON DELETE RESTRICT,

            CHECK (
                state IN (
                    'PLANNED',
                    'STAGED',
                    'PUBLISHED',
                    'REVIEW'
                )
            ),

            CHECK (length(trim(reason)) > 0),

            CHECK (
                (
                    verified_sha256 IS NULL
                    AND device IS NULL
                    AND inode IS NULL
                    AND size_bytes IS NULL
                    AND mtime_ns IS NULL
                    AND ctime_ns IS NULL
                )
                OR
                (
                    verified_sha256 IS NOT NULL
                    AND typeof(device) = 'integer'
                    AND device >= 0
                    AND typeof(inode) = 'integer'
                    AND inode > 0
                    AND typeof(size_bytes) = 'integer'
                    AND size_bytes > 0
                    AND typeof(mtime_ns) = 'integer'
                    AND typeof(ctime_ns) = 'integer'
                )
            ),

            CHECK (
                state != 'PLANNED'
                OR verified_sha256 IS NULL
            ),

            CHECK (
                state NOT IN ('STAGED', 'PUBLISHED')
                OR verified_sha256 IS NOT NULL
            )
        )
    """)

    connection.execute("""
        CREATE INDEX idx_archive_events_operation
        ON archive_events (operation_id, event_id)
    """)


def _validate_retry_schema(connection):
    """Verify retry table identity and referential structure."""

    indexes = {
        row[1]: row
        for row in connection.execute(
            "PRAGMA index_list(archive_events)"
        )
    }

    index = indexes.get("idx_archive_event_identity")

    if (
        index is None
        or index[2] != 1
        or index[4] != 0
    ):
        raise ValueError(
            "Invalid archive event identity index"
        )

    columns = tuple(
        row[2]
        for row in connection.execute(
            "PRAGMA index_info(idx_archive_event_identity)"
        )
    )

    if columns != ("event_id", "operation_id"):
        raise ValueError(
            "Unexpected archive event identity columns"
        )

    columns = tuple(
        row[1]
        for row in connection.execute(
            "PRAGMA table_info(archive_retry_state)"
        )
    )

    if columns != (
        "operation_id",
        "event_id",
        "status",
        "attempt_count",
        "consecutive_waits",
        "last_attempt_at",
        "next_attempt_at",
    ):
        raise ValueError(
            "Unexpected archive retry schema columns"
        )

    groups = {}

    for row in connection.execute(
        "PRAGMA foreign_key_list(archive_retry_state)"
    ):

        groups.setdefault(row[0], []).append(row)

    actual = set()

    for group in groups.values():

        group.sort(key=lambda row: row[1])

        actual.add((
            group[0][2],
            tuple(
                (row[3], row[4])
                for row in group
            ),
            group[0][6],
        ))

    expected = {
        (
            "archive_operations",
            (("operation_id", "operation_id"),),
            "RESTRICT",
        ),
        (
            "archive_events",
            (
                ("event_id", "event_id"),
                ("operation_id", "operation_id"),
            ),
            "RESTRICT",
        ),
    }

    if actual != expected:
        raise ValueError(
            "Unexpected archive retry foreign keys"
        )


def _create_retry_schema(connection):
    """Create the version 5 persistent retry state."""

    connection.execute("""
        CREATE UNIQUE INDEX idx_archive_event_identity
        ON archive_events (event_id, operation_id)
    """)

    connection.execute("""
        CREATE TABLE archive_retry_state (
            operation_id TEXT PRIMARY KEY NOT NULL,
            event_id INTEGER NOT NULL,
            status TEXT NOT NULL,

            attempt_count INTEGER NOT NULL,
            consecutive_waits INTEGER NOT NULL,

            last_attempt_at INTEGER NOT NULL,
            next_attempt_at INTEGER,

            FOREIGN KEY (operation_id)
                REFERENCES archive_operations(operation_id)
                ON DELETE RESTRICT,

            FOREIGN KEY (event_id, operation_id)
                REFERENCES archive_events(event_id, operation_id)
                ON DELETE RESTRICT,

            CHECK (
                typeof(event_id) = 'integer'
                AND event_id > 0
            ),

            CHECK (
                status IN (
                    'READY',
                    'DEFERRED',
                    'REVIEW',
                    'COMPLETE'
                )
            ),

            CHECK (
                typeof(attempt_count) = 'integer'
                AND attempt_count > 0
            ),

            CHECK (
                typeof(consecutive_waits) = 'integer'
                AND consecutive_waits >= 0
                AND consecutive_waits <= attempt_count
            ),

            CHECK (
                typeof(last_attempt_at) = 'integer'
                AND last_attempt_at >= 0
            ),

            CHECK (
                (
                    status = 'DEFERRED'
                    AND consecutive_waits > 0
                    AND next_attempt_at IS NOT NULL
                    AND typeof(next_attempt_at) = 'integer'
                    AND next_attempt_at > last_attempt_at
                )
                OR
                (
                    status != 'DEFERRED'
                    AND consecutive_waits = 0
                    AND next_attempt_at IS NULL
                )
            )
        )
    """)

    _validate_retry_schema(connection)


DISCOVERY_SCHEMA_SQL = """
    CREATE TABLE archive_discovery_state (
        source_id TEXT NOT NULL,
        source_volume_id TEXT NOT NULL,
        destination_volume_id TEXT NOT NULL,
        camera_id TEXT NOT NULL,
        incoming_root TEXT NOT NULL,

        cursor_priority INTEGER NOT NULL,
        cursor_mtime_ns INTEGER NOT NULL,
        cursor_filename TEXT NOT NULL,

        updated_at TEXT NOT NULL DEFAULT (
            strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
        ),

        PRIMARY KEY (
            source_id,
            source_volume_id,
            destination_volume_id,
            camera_id,
            incoming_root
        ),

        FOREIGN KEY (source_volume_id)
            REFERENCES storage_volumes(volume_id)
            ON DELETE RESTRICT,

        FOREIGN KEY (destination_volume_id)
            REFERENCES storage_volumes(volume_id)
            ON DELETE RESTRICT,

        CHECK (source_volume_id != destination_volume_id),

        CHECK (length(trim(source_id)) > 0),
        CHECK (instr(source_id, char(0)) = 0),

        CHECK (length(trim(camera_id)) > 0),
        CHECK (instr(camera_id, char(0)) = 0),

        CHECK (substr(incoming_root, 1, 1) = '/'),
        CHECK (instr(incoming_root, char(0)) = 0),
        CHECK (instr(incoming_root, '//') = 0),

        CHECK (
            incoming_root = '/'
            OR substr(incoming_root, -1, 1) != '/'
        ),

        CHECK (
            incoming_root || '/' NOT LIKE '%/../%'
        ),

        CHECK (
            incoming_root || '/' NOT LIKE '%/./%'
        ),

        CHECK (
            typeof(cursor_priority) = 'integer'
            AND cursor_priority IN (0, 1)
        ),

        CHECK (typeof(cursor_mtime_ns) = 'integer'),

        CHECK (length(cursor_filename) > 4),
        CHECK (substr(cursor_filename, 1, 1) != '.'),
        CHECK (instr(cursor_filename, '/') = 0),
        CHECK (instr(cursor_filename, char(0)) = 0),

        CHECK (
            lower(substr(cursor_filename, -4)) = '.mp4'
        )
    )
"""


def _validate_discovery_schema(connection):
    """Verify the persistent discovery state definition."""

    row = connection.execute(
        """
        SELECT sql
        FROM sqlite_schema
        WHERE type = 'table'
        AND name = 'archive_discovery_state'
        """
    ).fetchone()

    if (
        row is None
        or row[0] is None
        or " ".join(row[0].split())
        != " ".join(DISCOVERY_SCHEMA_SQL.split())
    ):
        raise ValueError(
            "Unexpected archive discovery state schema"
        )


def _create_discovery_schema(connection):
    """Create the version 6 discovery continuation state."""

    connection.execute(DISCOVERY_SCHEMA_SQL)

    _validate_discovery_schema(connection)


CLEANUP_SCHEMA_SQL = """
    CREATE TABLE archive_cleanup_state (
        operation_id TEXT PRIMARY KEY NOT NULL,
        publication_event_id INTEGER NOT NULL,
        location_id INTEGER NOT NULL UNIQUE,

        state TEXT NOT NULL,
        final_ctime_ns INTEGER,

        authorized_at TEXT NOT NULL DEFAULT (
            strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
        ),

        completed_at TEXT,

        FOREIGN KEY (operation_id)
            REFERENCES archive_operations(operation_id)
            ON DELETE RESTRICT,

        FOREIGN KEY (publication_event_id, operation_id)
            REFERENCES archive_events(event_id, operation_id)
            ON DELETE RESTRICT,

        FOREIGN KEY (location_id)
            REFERENCES recording_locations(location_id)
            ON DELETE RESTRICT,

        CHECK (
            typeof(publication_event_id) = 'integer'
            AND publication_event_id > 0
        ),

        CHECK (
            typeof(location_id) = 'integer'
            AND location_id > 0
        ),

        CHECK (length(trim(authorized_at)) > 0),

        CHECK (
            (
                state = 'AUTHORIZED'
                AND final_ctime_ns IS NULL
                AND completed_at IS NULL
            )
            OR
            (
                state = 'COMPLETE'
                AND typeof(final_ctime_ns) = 'integer'
                AND completed_at IS NOT NULL
                AND length(trim(completed_at)) > 0
            )
        )
    )
"""


def _validate_cleanup_schema(connection):
    """Verify the persistent archive cleanup schema."""

    row = connection.execute(
        """
        SELECT sql
        FROM sqlite_schema
        WHERE type = 'table'
        AND name = 'archive_cleanup_state'
        """
    ).fetchone()

    if (
        row is None
        or row[0] is None
        or " ".join(row[0].split())
        != " ".join(CLEANUP_SCHEMA_SQL.split())
    ):
        raise ValueError(
            "Unexpected archive cleanup state schema"
        )


def _create_cleanup_schema(connection):
    """Create the version 7 persistent cleanup state."""

    connection.execute(CLEANUP_SCHEMA_SQL)

    _validate_cleanup_schema(connection)



CLEANUP_CURSOR_SCHEMA_SQL = """
    CREATE TABLE archive_cleanup_cursor (
        destination_volume_id TEXT PRIMARY KEY NOT NULL,
        last_event_id INTEGER NOT NULL,

        updated_at TEXT NOT NULL DEFAULT (
            strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
        ),

        FOREIGN KEY (destination_volume_id)
            REFERENCES storage_volumes(volume_id)
            ON DELETE RESTRICT,

        FOREIGN KEY (last_event_id)
            REFERENCES archive_events(event_id)
            ON DELETE RESTRICT,

        CHECK (
            typeof(last_event_id) = 'integer'
            AND last_event_id > 0
        ),

        CHECK (length(trim(updated_at)) > 0)
    )
"""


def _validate_cleanup_cursor_schema(connection):

    row = connection.execute(
        """
        SELECT sql FROM sqlite_schema
        WHERE type = 'table'
        AND name = 'archive_cleanup_cursor'
        """
    ).fetchone()

    if (
        row is None
        or row[0] is None
        or " ".join(row[0].split())
        != " ".join(CLEANUP_CURSOR_SCHEMA_SQL.split())
    ):
        raise ValueError("Unexpected cleanup cursor schema")


def _create_cleanup_cursor_schema(connection):

    connection.execute(CLEANUP_CURSOR_SCHEMA_SQL)
    _validate_cleanup_cursor_schema(connection)


def _validate_location_index(connection, name, columns):
    """Verify the active recording location index."""

    indexes = {
        row[1]: row
        for row in connection.execute(
            "PRAGMA index_list(recording_locations)"
        )
    }

    index = indexes.get(name)

    if (
        index is None
        or index[2] != 1
        or index[4] != 1
    ):
        raise ValueError(
            "Invalid active recording location index"
        )

    actual_columns = tuple(
        row[2]
        for row in connection.execute(
            f"PRAGMA index_info({name})"
        )
    )

    if actual_columns != columns:
        raise ValueError(
            "Unexpected active location index columns"
        )

    row = connection.execute(
        """
        SELECT sql
        FROM sqlite_schema
        WHERE type = 'index'
        AND name = ?
        """,
        (name,),
    ).fetchone()

    if row is None or row[0] is None:
        raise ValueError(
            "Missing active location index definition"
        )

    normalized = " ".join(
        row[0].lower().split()
    )

    predicate = normalized.partition(" where ")[2]

    if predicate != "ended_at is null":
        raise ValueError(
            "Unexpected active location index predicate"
        )


def _create_multi_volume_index(connection):
    """Allow one active recording location per volume."""

    connection.execute("""
        CREATE UNIQUE INDEX idx_current_recording_volume
        ON recording_locations (recording_id, volume_id)
        WHERE ended_at IS NULL
    """)

    _validate_location_index(
        connection,
        "idx_current_recording_volume",
        ("recording_id", "volume_id"),
    )


def _migrate_location_index(connection):
    """Replace the legacy single-location index transactionally."""

    _validate_location_index(
        connection,
        "idx_current_recording",
        ("recording_id",),
    )

    connection.execute(
        "DROP INDEX idx_current_recording"
    )

    _create_multi_volume_index(connection)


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
                _create_archive_schema(connection)
                _migrate_location_index(connection)
                _create_retry_schema(connection)
                _create_discovery_schema(connection)
                _create_cleanup_schema(connection)
                _create_cleanup_cursor_schema(connection)

                connection.execute(
                    f"PRAGMA user_version = {CATALOG_SCHEMA_VERSION}"
                )

                return

            if version == 2:
                if objects != SCHEMA_V2_OBJECTS:
                    raise ValueError(
                        "Incomplete or unexpected version 2 schema"
                    )

                _create_archive_schema(connection)
                _migrate_location_index(connection)
                _create_retry_schema(connection)
                _create_discovery_schema(connection)
                _create_cleanup_schema(connection)
                _create_cleanup_cursor_schema(connection)

                connection.execute(
                    f"PRAGMA user_version = {CATALOG_SCHEMA_VERSION}"
                )

                return

            if version == 3:

                if objects != SCHEMA_V3_OBJECTS:
                    raise ValueError(
                        "Incomplete or unexpected version 3 schema"
                    )

                _migrate_location_index(connection)
                _create_retry_schema(connection)
                _create_discovery_schema(connection)
                _create_cleanup_schema(connection)
                _create_cleanup_cursor_schema(connection)

                connection.execute(
                    f"PRAGMA user_version = {CATALOG_SCHEMA_VERSION}"
                )

                return

            if version == 4:

                if objects != SCHEMA_V4_OBJECTS:
                    raise ValueError(
                        "Incomplete or unexpected version 4 schema"
                    )

                _validate_location_index(
                    connection,
                    "idx_current_recording_volume",
                    ("recording_id", "volume_id"),
                )

                _create_retry_schema(connection)
                _create_discovery_schema(connection)
                _create_cleanup_schema(connection)
                _create_cleanup_cursor_schema(connection)

                connection.execute(
                    f"PRAGMA user_version = {CATALOG_SCHEMA_VERSION}"
                )

                return

            if version == 5:

                if objects != SCHEMA_V5_OBJECTS:
                    raise ValueError(
                        "Incomplete or unexpected version 5 schema"
                    )

                _validate_location_index(
                    connection,
                    "idx_current_recording_volume",
                    ("recording_id", "volume_id"),
                )

                _validate_retry_schema(connection)
                _create_discovery_schema(connection)
                _create_cleanup_schema(connection)
                _create_cleanup_cursor_schema(connection)

                connection.execute(
                    f"PRAGMA user_version = {CATALOG_SCHEMA_VERSION}"
                )

                return

            if version == 6:

                if objects != SCHEMA_V6_OBJECTS:
                    raise ValueError(
                        "Incomplete or unexpected version 6 schema"
                    )

                _validate_location_index(
                    connection,
                    "idx_current_recording_volume",
                    ("recording_id", "volume_id"),
                )

                _validate_retry_schema(connection)
                _validate_discovery_schema(connection)
                _create_cleanup_schema(connection)
                _create_cleanup_cursor_schema(connection)

                connection.execute(
                    f"PRAGMA user_version = {CATALOG_SCHEMA_VERSION}"
                )

                return


            if version == 7:

                if objects != SCHEMA_V7_OBJECTS:
                    raise ValueError("Unexpected version 7 schema")

                _validate_location_index(
                    connection,
                    "idx_current_recording_volume",
                    ("recording_id", "volume_id"),
                )

                _validate_retry_schema(connection)
                _validate_discovery_schema(connection)
                _validate_cleanup_schema(connection)

                _create_cleanup_cursor_schema(connection)

                connection.execute(
                    f"PRAGMA user_version = {CATALOG_SCHEMA_VERSION}"
                )

                return

            if version != CATALOG_SCHEMA_VERSION:
                raise ValueError("Unsupported catalog schema version")

            if objects != SCHEMA_OBJECTS:
                raise ValueError("Incomplete or unexpected catalog schema")

            _validate_location_index(
                connection,
                "idx_current_recording_volume",
                ("recording_id", "volume_id"),
            )

            _validate_retry_schema(connection)
            _validate_discovery_schema(connection)
            _validate_cleanup_schema(connection)
            _validate_cleanup_cursor_schema(connection)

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

        _create_multi_volume_index(connection)

        _create_qualification_schema(connection)
        _create_archive_schema(connection)
        _create_retry_schema(connection)
        _create_discovery_schema(connection)
        _create_cleanup_schema(connection)
        _create_cleanup_cursor_schema(connection)

        connection.execute(
            f"PRAGMA application_id = {CATALOG_APPLICATION_ID}"
        )

        connection.execute(
            f"PRAGMA user_version = {CATALOG_SCHEMA_VERSION}"
        )
