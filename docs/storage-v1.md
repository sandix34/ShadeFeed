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

## Transactional recording registration

The registration layer associates verified content identities
with persistent recording identifiers and observed locations.

It provides:

- Idempotent recording registration.
- Transactional consistency and rollback.
- Concurrent registration without duplicate catalog entries.
- Explicit conflict detection.
- Preservation of historical locations.
- Protection enabled by default.

### Bench validation — 2026-12-27

- Registration unit tests: 26 passed.
- Full regression suite: 523 passed.
- Original recordings processed: 169.
- Original recording volume: 9,093,972,524 bytes.
- Complete processing passes: 2.
- New recordings during second pass: 0.
- Recording identities preserved: 169.
- Protected recordings: 169.
- Content identities: 169.
- Active locations: 169.
- SQLite integrity check: OK.
- Foreign key violations: 0.
- Catalog size: 176,128 bytes.
- Total wall-clock duration: 201.385 seconds.
- Original file snapshots unchanged.

Validation was performed using the existing recording collection
and a temporary catalog on Noctua.

Production ingestion data was not modified.

Physical volume verification, ingestion qualification integration
and archival eligibility enforcement remain pending.

## Read-only ingestion qualification reader

Storage reads the latest ingestion qualification for each recording
using a read-only SQLite connection.

The reader compares the complete physical file snapshot and
interprets transfer evidence, received byte counts, qualification
status and qualification version.

Storage assessment states:

- QUALIFIED
- UNCERTAIN
- PENDING
- REVIEW
- CONFLICT

A successful media decode does not establish transfer success.
A newer negative qualification is never replaced with an older
positive qualification.

### Bench validation — 2026-12-28

- Reader unit tests: 26 passed.
- Full regression suite: 549 passed.
- Recordings examined: 169.
- QUALIFIED: 166.
- UNCERTAIN: 3.
- PENDING: 0.
- REVIEW: 0.
- CONFLICT: 0.
- Internal elapsed time: 0.031 seconds.
- Total command wall-clock time: 0.176 seconds.
- Original file inventory unchanged.

The assessment reflects recorded qualification evidence.
It does not establish archival eligibility or current live-transfer
readiness.

Persistent qualification linkage remains to be implemented.

## Catalog schema version 2

The persistent catalog now includes the
`recording_qualifications` table.

Qualification links reference a historical recording location
and retain source qualification identifiers, transfer evidence,
assessment state and qualification metadata.

The source identifier scopes qualification identifiers to an
ingestion database identity. Operational source identity
management remains pending.

Existing version 1 catalogs can be migrated transactionally
without deleting or rewriting their recording history.

### Migration validation — 2026-12-28

- Migration unit tests: 17 passed.
- Full regression suite: 566 passed.
- Historical version 1 implementation: commit 9666989.
- Version 1 database size: 53,248 bytes.
- Version 2 database size: 69,632 bytes.
- Migration elapsed time: 0.014398 seconds.
- Existing records preserved: verified.
- Historical recording locations preserved: verified.
- SQLite integrity check: OK.
- Foreign key violations: 0.

A simulated failure during migration verified transactional
rollback. The historical schema migration was additionally
validated on a temporary on-disk database with synthetic records.

No operational database was migrated.
Qualification link registration and source identity management
remain to be implemented.

## Transactional qualification linkage

The linkage component associates an ingestion qualification
with an identified recording location in the storage catalog.

It verifies the source path, physical file snapshot and catalog
content size before inserting a qualification link.

Repeated identical associations are idempotent.
Conflicting associations are rejected without overwriting
existing records.

### Bench validation — 2026-12-28

- Linkage unit tests: 26 passed.
- Full regression suite: 592 passed.
- Original recordings processed: 169.
- Complete processing passes: 2.
- Unique recording identifiers: 169.
- Qualification links: 169.
- QUALIFIED: 166.
- UNCERTAIN: 3.
- Duplicate registrations: 0.
- Duplicate qualification links: 0.
- Protected recordings: 169.
- Schema version: 2.
- Database size: 344,064 bytes.
- Total command wall-clock duration: 200.392 seconds.
- User CPU time: 17.590 seconds.
- System CPU time: 5.594 seconds.
- SQLite integrity check: OK.
- Foreign key violations: 0.
- Recording and linkage identifiers preserved.
- Original file snapshots unchanged.

The ingestion database was accessed in read-only mode.
The storage catalog and source identifier were temporary.

Physical volume verification, live-file eligibility checks and
operational ingestion source identity management remain pending.
No archival or deletion operation was performed.

## Filesystem capacity monitoring

The capacity monitoring component uses descriptor-based
filesystem statistics to inspect available storage without
writing to the volume.

Capacity assessment uses unprivileged available space rather
than total free blocks.

Default configurable thresholds:

- NORMAL: available capacity above 15 percent.
- WARNING: above 5 and at or below 15 percent.
- CRITICAL: at or below 5 percent.
- READ_ONLY: read-only filesystem detected.
- UNAVAILABLE: filesystem inspection failed.

These thresholds do not trigger deletion or archival.

### Bench validation — 2026-12-28

- Capacity unit tests: 25 passed.
- Full regression suite: 617 passed.
- Current filesystem capacity: 234.154 GiB.
- Used: 19.702 GiB.
- Available: 204.906 GiB.
- Reserved: 9.545 GiB.
- Available capacity: 87.51 percent.
- Actual state: NORMAL.
- Simulated WARNING and CRITICAL thresholds: verified.
- Missing directory detection: verified.
- 100 capacity inspections: 0.002175 seconds.
- Mean inspection duration: approximately 0.022 milliseconds.

Simulated thresholds did not require filling the filesystem.
Physical SSD identity verification and power consumption
measurements remain pending.

## Linux mount table inspection

The mount information reader parses /proc/self/mountinfo
and identifies exact mount points, device major/minor numbers,
filesystem types and read-only access modes.

A directory located on a parent filesystem is not accepted
as an independently mounted volume.

### Bench validation — 2026-12-28

- Mount information unit tests: 22 passed.
- Full regression suite: 639 passed.
- Root filesystem: ext4, device 179:2.
- Boot filesystem: vfat, device 179:1.
- Physical device identifiers matched both mounted paths.
- Incoming directory correctly identified as not an exact mount.
- Future SSD path correctly reported without an active mount.
- 100 mount table inspections: 0.039022 seconds.
- Mean inspection duration: approximately 0.390 milliseconds.

SSD filesystem UUID verification and protected write operations
remain to be implemented.

## Filesystem UUID and block device identification

The block device component resolves filesystem UUIDs through
/dev/disk/by-uuid and reads Linux sysfs topology to identify
both a partition and its parent block device.

This allows the storage guard to distinguish separate
partitions belonging to the same system disk.

### Bench validation — 2026-12-28

- Block device unit tests: 21 passed.
- Full regression suite: 660 passed.
- System partition: device 179:2.
- Boot partition: device 179:1.
- Shared parent disk: device 179:0.
- Missing UUID detection: verified.
- 100 UUID inspections: 0.023194 seconds.
- Mean inspection duration: approximately 0.232 milliseconds.

Direct Linux block devices and partitions are supported.
Stacked block devices and RAID topology are not qualified.

Physical SSD validation remains pending.

## Storage volume guard

The volume guard combines exact mount point inspection,
filesystem UUID resolution, parent block device identification
and filesystem capacity monitoring.

It rejects volumes belonging to the operating system disk,
including separate partitions on that disk.

The mount and filesystem identity are checked again after
capacity inspection to detect changes during verification.

### Bench validation — 2026-12-28

- Volume guard unit tests: 28 passed.
- Full regression suite: 688 passed.
- Missing SSD mount: correctly rejected.
- Ordinary system disk directory: correctly rejected.
- Boot partition with matching UUID: correctly rejected.
- Incorrect UUID: correctly rejected.
- Missing UUID: correctly rejected.
- Incorrect filesystem type: correctly rejected.
- All six real rejection scenarios passed on Noctua.
- Total command wall-clock duration: 0.086 seconds.

READY indicates successful point-in-time volume verification.
It does not authorize an unprotected subsequent write operation.

Descriptor-based archival writes, actual SSD validation,
disconnect recovery and physical power-loss testing remain pending.

## Descriptor-based protected volume access

Protected volume access retains an open directory descriptor
and verifies its device identity and Linux mount ID against
the volume guard report.

The volume is revalidated after descriptor acquisition.
Planned capacity requirements must remain above the configured
critical threshold.

Descriptors are closed on normal exit and exceptions.

### Bench validation — 2026-12-28

- Protected volume access unit tests: 26 passed.
- Full regression suite: 714 passed.
- Missing SSD: protected access rejected.
- Ordinary system disk directory: protected access rejected.
- Boot partition: protected access rejected.
- Open descriptor count before and after trials: 4.
- Descriptor leak: none observed.
- Actual incoming directory descriptor mount ID: 25.
- Total command wall-clock duration: 0.140 seconds.

