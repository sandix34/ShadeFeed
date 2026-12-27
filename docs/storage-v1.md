# Storage V1 — Architecture and bench evidence

## 2026-12-27 — Initial development baseline

Storage V1 will manage original recordings independently
from Ingestion V1.

The intended field workflow is local buffering, remote
download of original 4K videos over 4G, verification and
authorized space reclamation. Long-term storage and
heavy analytical workloads remain at the operator's home.

Development is isolated using a Git worktree and a separate
Python virtual environment. The operational ingestion
service remains on the main checkout.

## Recording inventory

Implemented a read-only inventory of flat MP4 candidates,
reusing the existing ingestion FileSnapshot component.

The inventory reports physical identity, byte counts,
ignored entries, individual inspection issues and observed
directory changes. An unavailable or replaced root is not
treated as an empty inventory.

### Bench evidence

- Baseline: 442 automated tests passed.
- Added 15 recording inventory tests.
- Full regression suite: 457 tests passed on Noctua.
- 169 original MP4 files inspected.
- Total size: 9,093,972,524 bytes (8.469 GiB).
- No empty videos; three ignored non-MP4 entries.
- No inspection issues or observed directory changes.
- Complete inventory reported.
- Command wall time: 0.091 seconds.
- Initial reconciliation: all 169 physical snapshots
  matched the latest ingestion qualification records.

### Limitations

The inventory is observational, not an atomic filesystem
snapshot or proof of transfer completion.

It does not yet verify SSD mount identity, calculate content
hashes, persist a catalog, move files or delete recordings.

## Next development stage

Implement bounded SHA-256 content identification with
physical identity verification before and after reading.

No automatic retention or deletion is authorized.

## 2026-12-27 — Content identity

Implemented SHA-256 calculation using bounded 1 MiB reads.
The expected physical snapshot is checked before opening,
against the open descriptor, and after reading.

Unexpected growth, truncation, replacement and detected
metadata changes invalidate the result. Empty recordings
are rejected. Files are opened read-only.

### Bench evidence

- Added 17 content identity tests.
- Full regression suite: 474 tests passed on Noctua.
- 169 original recordings hashed.
- 169 unique SHA-256 digests.
- Zero duplicate content groups.
- Total bytes processed: 9,093,972,524.
- Hashing duration: 96.159 seconds.
- Observed throughput: 94.57 MB/s.
- Final inventory matched the initial inventory.

These measurements include the effects of filesystem caching
and are not a raw storage benchmark or an energy measurement.

Identical content does not establish identical wildlife
events. No recording was moved or deleted.

The next development stage is the persistent recording
catalog in SQLite.

## Persistent recording catalog

Storage V1 introduces a dedicated SQLite catalog, independent
of the operational ingestion database.

The initial schema separates four entities:

- `storage_volumes`: logical storage volumes and filesystem identifiers.
- `contents`: unique SHA-256 content identities and file sizes.
- `recordings`: persistent recording identities and protection status.
- `recording_locations`: current and historical file locations.

The catalog enforces foreign key constraints and unique active
locations. Recordings are protected by default. Identical content
may be associated with multiple distinct recordings.

Schema initialization checks the application identifier, schema
version and expected schema object names.

### Bench validation — 2026-12-27

- Platform: Noctua, Raspberry Pi 5.
- Catalog unit tests: 23 passed.
- Full regression suite: 497 passed.
- Temporary on-disk catalog creation and reopening: successful.
- SQLite integrity check: OK.
- Foreign key violations: 0.
- Empty catalog size: 53,248 bytes.
- Schema version: 1.

The operational ingestion database and original recordings were
not modified.

Catalog registration, physical volume verification, archival
operations and retention enforcement remain to be implemented.