Successful protected access was tested with synthetic mount
reports and real temporary directory descriptors.

Actual SSD acceptance, descriptor-relative archival writes,
physical disconnection recovery and power-loss validation
remain pending.

## Verified temporary recording copies

The staging component copies original recordings in bounded
chunks to an exclusively created temporary file using a
protected directory descriptor.

Source identity is checked before, during and after copying.
The staged file is synchronized and independently reread
for SHA-256 verification.

Existing temporary files are never overwritten.
Failed staging files may remain for explicit recovery.
Original recordings are not deleted.

### Bench validation — 2026-12-28

- Verified copy unit tests: 24 passed.
- Full regression suite: 738 passed.
- Real 4K recording size: 100,040,572 bytes.
- Source SHA-256 duration: 1.167 seconds.
- Verified copy duration: 1.503 seconds.
- Effective processing throughput: 66.56 MB/s.
- Independent SHA-256 verification: passed.
- Duplicate staging attempt: rejected.
- Original and staged file snapshots unchanged.
- Total command wall-clock duration: 2.940 seconds.

The test used a real recording, a temporary microSD destination
and an isolated simulated volume verification report.
No operational protection was modified.

Measured throughput is not raw physical disk throughput.

Final publication, persistent archival operation tracking,
interruption recovery and actual SSD validation remain pending.

## Safe archive publication

The publication component creates a final MP4 filename using
an exclusive descriptor-based hard link to a verified staged
recording.

The staged content is checked before and after publication.
Existing destination files are never overwritten.

The temporary and final names share the same inode.
Both names remain available until controlled reconciliation.

### Bench validation — 2026-12-28

- Archive publication unit tests: 27 passed.
- Full regression suite: 765 passed.
- Real 4K recording size: 100,040,572 bytes.
- Verified staging duration: 1.506 seconds.
- Publication duration: 0.168 seconds.
- Combined staging and publication: 1.674 seconds.
- Total command wall-clock duration: 2.131 seconds.
- Existing destination collision: rejected.
- Temporary and final names share the same inode.
- Link count: 2.
- Independent final SHA-256 verification: passed.
- Original file snapshot unchanged.

Validation used a temporary microSD destination and an
isolated simulated volume verification report.

Linux caching may affect measured transfer durations.
Actual SSD deployment, persistent archival operation
tracking and interruption reconciliation remain pending.

No original recording was deleted.

## Catalog schema version 3 — archival journal

The catalog schema now includes two archival journal tables:

- archive_operations: persistent operation intentions and
  expected source content identities.
- archive_events: append-only operation history and
  verified physical file snapshots.

The schema reserves destination filenames and prevents
duplicate operations for the same source location and
destination volume.

Supported journal states are PLANNED, STAGED, PUBLISHED
and REVIEW.

Transactional migration is supported from catalog schema
versions 1 and 2.

### Bench validation — 2026-12-28

- Archive schema unit tests: 25 passed.
- Full regression suite: 790 passed.
- Historical version 2 implementation: commit e38a84d.
- Version 2 database size: 69,632 bytes.
- Version 3 database size: 102,400 bytes.
- Migration duration: 0.025250 seconds.
- Existing records and qualification links preserved.
- Archive operation and event tables created empty.
- SQLite integrity check: OK.
- Foreign key violations: 0.

Migration rollback tested with simulated failures.

Archive state transition enforcement, operation orchestration
and interruption reconciliation remain to be implemented.

## Transactional archive operation journal

The archive journal records persistent operation intentions
and enforces conservative state transitions:

- PLANNED: archive operation reserved.
- STAGED: temporary recording copy verified.
- PUBLISHED: final archive publication verified.
- REVIEW: operation suspended for investigation.

Identical event retries are idempotent.
Conflicting evidence and invalid transitions are rejected.
Previous events remain available for investigation.

### Bench validation — 2026-12-28

- Archive planning unit tests: 23 passed.
- Archive transition unit tests: 28 passed.
- Full regression suite: 841 passed.
- Verified staging duration: 1.445 seconds.
- Verified publication duration: 0.175 seconds.
- Total integration duration: 3.002 seconds.
- Command wall-clock duration: 3.189 seconds.
- SQLite connections closed and reopened between stages.
- All three journal states successfully restored.
- Staging evidence reconstructed from persistent records.
- Publication journal retry: idempotent.
- Independent archive SHA-256 verification: passed.
- Original catalog locations unchanged.
- Original file snapshot and SHA-256 unchanged.
- SQLite integrity check: OK.
- Foreign key violations: 0.
- Actual volume protection unchanged.

The destination was an isolated temporary microSD directory
using a simulated volume verification report.

This validation demonstrates journal persistence after
controlled database reopening, not recovery after an
unexpected process termination or physical power failure.

Operational eligibility checks, archive location registration,
interruption reconciliation and physical SSD acceptance
remain pending.

No original recording was deleted.

## Read-only physical archive evidence

The archive evidence inspector examines the expected temporary
and final filenames using a protected volume descriptor.

It distinguishes missing, verified, truncated or oversized,
hash-mismatched, unsafe, changed and unavailable files.

File identity checks include device, inode, size, timestamps,
mount ID, SHA-256 and hard-link count.

A valid publication pair requires verified content, matching
physical snapshots and exactly two hard links.

### Bench validation — 2026-12-28

- Archive evidence unit tests: 32 passed.
- Full regression suite: 873 passed.
- Six physical evidence scenarios validated:
  - Both archive files missing.
  - Verified temporary copy.
  - Verified publication with a shared inode.
  - Interrupted temporary copy.
  - Same-size corrupted content.
  - Independent copies with identical content.
- Interrupted copy inspection: 0.002 seconds.
- Corrupted content inspection: 0.086 seconds.
- Independent identical copies inspection: 0.167 seconds.
- Total integration duration: 2.499 seconds.
- Command wall-clock duration: 2.649 seconds.
- Original snapshot and SHA-256 unchanged.
- Inspected archive file snapshots unchanged.
- Actual volume protection unchanged.

All destination scenarios used isolated temporary directories
on the microSD with simulated volume verification.

Inspection is read-only and provides point-in-time evidence.
Automatic reconciliation decisions, operational volume binding,
unexpected interruption testing and SSD validation remain pending.

## Archive reconciliation decision policy

The reconciliation policy compares persistent journal
events with read-only physical archive evidence.

It distinguishes operations requiring initial staging,
staging verification, publication resumption, publication
verification, publication confirmation, waiting or review.

Decisions retain the operation ID and observed journal
event ID to support subsequent stale-decision checks.

The policy does not modify files or the catalog.

### Bench validation — 2026-12-28

- Reconciliation policy unit tests: 35 passed.
- Full regression suite: 908 passed.
- Six integrated reconciliation scenarios passed.
- Unrecorded physical staging correctly identified.
- Unrecorded physical publication correctly identified.
- Publication confirmation duration: 0.173 seconds.
- Unrecorded publication assessment: 0.171 seconds.
- Missing final archive name assessment: 0.088 seconds.
- Total integration duration: 2.588 seconds.
- Command wall-clock duration: 2.780 seconds.
- Three persistent journal events preserved.
- No journal changes during policy assessment.
- Original catalog locations unchanged.
- Original snapshot and SHA-256 unchanged.
- SQLite integrity check: OK.
- Foreign key violations: 0.
- Actual volume protection unchanged.

The integration test used a real recording and isolated
destination directories with simulated volume verification.

Journal updates between scenarios were explicitly performed
using actual staging and publication results.

Automated recovery execution, destination volume binding,
durability checks and unexpected termination testing
remain pending.

## Volume-bound archive assessment

Archive assessment binds the persistent destination volume
identity to the verified physical volume before inspecting
archive files.

The journal record and destination UUID are checked again
after physical evidence inspection.

Changed journal evidence, changed destination identity and
incorrect volumes invalidate the assessment.

### Bench validation — 2026-12-28

- Archive assessment unit tests: 24 passed.
- Full regression suite: 932 passed.
- Five volume-bound assessment scenarios passed.
- Recorded staging assessment: 0.087 seconds.
- Unrecorded publication assessment: 0.176 seconds.
- Recorded publication assessment: 0.173 seconds.
- Wrong destination UUID: rejected.
- Physical inspection prevented for the wrong volume.
- All assessments used SQLite read-only connections.
- Catalog writes during assessment: 0.
- SQLite integrity check: OK.
- Foreign key violations: 0.
- Original catalog locations unchanged.
- Original recording unchanged.
- Actual volume protection unchanged.
- Total integration duration: 2.499 seconds.
- Command wall-clock duration: 2.675 seconds.

The destination used isolated temporary directories and
simulated volume verification. Actual SSD acceptance and
automatic recovery execution remain pending.

Assessment results represent point-in-time observations.

## Archive recovery durability verification

Recovered archive evidence is revalidated against the
previous volume-bound assessment.

The recovered file descriptor is verified, its content is
hashed again, and both file and directory are synchronized.

Physical evidence and volume identity are checked again
after synchronization.

Synchronization failures or changed evidence prevent
the production of a durability proof.

### Bench validation — 2026-12-28

- Archive durability unit tests: 25 passed.
- Full regression suite: 957 passed.
- Real recording size: approximately 100.22 MB.
- Recovered staging synchronization: 0.250 seconds.
- Recovered publication synchronization: 0.419 seconds.
- Simulated directory synchronization failure: rejected.
- Catalog writes during verification: 0.
- Archive files preserved.
- Independent archive SHA-256 verification: passed.
- Original recording unchanged.
- SQLite integrity check: OK.
- Foreign key violations: 0.
- Actual volume protection unchanged.
- Total integration duration: 3.206 seconds.
- Command wall-clock duration: 3.391 seconds.

The destination used isolated temporary directories and
simulated volume verification.

Successful fsync calls do not establish physical SSD
power-loss tolerance.

Transactional recovery execution, physical SSD acceptance
and unexpected termination testing remain pending.

## Transactional recovery of archive journal events

The archive recovery component reconstructs missing STAGED
and PUBLISHED events using verified physical archive evidence.

Recovery requires original source verification, destination
volume binding, file and directory synchronization, and
an unchanged journal record inside a write transaction.

Failed recovery transactions are rolled back.
Repeated successful recovery attempts do not create
duplicate journal events.

### Bench validation — 2026-12-28

- Archive recovery unit tests: 28 passed.
- Full regression suite: 985 passed.
- Simulated synchronization failure: rejected.
- Transaction rollback: verified.
- STAGED event recovery: 0.528 seconds.
- PUBLISHED event recovery: 0.856 seconds.
- Both recovery retries: idempotent.
- Persistent journal events: exactly 3.
- SQLite integrity check: OK.
- Foreign key violations: 0.
- Original catalog locations unchanged.
- Independent archive SHA-256 verification: passed.
- Original recording and archive files preserved.
- Actual volume protection unchanged.
- Total integration duration: 4.031 seconds.
- Command wall-clock duration: 4.204 seconds.

The validation used a real recording, a temporary catalog
and an isolated destination with simulated volume verification.

Interruption windows and synchronization failures were
simulated. Actual process termination, physical power loss
and physical SSD acceptance remain pending.

Archive location registration and operational orchestration
remain to be implemented.

No original recording was deleted.

## Explicit archive source location selection

Archive planning now supports an explicit source location ID.

New operations require explicit selection when a recording
has multiple active physical locations.

Existing operations reuse their persisted source location
when no explicit selection is supplied.

Planning rejects inactive sources, locations belonging to
another recording, same-volume archival operations, occupied
destination paths and an existing active copy on the
destination volume.

### Validation — 2026-12-28

- Source location selection unit tests: 15 passed.
- Full regression suite: 1000 passed.

Multiple active locations were simulated in isolated
test catalogs. The operational catalog schema remains
at version 3 pending transactional migration.

## Catalog schema version 4 — multi-volume locations

Schema version 4 replaces the legacy single-location
uniqueness index with a multi-volume location index.

Each recording may have one active physical location
per registered storage volume.

Existing path uniqueness and location history constraints
are preserved.

Transactional migration is supported directly from
schema versions 1, 2 and 3.

### Bench validation — 2026-12-28

- Multi-volume schema unit tests: 20 passed.
- Full regression suite: 1020 passed.
- Historical version 3 implementation used for migration.
- Migration duration: 0.011396 seconds.
- All existing rows in the seven catalog tables preserved.
- Recording, qualification and archive history unchanged.
- Two active locations for one recording accepted.
- Duplicate active location on the same volume rejected.
- SQLite integrity check: OK.
- Foreign key violations: 0.
- Migrated database size: 102400 bytes.
- Original recording unchanged.
- Total integration duration: 0.421 seconds.
- Command wall-clock duration: 0.517 seconds.

The validation used a temporary catalog, a real recording
and explicitly synthetic qualification and journal fixtures.

Migration rollback tested for all three legacy schema versions.
No operational database was migrated.

Automatic registration of verified archive locations
remains to be implemented.

## Transactional archive location registration

Verified archive publications can be registered as active
physical locations of an existing recording.

Registration requires confirmed publication, verified
destination volume identity, matching physical evidence
and unchanged persistent journal records.

Identical retries return the existing location ID.
Conflicting or historical locations are rejected.

### Bench validation — 2026-12-28

- Archive location registration unit tests: 29 passed.
- Full regression suite: 1049 passed.
- Real recording with a matching ingestion qualification.
- Ingestion database accessed in read-only mode.
- Archive publication verified.
- Archive location registration duration: 0.350 seconds.
- Initial registration: CREATED.
- Registration after database reopening: UNCHANGED.
- Source location ID: 1.
- Archive location ID: 2.
- Recordings: 1.
- Contents: 1.
- Active locations: 2.
- Qualification links: 1.
- Archive operations: 1.
- Archive events: 3.
- Original recording and qualification identities unchanged.
- Original location and archive journal unchanged.
- SQLite integrity check: OK.
- Foreign key violations: 0.
- Independent archive SHA-256 verification: passed.
- Original video unchanged.
- Actual volume protection unchanged.
- Total integration duration: 2.733 seconds.
- Command wall-clock duration: 2.937 seconds.

Concurrent registration was validated with two threads
using independent SQLite connections.

The integration test used a real qualified recording and an
isolated temporary destination with simulated volume verification.

Operational eligibility enforcement, orchestration, temporary
name reconciliation and physical SSD acceptance remain pending.

No original recording was deleted.

## Archive candidate eligibility

Archive eligibility compares the latest qualification
with current transfer correlation evidence.

A candidate requires a matching physical file snapshot,
positive qualification, successful transfer, matching
byte count and consistent transfer event identifiers.

Individual inspection repeats the qualification and
transfer evidence checks before confirming a candidate.

### Bench validation — 2026-12-28

- Archive eligibility unit tests: 28 passed.
- Full regression suite: 1077 passed.
- Original recordings inspected: 169.
- Archive candidates: 166.
- Uncertain recordings: 3.
- Candidate volume: 9031120960 bytes (8.411 GiB).
- Initial read-only reference audit: 0.080 seconds.
- Batch assessment duration: 0.030 seconds.
- Individual assessment duration: 4.585 seconds.
- Mean individual inspection: 27.130 milliseconds.
- Assessment discrepancies: 0.
- Transfer evidence unchanged.
- Database writes: 0.
- Original file snapshots unchanged.
- Total integration duration: 4.644 seconds.
- Command wall-clock duration: 4.767 seconds.

Candidate status does not independently authorize archival.

Operational ingestion source identity, actual log readiness
and coordination with concurrent ingestion remain pending.

Uncertain recordings remain protected.

## Ingestion source identity verification

Storage V1 verifies the identity of the ingestion database
before accepting qualification evidence.

The source binding includes an assigned source UUID,
canonical database path, filesystem UUID, database inode
and a historical qualification anchor with a SHA-256 digest.

The verification checks physical database identity,
expected schema and historical anchor consistency.
Normal additions to the qualification history are allowed.

Connections are opened in read-only mode.
Source verification is repeated before and after access.

### Bench validation — 2026-12-28

- Ingestion source identity unit tests: 24 passed.
- Full regression suite: 1101 passed.
- Operational source enrollment: verified.
- Historical qualification anchor ID: 169.
- Qualification records accessible: 169.
- Enrollment duration: 0.008 seconds.
- Incorrect inode: rejected.
- Incorrect anchor digest: rejected.
- Missing anchor: rejected.
- Verified connections: 10.
- Mean verified connection duration: 2.201 milliseconds.
- Database access: read-only.
- Database writes: 0.
- Total integration duration: 0.039 seconds.
- Command wall-clock duration: 0.147 seconds.

The source binding was temporary and was not persisted.

Persistent binding configuration and operational ingestion
readiness verification remain pending.

Source binding detects common accidental database replacement
and historical anchor inconsistencies. It does not provide
cryptographic authentication of the complete database.

## Persistent ingestion source configuration

The ingestion source binding can be stored in a private,
versioned JSON configuration file independent of both
SQLite databases.

The configuration requires a private directory with mode
0700 and a regular file with mode 0600, owned by the
current application user.

Publication uses an exclusive temporary file, file
synchronization, non-overwriting hard-link publication
and directory synchronization.

Existing configurations cannot be silently replaced.
Unsafe permissions, symbolic links, multiple hard links,
invalid schemas and concurrent file changes are rejected.

### Bench validation — 2026-12-28

- Source configuration unit tests: 32 passed.
- Full regression suite: 1133 passed.
- Independent Python processes: 2.
- Source enrollment and persistence: 0.008 seconds.
- Configuration reopening and verification: 0.007 seconds.
- Original source identity preserved.
- Qualification records accessible: 169.
- Identity replacement: rejected.
- Database writes: 0.
- Configuration permissions: 0600.
- Configuration directory permissions: 0700.
- Configuration size: 326 bytes.
- Configuration content and identity unchanged.
- Temporary files remaining: 0.
- Total integration duration: 0.203 seconds.
- Command wall-clock duration: 0.269 seconds.

The validation used a temporary binding and the operational
ingestion database in read-only mode.

Operational configuration installation remains pending.
Physical power-loss tolerance has not been validated.

A failed publication synchronization must be investigated
before retrying enrollment. Existing bindings are never
automatically overwritten.

## Operational ingestion readiness assessment

Storage V1 compares physical ingestion logs with persistent
source registrations, byte checkpoints and historical anchors.

The assessment verifies exact log discovery, physical file
identity, complete log consumption and transfer cursor
synchronization.

Physical log descriptors remain open during assessment.
Changes in log identity, log content metadata, log discovery
or SQLite data version prevent a READY result.

Active transfers are reported separately from log readiness.

### Bench validation — 2026-12-28

- Ingestion readiness unit tests: 30 passed.
- Full regression suite: 1163 passed.
- Initial operational log audit: READY.
- Latest event and transfer cursor: 4937.
- Missing physical log: rejected.
- Unsupported log archive: rejected.
- Repeated readiness assessments: 100.
- READY results: 100.
- Total assessment duration: 0.070 seconds.
- Mean assessment duration: 0.701 milliseconds.
- Database writes: 0.
- Open read transaction after assessment: False.
- Ingestion source identity: verified.
- Total integration duration: 0.094 seconds.
- Command wall-clock duration: 0.241 seconds.

The assessment uses read-only access to the operational
ingestion database and physical log files.

Readiness establishes an observed point-in-time condition.
It does not independently authorize archival or guarantee
that new transfers cannot start immediately afterward.

Individual recording eligibility, source stability and
operational orchestration remain necessary.

## Archive source verification gate

The source verification gate combines ingestion database
identity, operational log readiness, current recording
eligibility and verified SHA-256 content identity.

Readiness and recording eligibility are checked again
after hashing. Changes in ingestion evidence, SQLite
data version or physical recording identity prevent
a READY result.

Uncertain or conflicting recordings require review.
Unavailable or changing evidence delays processing.

### Bench validation — 2026-12-29

- Archive source gate tests: 28 passed.
- Full regression suite: 1191 passed.
- Real qualified recording samples: 3.
- READY results: 3.
- Real uncertain recording samples: 3.
- REVIEW results: 3.
- Independent SHA-256 verification: passed.
- Original recordings preserved.
- Ingestion database access: read-only.
- Archive writes: 0.
- Total integration duration: 2.137 seconds.
- Command wall-clock duration: 2.243 seconds.

Source verification is a point-in-time assessment.
A READY result does not independently authorize
file deletion or establish permanent source stability.

Catalog preparation and protected archive execution
remain pending.

## Archive operation preparation

Archive preparation combines verified source evidence,
recording registration, qualification linkage and durable
archive destination reservation.

Both logical volumes must be registered with distinct
filesystem UUIDs. The source filesystem is physically
verified and the recording snapshot is rechecked between
catalog operations.

New archive filenames use the recording UUID. The original
filename remains preserved in the catalog.

Registration, qualification linkage and reservation use
independent transactions. Partial preparation can be resumed
without duplicate identities or reservations.

An existing REVIEW operation remains suspended.

### Bench validation — 2026-12-29

- Archive preparation unit tests: 29 passed.
- Full regression suite: 1220 passed.
- Qualified real recordings prepared: 3.
- Uncertain recordings rejected: 3.
- Persistent archive reservations: 3.
- Journal events: 3.
- Reopened catalog: identities and reservations unchanged.
- Duplicate reservations: 0.
- SQLite integrity: OK.
- Foreign key violations: 0.
- Catalog size: 102400 bytes.
- Original file snapshots unchanged.
- Ingestion database access: read-only.
- Archive file writes: 0.
- Total integration duration: 0.785 seconds.
- Command wall-clock duration: 0.963 seconds.

The validation used a temporary catalog and a simulated
logical destination. No physical SSD was required.

A prepared reservation does not authorize file copying.
Protected destination access and fresh source verification
remain necessary before archive execution.

## Recoverable archive execution

The archive executor performs at most one state transition
per invocation using a verified destination descriptor.

Before execution, it verifies the current ingestion source,
qualification linkage, source content identity and registered
volume identities.

A cooperative exclusive directory lock prevents concurrent
archive executors from processing the same destination.

The executor supports normal staging, publication, missing
journal event recovery and idempotent archive location
registration.

### Bench validation — 2026-12-29

- Archive execution tests: 25 passed.
- Full regression suite: 1245 passed.
- Real 4K recordings archived: 2.
- Normal execution: passed.
- Simulated staging journal interruption: recovered.
- Simulated publication journal interruption: recovered.
- Recording locations: 4.
- Archive operations: 2.
- Persistent archive events: 6.
- Duplicate archive registrations: 0.
- SQLite integrity: OK.
- Foreign key violations: 0.
- Independent archive SHA-256 verification: passed.
- Original recordings unchanged.
- Actual volume protection unchanged.
- Total integration duration: 8.207 seconds.
- Command wall-clock duration: 8.439 seconds.

The isolated test destination was created on the microSD
under the operator home directory. The physical SSD
acceptance report was simulated only within the test process.

The initial benchmark attempt used /tmp, which is tmpfs
on Noctua and does not expose a physical block device.
The benchmark was repeated on ext4 successfully.

No operational archival service is installed. No original
recordings are deleted. Physical SSD acceptance, real power
interruption and endurance validation remain pending.

## Bounded archive queue

The archive queue derives pending work from the persistent
archive journal and recording location catalog.

Operations are prioritized in the following order:

1. PUBLISHED operations requiring location registration.
2. STAGED operations requiring publication.
3. PLANNED operations requiring staging.

Completed catalog locations and operations requiring review
are excluded from the execution queue.

Queue selection is read-only and returns a bounded number
of pending operations while preserving aggregate counts.

Catalog completion is not an independent verification of
physical archive integrity.

### Bench validation — 2026-12-29

- Archive queue unit tests: 28 passed.
- Full regression suite: 1273 passed.
- Synthetic archive operations: 5000.
- Recording locations: 6000.
- Archive journal events: 11000.
- Pending operations: 3000.
- Completed operations: 1000.
- Review operations: 1000.
- Selected operations: 20.
- Priority selection: correct.

### SQL query optimization

Destination path history is aggregated once using a common
table expression instead of repeatedly scanning historical
locations for each archive operation.

| Measurement | Before | After |
| --- | ---: | ---: |
| Median queue assessment | 3.096 s | 0.076 s |
| Full benchmark duration | 10.027 s | 0.983 s |

- Assessment speedup: approximately 40.7 times.
- Assessment duration reduction: approximately 97.5 percent.
- SQLite integrity: OK.
- Foreign key violations: 0.
- Database writes: 0.
- Open transaction after assessment: False.

The benchmark used three assessments per configuration and
a temporary synthetic catalog on the microSD.

No schema migration was required. Energy savings have not
been measured.

## Archive retry policy

Archive execution outcomes determine subsequent retry
eligibility.

Transient WAIT outcomes use configurable exponential
backoff, starting at 30 seconds and capped at 900 seconds
by default.

Successful journal progress resets consecutive waits.
REVIEW and COMPLETE states prevent automatic retries.
Backward clock changes and inconsistent journal identity
prevent normal execution.

### Persistent retry schema — version 5

The archive_retry_state table stores one retry state per
archive operation, including its associated journal event,
attempt count, consecutive waits and UTC timestamps.

Composite foreign keys prevent association with an event
belonging to another archive operation.

Schema migration preserves all historical catalog data.

### Bench validation — 2026-12-29

- Archive retry policy tests: 30 passed.
- Archive retry schema tests: 26 passed.
- Full regression suite: 1329 passed.
- Historical version 4 catalog migrated to version 5.
- Original catalog tables: 7.
- Migrated catalog tables: 8.
- Original database size: 102400 bytes.
- Migrated database size: 118784 bytes.
- Migration duration: 0.019930 seconds.
- Original catalog rows unchanged.
- Retry status preserved after database reopening: DEFERRED.
- Persisted retry delay: 30 seconds.
- SQLite integrity: OK.
- Foreign key violations: 0.
- Original recording unchanged.
- Ingestion database access: read-only.
- Total integration duration: 0.279 seconds.
- Command wall-clock duration: 0.408 seconds.

The migration used the historical version 4 implementation
from Git, a temporary catalog, real recording qualification
evidence and a synthetic archive reservation and retry state.

Transactional retry updates and operational scheduling
remain pending.

## Transactional archive retry persistence

Retry observations combine the latest archive journal event
and stored retry state within a consistent read transaction.

Execution outcomes are persisted transactionally using
compare-and-set semantics. Stale observations and conflicting
concurrent updates are rejected. Identical outcome replays
do not increment the attempt counter twice.

Archive completion requires matching persistent journal
and archive location evidence.

### Bench validation — 2026-12-29

- Archive retry store tests: 30 passed.
- Full regression suite: 1359 passed.
- Independent worker processes: 2.
- Persistent retry state restoration: passed.
- Premature retry: rejected.
- Retry at scheduled deadline: authorized.
- Persisted attempt count: 2.
- Second retry delay: 60 seconds.
- Duplicate outcome update: idempotent.
- Clock rollback: detected.
- SQLite integrity: OK.
- Foreign key violations: 0.
- Original recording unchanged.
- Archive file writes: 0.
- Total integration duration: 0.524 seconds.
- Command wall-clock duration: 0.609 seconds.

The benchmark used simulated execution failures and timestamps
with a real recording qualification and temporary catalog.

An interruption before retry transaction completion may
leave the previous retry state in place. Persistent archive
journal reconciliation remains necessary after restart.

## Retry-aware archive queue and bounded scheduling

The archive queue excludes deferred operations before
applying the selection limit. Persistent review states,
clock inconsistencies and conflicting completion evidence
prevent execution.

The scheduler processes a bounded number of operations,
with one execution step per operation during each cycle.

A cooperative catalog directory lock serializes scheduler
cycles. The verified archive directory retains its own
execution lock.

Default cycle limits are five operations and a soft
15-second time budget checked between operations.

An unavailable archive volume prevents execution. A
failure to persist an execution outcome stops the cycle.

### Bench validation — 2026-12-29

- Retry-aware queue tests added: 18.
- Archive scheduler tests: 25 passed.
- Full regression suite: 1402 passed.
- Real 4K recordings archived: 2.
- Missing destination volume: rejected.
- Deferred operation did not block other recordings.
- Premature retry: prevented.
- Successful progress reset consecutive waits.
- Simulated publication journal interruption: recovered.
- Completed archive operations: 2.
- Persisted execution attempts: 8.
- Archive events: 6.
- Recording locations: 4.
- Duplicate archive registrations: 0.
- SQLite integrity: OK.
- Foreign key violations: 0.
- Independent SHA-256 verification: passed.
- Original recordings unchanged.
- Actual volume protection unchanged.
- Total integration duration: 5.718 seconds.
- Command wall-clock duration: 5.949 seconds.

The benchmark used real recordings, isolated temporary
archive copies, simulated failure conditions, simulated
retry timestamps and a simulated destination identity.

Automatic discovery of new recordings, periodic service
execution and physical SSD acceptance remain pending.

## Automatic recording discovery

The discovery module identifies eligible incoming recordings
without modifying the ingestion database or storage catalog.

Existing archive reservations are excluded from new work.
Operations requiring updated qualification linkage receive
priority. Candidate selection is bounded and deterministic.

Physical recording snapshots, source identity and ingestion
readiness are verified before returning selected candidates.

### Bench validation — 2026-12-29

- Discovery unit tests: 28 passed.
- Full regression suite: 1430 passed.
- Discovery passes: 2.
- Prepared archive operations: 3.
- Duplicate selections: 0.
- SQLite integrity: OK.
- Foreign key violations: 0.
- Original recording snapshots unchanged.
- Ingestion database access: read-only.
- Archive file writes: 0.
- Total integration duration: 0.859 seconds.
- Command wall-clock duration: 1.040 seconds.

The integration benchmark used real incoming recordings,
a temporary catalog and a simulated destination identity.

Automatic batch preparation and coordinated storage
service execution remain pending.

## Bounded archive batch preparation

The batch preparation module connects automatic recording
discovery to durable archive operation preparation.

Each selected recording is verified again before catalog
registration. A recording that no longer matches its
discovered physical snapshot is deferred.

The default preparation limits are five operations and a
soft 15-second time budget checked between operations.

Individual waiting and review outcomes do not prevent
other selected candidates from being processed.

### Bench validation — 2026-12-30

- Additional individual preparation tests: 3 passed.
- Batch preparation tests: 24 passed.
- Full regression suite: 1457 passed.
- Successive preparation cycles: 3.
- Cycle limits: 5, 3 and 2 recordings.
- Unique prepared archive operations: 10.
- Duplicate selections: 0.
- Persistent archive queue: 10 pending operations.
- SQLite integrity: OK.
- Foreign key violations: 0.
- Original recording snapshots unchanged.
- Ingestion database access: read-only.
- Archive file writes: 0.
- Temporary catalog size: 126976 bytes.
- Total integration duration: 4.855 seconds.
- Command wall-clock duration: 5.051 seconds.

The integration benchmark used real recordings, a
temporary catalog and a simulated destination identity.

Preparation failure fairness, backlog control and
coordinated storage orchestration remain pending.

## Fair candidate rotation

Discovery supports a continuation cursor based on
candidate priority, recording modification time and path.

The batch preparation report returns the cursor of
the last attempted candidate, including waiting and
review outcomes.

Subsequent discovery passes continue after this cursor
and wrap around when reaching the end of the eligible
candidate list.

This prevents repeatedly failing candidates from
monopolizing bounded preparation cycles.

### Bench validation — 2026-12-30

- Additional discovery tests: 10 passed.
- Additional batch preparation tests: 8 passed.
- Full regression suite: 1475 passed.
- Simulated blocked recordings: 2.
- Other recordings successfully prepared: 4.
- Explicit wrap-around verification: passed.
- Duplicate reservations: 0.
- SQLite integrity: OK.
- Foreign key violations: 0.
- Original recording snapshots unchanged.
- Ingestion database access: read-only.
- Archive file writes: 0.
- Total integration duration: 0.656 seconds.
- Command wall-clock duration: 0.859 seconds.

The cursor is currently maintained by the caller.
Persistent cursor restoration across service restarts
remains pending.

## Archive backlog protection

Candidate discovery distinguishes new archive
reservations from qualification refresh work.

Separate limits control total selected work and
new reservations. Existing reservations can be
refreshed even when no new reservations are allowed.

Batch preparation rejects inconsistent selection
limits, duplicate candidates and ineligible candidates.

### Bench validation — 2026-12-30

- Additional archive preparation tests: 3 passed.
- Additional discovery tests: 7 passed.
- Additional batch preparation tests: 9 passed.
- Full regression suite: 1494 passed.
- Initial simulated backlog limit: 3 operations.
- Qualification refresh at full backlog: passed.
- Original archive operation identity preserved.
- Additional reservations at full backlog: prevented.
- Increased backlog limit: 5 operations.
- Final pending archive operations: 5.
- Duplicate reservations: 0.
- SQLite integrity: OK.
- Foreign key violations: 0.
- Original recordings unchanged.
- Ingestion database access: read-only.
- Archive file writes: 0.
- Total integration duration: 0.744 seconds.
- Command wall-clock duration: 0.954 seconds.

The integration benchmark used real recordings
and a temporary catalog with a deliberately
incomplete archive reservation.

Operational backlog limits will be coordinated
by the storage orchestration cycle.

## Coordinated Storage V1 orchestration

The storage orchestrator combines destination volume
verification, archive execution, persistent queue
assessment and bounded preparation of new recordings.

A shared exclusive catalog lock prevents cooperating
storage cycles from overlapping.

Existing archive work receives priority. New preparation
is limited by the remaining backlog capacity and cycle
time budget.

Unavailable or inconsistent destination volumes prevent
processing. Warning capacity permits existing work and
qualification refresh without expanding the backlog.

### Bench validation — 2026-12-30

- Storage orchestrator tests: 33 passed.
- Existing archive scheduler tests: 25 passed.
- Full regression suite: 1527 passed.
- Coordinated storage cycles: 4.
- Actual volume protection rejection: passed.
- Real 4K archives completed: 2.
- New pending reservations: 2.
- Duplicate reservations: 0.
- Independent source and archive SHA-256 verification: passed.
- SQLite integrity: OK.
- Foreign key violations: 0.
- Original recordings unchanged.
- Ingestion database access: read-only.
- Actual volume protection unchanged.
- Total integration duration: 2.427 seconds.
- Command wall-clock duration: 2.667 seconds.

The integration benchmark used an isolated temporary
catalog and real recording copies on a simulated
archive volume. No operational archive volume was mounted.

Physical SSD acceptance, permanent service configuration,
cursor persistence, temporary-link cleanup, hardware
interruption and endurance validation remain pending.

## Persistent discovery state schema

Catalog schema version 6 introduces the
archive_discovery_state table.

Discovery continuation is scoped to the ingestion
source identity, incoming volume, destination volume,
camera identity and incoming root.

The cursor stores the selection priority, recording
modification timestamp and relative filename.

The cursor is advisory and does not constitute
archival or qualification evidence.

### Bench validation — 2026-12-30

- Historical schema version: 5.
- Migrated schema version: 6.
- Catalog tables: 9.
- Existing recording and archive history preserved.
- Catalog reopening: passed.
- SQLite integrity: OK.
- Foreign key violations: 0.
- Migrated test catalog size: 131072 bytes.
- Original recording unchanged.
- Ingestion database access: read-only.
- Archive file writes: 0.
- Total benchmark duration: 0.046 seconds.
- Command wall-clock duration: 0.164 seconds.

Cursor persistence and orchestration integration
remain to be implemented.

## Transactional discovery cursor persistence

The discovery store restores and persists continuation
cursors through independent SQLite transactions.

Cursor updates use compare-and-set semantics to reject
stale observations and provide idempotent retries.

Cursor rotation may legitimately return to an earlier
selection position. Cursor persistence does not authorize
archival or deletion of recordings.

### Bench validation — 2026-12-30

- Dedicated discovery store tests: 29 passed.
- Independent Python processes: 2.
- Persistent cursor rows: 1.
- Final cursor preserved.
- SQLite integrity: OK.
- Foreign key violations: 0.
- Original recordings unchanged.
- Archive file writes: 0.
- Total benchmark duration: 0.304 seconds.
- Command wall-clock duration: 0.365 seconds.

Persistent cursor integration into the storage
orchestrator remains pending.

## Persistent cursor orchestration

The storage orchestrator restores discovery continuation
state by default and persists verified batch progress
under the shared catalog lock.

Cursor persistence failures stop the current cycle.
Previously committed archive operations remain recoverable.

Manual cursor mode remains available for isolated tests.

### Bench validation — 2026-12-30

- Storage orchestrator tests: 48 passed.
- Additional persistence integration tests: 15 passed.
- Coordinated cycles with catalog reopening: 4.
- Completed real recording archives: 2.
- Persistent cursor restoration: passed.
- Independent archive SHA-256 verification: passed.
- SQLite integrity: OK.
- Foreign key violations: 0.
- Original recordings unchanged.
- Actual volume protection unchanged.
- Total benchmark duration: 2.414 seconds.
- Command wall-clock duration: 2.657 seconds.

The destination volume was simulated in an isolated
temporary directory. Physical SSD validation is pending.

## Archive cleanup decision policy

Temporary archive hard links reference the same inode
as the published recording.

Removing the temporary link changes the inode ctime
without changing the recording content or mtime.

Cleanup requires a verified registered archive, a valid
publication event and an explicit authorization.

An absent temporary link without prior authorization
requires manual review.

### Bench validation — 2026-12-30

- Dedicated cleanup policy tests: 27 passed.
- Physical cleanup decisions validated: 5.
- Final archive link count: 1.
- Independent archive SHA-256 verification: passed.
- Original recording unchanged.
- Actual volume protection unchanged.
- Operational catalog writes: 0.
- Total policy benchmark duration: 1.726 seconds.
- Command wall-clock duration: 1.903 seconds.

Cleanup authorization was simulated in memory.
Persistent authorization and physical cleanup execution
remain to be implemented.

## Persistent archive cleanup schema

Catalog schema version 7 introduces archive_cleanup_state.

Each cleanup state references an archive operation,
its publication event and a registered archive location.

Authorization and completion are distinct persistent
states. Completion requires the final inode ctime and
a completion timestamp.

### Bench validation — 2026-12-30

- Dedicated cleanup schema tests: 24 passed.
- Full regression suite: 1643 passed.
- Historical schema version: 6.
- Migrated schema version: 7.
- Catalog tables: 10.
- All existing rows preserved.
- Persistent discovery cursor unchanged.
- Migration duration: 0.001892 seconds.
- Migrated catalog size: 143360 bytes.
- SQLite integrity: OK.
- Foreign key violations: 0.
- Original recording unchanged.
- Ingestion database access: read-only.
- Archive file writes: 0.
- Total benchmark duration: 0.041 seconds.
- Command wall-clock duration: 0.164 seconds.

Transactional cleanup persistence and physical
execution remain pending.

### Durable archive cleanup authorization and completion

Validated on 2026-12-30.

- Persistent cleanup authorization bound to publication evidence.
- Recovery after temporary hard-link removal.
- Durable file and directory synchronization.
- Transactional archive location update and cleanup completion.
- Idempotent completion after database reopening.
- Cleanup-aware archive queue classification.
- Preservation of historical publication evidence.
- Preservation of the original recording and source location.

Bench validation:

- Full regression suite: 1703 tests passed.
- Final archive SHA-256: verified.
- SQLite integrity: OK.
- Foreign key violations: 0.
- Integration benchmark duration: 3.606 seconds.
- Actual volume protection remained effective.

Temporary hard-link removal was performed manually within
an isolated benchmark. Automated removal and physical SSD
validation remain pending.

### Automated archive temporary-link removal

Validated on 2026-12-30.

- Persistent authorization required before removal.
- Exclusive volume lock and protected directory access.
- Automated removal of the temporary hard link only.
- Recovery after database reopening.
- Final archive SHA-256 verified.
- Historical evidence and original recording preserved.
- SQLite integrity OK; foreign key violations: 0.
- Removal duration: 0.251 seconds.
- Total benchmark duration: 3.284 seconds.
- Full regression: 1717 tests passed.

Physical SSD validation remains pending.

### Recoverable archive cleanup execution

Validated on 2026-12-30 with a 100.22 MB recording.

Four successive execution cycles completed successfully:
authorization, temporary link removal, durable completion
and idempotent confirmation.

The catalog and volume descriptor were reopened between cycles.

- Independent SHA-256 verification: OK.
- Original recording and publication history preserved.
- Archive queue complete count: 1.
- SQLite integrity: OK.
- Foreign key violations: 0.
- Total benchmark duration: 3.575 seconds.

Physical SSD validation remains pending.

### Bounded rotating cleanup queue

Validated on 2026-12-30.

Synthetic catalog: 5000 archive operations.

- Pending cleanup: 3000.
- Authorized cleanup: 1000.
- Unique selections across three cycles: 60.
- Duplicate selections: 0.
- Median selection duration: 0.119 seconds.
- Database writes during selection: 0.
- SQLite integrity: OK.
- Foreign key violations: 0.

Full regression: 1747 tests passed.

Persistent cursor and cleanup cycle integration remain pending.

### Catalog version 8 — cleanup continuation cursor

Validated on 2026-12-30.

Historical version 7 created from commit 5f02be9
and migrated after completing a real-recording cleanup.

- Tables: 10 to 11.
- Original catalog size: 143360 bytes.
- Migrated catalog size: 155648 bytes.
- Migration duration: 0.018813 seconds.
- All existing rows preserved.
- Previous cleanup completion preserved.
- New archive_cleanup_cursor table initially empty.
- SQLite integrity: OK.
- Foreign key violations: 0.
- Catalog reopening verified.
- Original recording unchanged.

Full regression: 1759 tests passed.
Cursor persistence functions remain pending.

### Transactional cleanup cursor persistence

Validated on 2026-12-31.

- Destination-specific cursor persistence.
- Historical publication event verification.
- Transactional compare-and-set updates.
- Stale observation and clock rollback rejection.
- Idempotent retries and circular continuation.
- Four independent processes restored persistent progress.
- Eight unique selections; zero duplicates.
- Archive history and recording locations unchanged.
- SQLite integrity OK; foreign key violations: 0.
- Benchmark duration: 0.628 seconds.
- Full regression: 1781 tests passed.

Cleanup cycle integration remains pending.

### Bounded autonomous cleanup scheduling

Validated on 2026-12-31.

Two real recordings: 50.86 MB and 100.22 MB.

- Six bounded cleanup transitions completed successfully.
- Persistent cursor restored between cycles.
- Seventh cycle returned IDLE.
- Completed cleanups: 2.
- Pending cleanup: 0.
- Independent SHA-256 verification: OK.
- Original recordings and historical evidence unchanged.
- SQLite integrity OK; foreign key violations: 0.
- Actual volume protection unchanged.
- Total benchmark duration: 6.968 seconds.
- Full regression: 1802 tests passed.

Storage orchestrator integration remains pending.
Physical SSD acceptance remains pending.

### Cleanup-aware archive retry and coordinated storage orchestration

Validated on 2026-12-31.

- Durable cleanup confirmation during archive execution retries.
- Existing archive location preserved with UNCHANGED status.
- Archive execution, cleanup and preparation coordinated under
  the same exclusive catalog lock.
- Default cleanup planning limits: five operations and ten
  seconds within a shared 30-second soft cycle budget.
- Destination identity revalidated before and after cleanup.
- Storage cycle stopped on unsafe cleanup outcomes.
- Persistent cleanup progress restored after catalog reopening.
- Full regression: 1812 tests reported passed on Noctua.

Integrated benchmark using two real 4K HEVC recording copies:

- Both archive and cleanup scenarios passed.
- Second sample size: 100.22 MB.
- Individual test durations: 0.588 and 2.440 seconds.
- Total benchmark duration: 4.860 seconds.
- Original SHA-256 hashes and physical snapshots unchanged.
- Published archive content preserved.
- SQLite integrity OK; foreign key violations: 0.
- Temporary destination and isolated catalog used.
- Destination identity and discovery remained simulated.

Implementation commits: 31afd5d and 860fc97.

Permanent service configuration, physical SSD acceptance,
source retention and hardware endurance remain pending.

### Protected persistent storage service

Validated on 2026-12-31.

- Periodic storage supervision and protected CLI.
- Existing private catalog required; implicit creation rejected.
- Persistent source binding loaded using the protected reader.
- Missing or incorrect archive destination prevents archival.
- Manual review returns exit code 2.
- Prepared systemd configuration prevents restart on exit code 2.
- Cooperative SIGINT and SIGTERM shutdown.
- Full regression: 1838 tests reported passed on Noctua.

Isolated real-process benchmark:

- Three consecutive UNAVAILABLE cycles.
- Archive writes: 0.
- Archive directory remained empty.
- Catalog and binding bytes unchanged.
- No ingestion database created.
- SIGTERM requested; clean exit code 0.
- Total benchmark duration: 2.241 seconds.

Implementation commit: 6f12fe7.

The systemd unit is prepared but not installed or enabled.
Physical SSD acceptance and operational service deployment
remain pending.

## Physical SSD acceptance and operational archive validation

Validated on 2026-12-31.

Hardware:
- PNY SATA SSD, 512110190592 bytes, USB-SATA adapter.
- USB SuperSpeed negotiated at 5000 Mbit/s; UASP active.
- SMART health PASSED; short self-test completed without error.
- No reallocated, pending or uncorrectable sectors reported.
- Kernel discard support exposed through the adapter.
- GPT partition table, ext4, 1% reserved blocks.
- Persistent UUID-based mount at /mnt/shadefeed-archive.
- Available capacity: 497781071872 bytes at initial measurement.
- Unmounted directory root-owned with mode 0555.
- Mounted archive directory owned by the operator with mode 0700.
- Real volume guard READY; wrong UUID and absent volume rejected.
- fstab verification passed.

Sequential fio benchmark, 2 GiB, direct I/O, 1 MiB blocks,
queue depth 1:
- Write: 315 MiB/s (330 MB/s), 6.509 seconds.
- Read: 357 MiB/s (374 MB/s), 5.738 seconds.
- I/O errors: 0.
- SSD temperature: 40 C before and after.
- Raspberry Pi throttling flags: 0x0 before and after.

The benchmark does not establish sustained write performance,
power consumption or long-duration thermal stability.

First physical archive benchmark:
- Original recording size: 44489612 bytes.
- Verified staging, publication and location registration.
- Durable cleanup and idempotent retry completed.
- Original and archived SHA-256 verified.
- SQLite integrity OK; foreign key violations: 0.
- Total benchmark duration: 2.699 seconds.
- Isolated bench artifacts removed after verification.

Operational catalog:
- Persistent schema V8 initialized.
- Actual incoming microSD and archive SSD registered.
- Operational ingestion binding created and verified.
- Seven manually supervised storage cycles completed.
- Backlog limit of 20 pending operations observed.
- Five durable archive/original pairs independently verified.
- Five further cleanups authorized at the final checkpoint.
- No source recordings deleted.

Storage service mount ordering adjusted in commit 9bf9a1b.
Systemd installation, boot validation, physical interruption,
source retention and endurance remain pending.

## Operational systemd deployment and boot validation

Validated on Noctua on 2026-12-31, following the Storage V1 merge
to main and the service Python module launch correction (9fac650).

- Full regression on the merged baseline: 1838 tests reported passed.
- The installed service uses the production checkout and virtual
  environment, with PYTHONPATH set to its src directory.
- Systemd unit verification and archive mount ordering checked.
- The service started at 18:18:14 CET and advanced bounded archive
  and cleanup cycles against the persistent operational catalog.
- A supervised stop at 18:19:55 completed after seven cycles with
  STOP_REQUESTED, Result=success and ExecMainStatus=0.
- At that offline checkpoint: 40 catalogued recordings, 20 completed
  archives, 20 pending archives, five pending cleanups, zero review
  items, and cleanup states AUTHORIZED=5 and COMPLETE=15.
- Catalog integrity check passed; 169 original videos were still present.
- Restart at 18:22:06 resumed processing with NRestarts=0.
- Following a reboot, the UUID-backed archive partition mounted with
  rw,nosuid,nodev,noexec,noatime; vsftpd, camera monitor, ingestion and
  storage services were all active.
- Post-boot storage PID 1138, NRestarts=0; repeated FINISHED cycles
  observed in the journal through 18:28:44 CET.
- Final documented terminal checkpoint: 18:30:08 CET.

This validates normal startup, graceful stop, restart and automatic
boot with the SSD present. Final backlog convergence and a post-boot
catalog integrity check were not recorded at this checkpoint.
Source retention/deletion policy, controlled interruption during active
operations, physical power-loss recovery and long-duration endurance
remain to be validated. No field deployment or 4G validation claimed.

## Full eligible backlog convergence and physical archive audit

Validated on Noctua on 2027-01-01 after a fresh start with the SSD.

- Archive SSD mounted on the expected ext4 mount with the intended
  security options; all four services active.
- At 13:19:03 CET: 135 catalogued recordings, 115 active archive
  locations, 115 completed cleanups, 169 original videos.
- At 13:25:49 CET: 166 catalogued recordings, 165 active archive
  locations, 160 completed cleanups, 169 original videos.
- Repeated IDLE cycles with zero eligible work observed from 13:26:50
  through 13:28:21 CET.

Independent read-only audit using the operational catalog:

- All 166 archive operations had completed cleanup and active source
  and destination locations.
- 166 original/archive pairs matched the catalog SHA-256 and expected
  size on both physical volumes.
- 169 original MP4 files remained on the incoming microSD.
- Zero unexpected entries in the archive root (ext4 lost+found excluded).
- SQLite integrity check OK; foreign key violations: zero.
- Audit elapsed time: 131.75 seconds.

Current physical file snapshots were independently assessed using the
Storage V1 qualification reader. Results: 166 QUALIFIED and 3 UNCERTAIN.
The three unarchived original files were all DECODE_OK, but two had
UNKNOWN transfer evidence and one had FAILED transfer evidence.
Transfer success was not established; the files remained on the
microSD and were not eligible for automatic archival.

The full eligible backlog has converged without source deletion.
This is a physical data-integrity and policy acceptance milestone,
not a validation of source retention, abrupt active-operation
interruption, physical power-loss recovery or long-duration endurance.
Final recorded terminal checkpoint: 13:35:36 CET.

## Physical missing-SSD and controlled hotplug acceptance

Validated on Noctua on 2027-01-01. See [hotplug deployment](storage-hotplug.md)
for the tested configuration and installation procedure.

- With the original service configuration, graceful stop and unmount
  followed by physical disconnection were safe. With the SSD absent,
  the service reported UNAVAILABLE and performed zero archive,
  preparation or cleanup operations; catalog and source binding SHA-256
  remained unchanged. All four services remained active.
- Physical USB reconnection did not automatically mount the SSD.
  A manual host mount still left Storage V1 reporting Ambiguous mount
  point. Mountinfo showed three entries at the same path inside the
  service namespace, including the underlying microSD bind mount.
  The conservative volume guard correctly rejected the ambiguity.
  A controlled service restart restored IDLE with the real SSD.
- Retained all existing volume and service sandbox protections.
  Added x-systemd.device-bound to the archive fstab entry, a storage
  service BindsTo/After mount drop-in, and UUID-specific udev activation.
  Systemd 257.13 and the udev rule were verified.
- Restarted the mount through systemd to apply the device dependency.
  Mount BindsTo=dev-sda1.device and storage BindsTo the archive mount
  were observed; systemd-analyze verify and udevadm verify passed.
- At 14:01:46 CET, stopping the mount automatically stopped Storage V1
  gracefully (exit 0, seven cycles). The unmounted root-owned 0555
  directory was preserved. After safe physical disconnection, the
  other three services remained active and storage intentionally inactive.
- Reconnected the SSD without any manual mount or service start.
  At 14:03:54 CET, Storage V1 automatically started with PID 3548 and
  immediately returned to IDLE; NRestarts=0.
- At 14:06:56 CET, operational catalog and source binding SHA-256
  exactly matched the pre-disconnection values. The new service
  namespace showed just one intended ext4 mount, with the SSD as root.

The previous active-waiting behavior without an SSD is intentionally
replaced by mount-bound service inactivity in this deployment.
Ingestion remains independent. This validates controlled removal
and automatic reattachment at idle, not abrupt disconnection during
I/O, a post-change reboot with and without the SSD, or physical
power-loss recovery. No guard was weakened and no production
Python code was changed.

## Revised lifecycle boot regression

Validated on Noctua on 2027-01-01.

- Reboot with SSD connected: intended ext4 mount present and all four
  services active; storage PID 1142, repeated IDLE cycles observed
  at 14:12:49–14:14:19 CET.
- Stopping the mount stopped storage cleanly (exit 0) before safe
  physical disconnection.
- Reboot with SSD absent: Noctua accessible via SSH, FTPS, camera
  monitor and ingestion active, storage inactive. At 14:16:41 CET,
  the storage service's dependency failure was recorded as expected.
- Reconnected the SSD without a manual mount or service start.
  Correct mount and storage PID 1705 active, NRestarts=0, repeated
  IDLE cycles observed through 14:20:43 CET.
- Final checkpoint 14:22:05 CET: SHA-256 of operational catalog and
  source binding identical to the pre-removal values.

The revised lifecycle now has controlled hotplug, boot-present,
boot-absent and attachment-after-absent-boot acceptance evidence.
Abrupt interruption during active operations, source retention,
physical power-loss and long-duration endurance remain pending.

## Active-process interruption acceptance

Validated on Noctua on 2027-01-01. Added four deterministic
SIGKILL tests in tests/test_archive_process_interruption.py, merged
to main in 8694518. No production Python changes.

The existing archive integration fixture uses a synthetic recording,
temporary catalog/source/destination directories and simulated
volume/source qualification checks. A forked child opens its own
catalog connection and is killed at a controlled checkpoint. The
parent verifies SIGKILL (not a timeout or normal exit), reopens the
catalog and checks recovery/protection, original identity, SQLite
integrity and foreign keys.

| Checkpoint | Observed outcome |
| --- | --- |
| Partial staging write | REVIEW, partial file and original preserved, no publication |
| Completed staging before journal update | VERIFY_STAGED recovery, correct final archive |
| Completed publication before journal update | VERIFY_PUBLISHED recovery, no duplicate |
| Temporary-link unlink inside cleanup transaction | Cleanup completed on retry; cleaned archive confirmed idempotently |

- All four tests passed on the default isolated fixture.
- Full regression: 1842 tests reported passed on Noctua.
- All four scenarios also passed with TMPDIR under a dedicated
  temporary directory on the mounted physical SSD ext4. Both
  synthetic source and destination were within this isolated fixture;
  this was not a cross-volume production test or a real volume-guard
  failure. Operational storage was stopped during the SSD benchmark
  and restarted afterward.
- At 14:30:15 CET, operational storage was active, no temporary
  benchmark directory remained, and the operational catalog SHA-256
  was identical to its pre-test value.
- Merge recorded at 14:31:51 CET.

This demonstrates deterministic process-crash behavior at the tested
boundaries, not abrupt physical SSD removal during I/O or electrical
power loss. Incomplete staging intentionally remains REVIEW rather than
being blindly removed or recopied; an operator-review/safe-retry
policy is still needed for unattended operation. Source retention
and long-duration endurance remain open.

## Read-only source retention simulation

Validated on Noctua on 2027-01-01. Implementation merged to main
in b7b31f0. The simulator is an independent command-line diagnostic,
not part of the production storage service. It never writes to the
catalog, changes protection flags, or deletes files.

- Pure retention policy: below 20% unprivileged source-available
  capacity triggers planning toward 30%; minimum age is seven days
  since durable archive completion. Oldest durable completion first,
  with deterministic tie breaking. These are configurable policy
  values; the diagnostic currently uses defaults.
- Fail-closed conditions include unregistered/protected recordings,
  missing qualification, absent durable archive evidence, no verified
  independent remote copy, unknown/future archive dates and read-only
  source volume. Estimating logical file size is not a guarantee of
  reclaimed filesystem blocks.
- The diagnostic opens both databases in read-only/query-only mode,
  assesses current source snapshots and ingestion qualification, and
  compares the active archive snapshot to catalog cleanup evidence
  under a verified volume identity. It does not recompute SHA-256.
- Remote-copy evidence is deliberately always false until the remote
  retrieval and independent copy confirmation mechanism is implemented.
  No effective-retention or deletion authorization exists.

Operational invocation from repository root:

```bash
PYTHONPATH=src python -m wildlife_station.storage.retention_preview_cli \
  --catalog /var/lib/shadefeed-storage/catalog.db \
  --ingestion-db /var/lib/shadefeed-ingestion/ingestion.db \
  --incoming-root /srv/shadefeed/umbra/incoming \
  --archive-mount /mnt/shadefeed-archive
```

Observed results:

- Archive volume READY; 169 originals assessed, zero unassessable.
- 166 QUALIFIED, 3 UNCERTAIN.
- 166 durable archive snapshots matched; all 166 catalogued recordings
  protected, three uncatalogued originals treated as protected.
- Incoming available 87.48%; capacity pressure false.
- Zero selected, zero estimated release bytes, zero deletions.
- All 169 blocked by protection, no pressure and missing independent
  remote copy; 166 additionally below minimum age.
- Fifteen policy tests and nine catalog-preview tests passed.
  Full regression: 1866 tests reported passed on Noctua.
- At 14:48:41 CET, service active, 169 originals retained, and
  operational catalog SHA-256 unchanged.
- Merge recorded at 14:49:57 CET.

The preview is advisory only. Future deletion would require a
separate durable authorization, current cryptographic revalidation,
explicit protection policy, independently verified remote-copy
evidence, trustworthy time, and safe transactional source-location
retirement. Partial-copy handling, physical interruption and endurance
remain pending.

## Verified recovery of interrupted partial archive staging

Validated and deployed on Noctua on 2027-01-01. Implementation
merged to main in 6a7e242 (15:09:59 CET). This supersedes the
initial blanket REVIEW decision for incomplete staging when the
new conservative recovery prerequisites are established.

- A PLANNED operation with an eligible, single-link partial staging
  file, no final archive and no conflicting proof can be assessed
  as VERIFY_PARTIAL_STAGING. Recovery rechecks the verified volume,
  source qualification and identity, exclusive directory control,
  file identity and snapshot, current link count and absence of a
  final archive.
- Verify the source SHA-256 and exact saved prefix before appending.
  Continue in the same partial inode using append-only writes;
  never truncate or overwrite saved bytes. Revalidate identities,
  fsync and verify the full staged SHA-256 before recording STAGED.
- Incorrect prefixes, excessive sizes, unsafe links, changed source
  evidence, conflicting journal or publication evidence remain
  blocked. Existing REVIEW decisions are not automatically reset.
- Thirteen primitive tests, seven additional integration,
  reconciliation and process-interruption tests (20 additional
  tests in total); 936 archive tests and 1886 full regression
  tests reported passed on Noctua.
- Eighteen tests also passed with isolated fixtures on real SSD ext4
  (13 primitive and 5 process-interruption tests). Synthetic
  fixture volume/source checks are simulated.

### Physical cross-volume acceptance benchmark

A separate benchmark used a real 44,489,612-byte original on the
microSD incoming volume, the real verified SSD archive volume,
and a separate temporary catalog. The child was killed with
SIGKILL after 524,288 bytes of staging. The interrupted copy
was resumed after exact prefix verification; the original partial
inode was preserved. The final archive SHA-256 matched the source,
the original recording remained unchanged, durable cleanup and
idempotent retry succeeded, and SQLite integrity and foreign-key
checks passed. Benchmark artifacts were removed. Total duration:
2.666 seconds.

The operational catalog SHA-256 remained unchanged. After merge and
service restart, at 15:12:28 CET, the production service was active,
five successive journal entries showed IDLE with no eligible work,
the catalog SHA-256 remained unchanged, and all 169 original
videos were still present.

This validates process interruption and safe partial recovery, not
a physical SSD disconnect during I/O or electrical power loss.
Operator review of contradictory or previously suspended evidence,
physical interruption and endurance acceptance remain open. No
source deletion or remote-copy proof was introduced.
