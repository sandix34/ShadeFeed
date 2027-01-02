# Automated tests

Run from the repository root with Python 3:

```bash
PYTHONPATH="$PWD/src:$PWD" python3 -m unittest discover -s tests -v
```

No pytest installation, FFmpeg binary, camera, network access or real credentials
are required. The tests use the standard-library unittest runner and mocks.
Each test supplies an isolated fictitious RTSP_URL, or explicitly removes it.

Twelve camera monitor test methods cover configured host and port, network success/refusal/timeout, decoded video frames,
FFmpeg failure, absent/zero/malformed frame counts, subprocess timeout, missing
FFmpeg, missing URL, explicit startup failure, and transition-only logging.
The success test also checks video selection, timeout and suppression of stderr.

These tests validate application logic, not real FFmpeg or camera behavior.
See [deployment and hardware validation](../docs/camera-monitor-systemd.md).
The original six pytest-style tests were replaced after the 7 November audit
found two failures and a false-positive timeout test when RTSP_URL was absent.
Never use real secrets or wildlife coordinates in fixtures.

## Ingestion V1 test inventory — 23 December 2026 (feature/ingestion-v1)

| Test module | Test methods |
| --- | ---: |
| test_camera_monitor.py | 11 |
| test_log_parser.py | 16 |
| test_sqlite_store.py | 24 |
| test_log_reader.py | 6 |
| test_log_reader_integration.py | 13 |
| test_log_source_integration.py | 7 |
| test_log_scanner.py | 8 |
| test_log_runner.py | 9 |
| test_ingestion_cli.py | 15 |
| test_ingestion_crash_recovery.py | 1 |
| test_transfer_manager.py | 15 |
| test_transfer_store.py | 32 |
| test_file_resolver.py | 14 |
| test_file_snapshot.py | 11 |
| test_file_size_check.py | 8 |
| test_media_probe.py | 20 |
| test_media_decode.py | 16 |
| test_qualification_policy.py | 14 |
| test_qualification_runner.py | 16 |
| test_qualification_store.py | 16 |
| test_qualification_cache.py | 19 |
| test_file_stability.py | 20 |
| test_transfer_evidence.py | 20 |
| test_qualification_engine.py | 31 |
| test_qualification_retry.py | 20 |
| test_qualification_recovery.py | 17 |
| test_log_cycle.py | 7 |
| test_ingestion_coordinator.py | 9 |
| test_qualification_worker.py | 10 |
| test_concurrent_coordinator.py | 9 |
| test_concurrent_cli.py | 8 |
| **Total** | **442** |

Tests use synthetic or temporary inputs; no real camera data or credentials required. Linux-only subprocess SIGKILL and running-CLI rotation tests use private temporary directories and are skipped on unsupported platforms. Coverage includes complete/partial lines, byte offsets, UTF-8 and size bounds, idempotent and persistent replay, truncation and anchor mismatch, source identity and late writes, error isolation, idle SQL updates, periodic execution, CLI parameters, and transactional crash rollback. Additional coverage includes conservative correlation and retry/ambiguity handling, persistent transfer cursor, injected rollback and disk reopen, monotonic observation/reset and late outcomes, backlog/source eligibility, CLI opt-in and live synthetic expiry followed by late success, logical path validation and MP4 candidate filter. New coverage: read-only file identity, byte agreement, bounded metadata/decode wrappers, native timing options, decision policy, qualification result persistence, contextual cache invalidation, monotonic stability, evidence resolution and bounded engine integration with simulated external media results. Additional extension coverage: persistent retry limits, monotonic cooldown/restart, unchanged REVIEW holds, explicit offline recovery, separate cache, unchanged FTP evidence and mode isolation with bounded decoding. Operator reported 442 passing tests on Noctua; independent reviewer rerun against copied repository Python sources on Linux/Python 3.12.16 also passed all 442 in 5.884 s. Manual real-log bench measurements are separate: [ingestion V1 evidence](../docs/ingestion-v1.md). New coordination coverage includes bounded log readiness, qualification gating, worker lifecycle/report delivery, concurrent coordinator and CLI. Real live acquisition and service boot/recovery are separately documented manual bench observations; no physical power-cut, field endurance or full decode of every stock video implied.

## Storage V1 test inventory — 28 December 2026

| Test module | Test methods |
| --- | ---: |
| test_recording_inventory.py | 15 |
| test_content_identity.py | 17 |
| test_catalog_store.py | 23 |
| test_catalog_registration.py | 26 |
| test_qualification_reader.py | 26 |
| test_catalog_migration.py | 17 |
| test_qualification_link_store.py | 26 |
| test_disk_capacity.py | 25 |
| test_mount_info.py | 22 |
| test_block_device.py | 21 |
| test_volume_guard.py | 28 |
| test_volume_access.py | 26 |
| test_verified_copy.py | 24 |
| test_archive_publication.py | 27 |
| test_archive_schema.py | 25 |
| test_archive_journal.py | 23 |
| test_archive_transitions.py | 28 |
| test_archive_evidence.py | 32 |
| test_archive_reconciliation.py | 35 |
| test_archive_assessment.py | 24 |
| test_archive_durability.py | 25 |
| test_archive_recovery.py | 28 |
| test_archive_source_selection.py | 15 |
| test_multi_volume_schema.py | 20 |
| test_archive_location_store.py | 29 |
| test_archive_eligibility.py | 28 |
| test_ingestion_source_identity.py | 24 |
| test_ingestion_source_config.py | 32 |
| test_ingestion_readiness.py | 30 |
| test_archive_source_gate.py | 28 |
| Storage V1 subtotal | 749 |
| Ingestion V1 baseline | 442 |
| **Total** | **1191** |

Operator confirmed all 1191 tests passed on Noctua.
Real-stock inventory and SHA-256 measurements are documented
in [Storage V1](../docs/storage-v1.md).

### Storage catalog tests

`test_catalog_store.py` contains 23 unit tests covering schema
initialization, persistence, referential integrity, content
identity constraints, recording protection and location history.

Tests use in-memory or temporary SQLite databases and do not
modify the operational ingestion database.

### Storage registration tests

`test_catalog_registration.py` contains 26 unit tests covering
idempotent registration, conflict detection, transactional rollback,
location history, persistence and concurrent registration.

### Storage qualification reader tests

`test_qualification_reader.py` contains 26 unit tests covering
read-only database access, latest-record selection, physical
identity matching and conservative qualification assessment.

Full regression suite: 549 tests passed on Noctua on 2026-12-28.

### Catalog migration tests

`test_catalog_migration.py` contains 17 unit tests covering
version 1 to version 2 migration, transactional rollback,
existing record preservation and qualification link constraints.

Full regression suite: 566 tests passed on Noctua.

### Qualification linkage tests

`test_qualification_link_store.py` contains 26 unit tests covering
idempotent linkage, physical snapshot and path matching,
conflict detection, transaction rollback, historical locations
and concurrent registration.

Full regression suite: 592 tests passed on Noctua.

### Filesystem capacity tests

`test_disk_capacity.py` contains 25 unit tests covering
capacity calculations, configurable threshold boundaries,
read-only filesystems, unavailable directories, permission
errors, directory identity changes and descriptor cleanup.

Full regression suite: 617 tests passed on Noctua.

### Mount information tests

`test_mount_info.py` contains 22 unit tests covering Linux
mountinfo parsing, escaped paths, access modes, malformed
records, exact mount lookup and ambiguous mounts.

Full regression suite: 639 tests passed on Noctua.

### Block device identification tests

`test_block_device.py` contains 21 unit tests covering
partition topology, parent disk identity, filesystem UUID
resolution, missing devices, invalid symbolic links and
identity changes during inspection.

Full regression suite: 660 tests passed on Noctua.

### Volume guard tests

`test_volume_guard.py` contains 28 unit tests covering
mount verification, UUID identity, system disk rejection,
capacity states, read-only volumes and identity changes
during inspection.

Full regression suite: 688 tests passed on Noctua.

### Protected volume access tests

`test_volume_access.py` contains 26 unit tests covering
descriptor mount identity, capacity reservation checks,
volume revalidation, access failures and descriptor cleanup.

Full regression suite: 714 tests passed on Noctua.

### Verified copy tests

`test_verified_copy.py` contains 24 unit tests covering
bounded copying, content hash verification, exclusive file
creation, short writes, synchronization failures, source and
destination changes, volume removal and descriptor cleanup.

Full regression suite: 738 tests passed on Noctua.

### Archive publication tests

`test_archive_publication.py` contains 27 unit tests covering
exclusive publication, hard-link identity, destination
collisions, content verification, synchronization failures,
volume removal and descriptor cleanup.

Full regression suite: 765 tests passed on Noctua.

### Archive schema tests

`test_archive_schema.py` contains 25 unit tests covering
version 3 migration, rollback, destination reservation,
referential integrity and archival event constraints.

Existing migration tests were adapted to the current
catalog schema version while retaining version 1 coverage.

Full regression suite: 790 tests passed on Noctua.

### Archive operation planning tests

test_archive_journal.py contains 23 unit tests covering
transactional planning, operation identity, destination
reservation, conflict detection and persistence.

Full regression suite: 813 tests passed on Noctua.

### Archive transition tests

test_archive_transitions.py contains 28 unit tests covering
state transitions, physical evidence validation, idempotent
retries, review suspension, transaction rollback, history
preservation and database reopening.

Full regression suite: 841 tests passed on Noctua.

### Physical archive evidence tests

test_archive_evidence.py contains 32 unit tests covering
missing files, verified content, hard-link identity,
size and hash mismatches, unsafe file types, file changes,
read failures, volume removal and descriptor cleanup.

Full regression suite: 873 tests passed on Noctua.

### Archive reconciliation policy tests

test_archive_reconciliation.py contains 35 unit tests
covering interrupted operation assessment, persistent
evidence matching, hard-link identity, ambiguous states,
review suspension and conservative recovery recommendations.

Full regression suite: 908 tests passed on Noctua.

### Volume-bound archive assessment tests

test_archive_assessment.py contains 24 unit tests covering
destination UUID binding, journal and volume identity
changes, recovery recommendations, invalid catalog
connections and read-only assessment.

Full regression suite: 932 tests passed on Noctua.

### Archive recovery durability tests

test_archive_durability.py contains 25 unit tests covering
recovered staging and publication verification, file and
directory synchronization, synchronization failures,
changed evidence, volume removal and descriptor cleanup.

Full regression suite: 957 tests passed on Noctua.

### Transactional archive recovery tests

test_archive_recovery.py contains 28 unit tests covering
missing journal event recovery, idempotent retries,
source identity verification, stale decisions, synchronization
failures, transaction rollback and preservation of original
recordings.

Full regression suite: 985 tests passed on Noctua.

### Archive source selection tests

test_archive_source_selection.py contains 15 unit tests
covering explicit and implicit source selection, ambiguous
active locations, persistent operation identity,
inactive sources and destination conflicts.

Full regression suite: 1000 tests passed on Noctua.

### Multi-volume schema tests

test_multi_volume_schema.py contains 20 unit tests covering
multi-volume recording locations, index validation,
migration from all legacy schema versions, transactional
rollback and preservation of catalog data.

Existing catalog and migration tests were adapted to
schema version 4 while retaining historical coverage.

Full regression suite: 1020 tests passed on Noctua.

### Archive location registration tests

test_archive_location_store.py contains 29 unit tests
covering verified publication registration, idempotent
retries, destination conflicts, stale journal evidence,
transaction rollback, persistence and concurrent registration.

Full regression suite: 1049 tests passed on Noctua.

### Archive eligibility tests

test_archive_eligibility.py contains 28 unit tests covering
current transfer evidence, qualification matching, stale
observations, active transfers, invalid paths, unavailable
sources and read-only candidate inspection.

Full regression suite: 1077 tests passed on Noctua.


### Ingestion source identity tests

test_ingestion_source_identity.py contains 24 unit tests
covering database enrollment, filesystem and inode identity,
schema validation, historical qualification anchors,
read-only access, database replacement detection,
identity changes during access and descriptor cleanup.

Full regression suite: 1101 tests passed on Noctua.


### Persistent ingestion source configuration tests

test_ingestion_source_config.py contains 32 unit tests
covering configuration persistence, private permissions,
exclusive publication, malformed content, unsafe file types,
write and synchronization failures, concurrent writers,
configuration changes and descriptor cleanup.

Full regression suite: 1133 tests passed on Noctua.


### Operational ingestion readiness tests

test_ingestion_readiness.py contains 30 unit tests
covering physical log discovery, persistent checkpoints,
historical anchors, rotation, incomplete log lines,
transfer correlation backlog, concurrent log and database
changes, read-only access and descriptor cleanup.

Full regression suite: 1163 tests passed on Noctua.


### Archive source verification gate tests

test_archive_source_gate.py contains 28 tests covering
combined source identity, log readiness, recording
eligibility, content hashing, changing ingestion evidence,
concurrent database updates and conservative source
protection.

Full regression suite: 1191 tests passed on Noctua.

### Archive preparation tests

test_archive_preparation.py contains 29 unit tests covering
integrated catalog preparation, source and destination
identity checks, idempotent reservations, partial preparation
recovery, qualification conflicts, persistent review states
and preservation of original recordings.

Full regression suite: 1220 tests passed on Noctua.

### Recoverable archive execution tests

test_archive_execution.py contains 25 integration tests
covering incremental execution, restart recovery,
unrecorded physical copies, publication recovery,
qualification conflicts, simulated journal failures,
idempotent registration, exclusive execution locking,
capacity protection and original recording preservation.

Full regression suite: 1245 tests passed on Noctua.

### Archive queue tests

test_archive_queue.py contains 28 unit tests covering
bounded selection, operation priority, catalog completion,
review isolation, inconsistent evidence, destination
filtering, read-only access and preservation of catalog data.

Full regression suite: 1273 tests passed on Noctua.

### Archive retry policy tests

test_archive_retry_policy.py contains 30 unit tests covering
bounded exponential delays, retry eligibility, journal
progress, clock rollback, persistent review decisions
and invalid retry transitions.

### Archive retry schema tests

test_archive_retry_schema.py contains 26 tests covering
version 5 migration, schema validation, transaction rollback,
retry deadlines, attempt counters, composite foreign keys
and persistent retry state.

Historical migration tests were adapted to retain coverage
of catalog versions 1 to 4.

Full regression suite: 1329 tests passed on Noctua.

### Transactional archive retry store tests

test_archive_retry_store.py contains 30 tests covering
persistent retry decisions, idempotent outcomes, stale
observations, concurrent updates, transaction rollback,
clock changes and verified archive completion evidence.

Full regression suite: 1359 tests passed on Noctua.

### Retry-aware queue tests

The archive queue suite now includes 46 tests, including
18 additional tests for persistent retry deadlines,
deferred operation exclusion, review states, clock
rollback and bounded eligible work selection.

### Archive scheduler tests

test_archive_scheduler.py contains 25 tests covering
bounded scheduling, retry persistence, successful archive
progress, volume unavailability, cycle locking, stale
observations, clock changes and time-budget enforcement.

Full regression suite: 1402 tests passed on Noctua.

### Automatic archive discovery tests

test_archive_discovery.py contains 28 tests covering
bounded candidate selection, existing reservations,
qualification refresh, inconsistent catalog evidence,
ingestion readiness, source identity, recording changes
and read-only catalog access.

Full regression suite: 1430 tests passed on Noctua.

### Bounded archive batch preparation tests

test_archive_batch_preparation.py contains 24 tests
covering discovery integration, bounded preparation,
snapshot propagation, mixed outcomes, time budgets,
transaction cleanup and catalog integrity.

The individual preparation suite includes three
additional tests for discovered snapshot verification.

Full regression suite: 1457 tests passed on Noctua.

### Fair candidate rotation tests

The discovery suite now contains 38 tests, including
10 additional continuation cursor tests.

The batch preparation suite now contains 32 tests,
including 8 additional cursor propagation and
progress preservation tests.

Full regression suite: 1475 tests passed on Noctua.

### Archive backlog protection tests

The individual preparation suite now contains 35 tests.
The discovery suite now contains 45 tests.
The batch preparation suite now contains 41 tests.

Additional tests cover independent reservation limits,
refresh-only processing, duplicate selection rejection
and protection against invalid backlog expansion.

Full regression suite: 1494 tests passed on Noctua.

### Storage orchestration tests

test_storage_orchestrator.py contains 33 tests covering
execution priority, backlog protection, shared catalog
locking, volume availability, capacity warnings, retry
clock safety, cursor propagation and bounded cycle
execution.

Full regression suite: 1527 tests passed on Noctua.

### Persistent discovery schema tests

test_archive_discovery_schema.py contains 21 tests
covering schema initialization, historical migration,
transaction rollback, scope isolation, persistence,
validation constraints and catalog integrity.

Historical migration tests were adapted for schema
version 6 without removing previous migration coverage.

### Discovery cursor persistence tests

test_archive_discovery_store.py contains 29 tests
covering cursor creation, restoration, updates,
scope isolation, concurrent conflicts, idempotency,
read-only access, validation and transaction rollback.

### Persistent orchestration tests

The storage orchestrator suite now contains 48 tests,
including 15 additional tests for automatic cursor
restoration, progress persistence, manual mode,
shared locking and persistence failure handling.

### Archive cleanup policy tests

test_archive_cleanup_policy.py contains 27 tests
covering authorization, verified link removal,
unexpected absence, content corruption, location
identity conflicts and completed cleanup verification.

### Archive cleanup schema tests

test_archive_cleanup_schema.py contains 24 tests
covering version 7 migration, schema constraints,
referential integrity, authorization persistence,
completion evidence and transaction rollback.

Full regression suite: 1643 tests passed on Noctua.

### Archive cleanup persistence and durability

- test_archive_cleanup_store.py
- test_archive_cleanup_durability.py
- test_archive_queue.py

Full regression: 1703 tests passed on 2026-12-30.
Integration benchmark: 3.606 seconds.

### Automated archive cleanup removal

- test_archive_cleanup_removal.py: 14 tests.

Full regression: 1717 tests passed.
Real-recording integration benchmark: 3.284 seconds.

### Recoverable cleanup execution

- test_archive_cleanup_execution.py: 16 tests.

Four-cycle real-recording integration benchmark:
3.575 seconds, with catalog reopening between transitions.

### Rotating cleanup queue

14 additional queue tests.
Full regression: 1747 tests passed.
5000-operation benchmark: 0.119 seconds median selection.

### Cleanup cursor persistence

test_archive_cleanup_cursor_store.py: 22 tests.
Full regression: 1781 tests passed.
Four-process persistence benchmark: 0.628 seconds.

### Bounded cleanup scheduler

test_archive_cleanup_scheduler.py: 21 tests.
Full regression: 1802 tests passed.
Real-recording integration benchmark: 6.968 seconds.

### Integrated archive cleanup orchestration

Validated on 2026-12-31.

- Archive execution suite: 27 tests.
- Storage orchestrator suite: 56 tests.
- Full regression: 1812 tests reported passed on Noctua.
- Integration covers shared locking, phase order, time
  budgets, volume identity, failure propagation, catalog
  reopening, cleanup cursor restoration and idempotence.
- Two real 4K HEVC recording copies passed the integrated
  archive and cleanup benchmark.

Physical SSD and operational service validation remain pending.

### Persistent Storage V1 service tests

Validated on 2026-12-31.

- Storage service supervision: 13 tests.
- Protected service CLI: 13 tests.
- Full regression: 1838 tests reported passed on Noctua.
- Real-process missing-volume and SIGTERM benchmark passed.
- Systemd deployment and physical SSD testing remain pending.

### Physical SSD acceptance

Validated on 2026-12-31.

- Real UUID and mount identity checks passed.
- Real missing-volume and wrong-device protection passed.
- SMART short self-test passed.
- Direct sequential fio benchmark passed without I/O errors.
- First physical archive and cleanup benchmark passed.
- Five operational archive/original pairs independently
  SHA-256 verified.

Systemd deployment and endurance validation remain pending.

### Operational Storage V1 systemd acceptance

Validated on 2026-12-31.

- Full merged regression: 1838 tests reported passed on Noctua.
- Unit verification, real service startup and bounded cycles passed.
- Graceful SIGTERM stop after seven cycles: exit status 0;
  operational catalog integrity OK, zero review items, 169 original
  recordings preserved.
- Restart resumed archive and cleanup work.
- Automatic boot with physical SSD mounted and all four services active;
  storage NRestarts=0 and repeated FINISHED cycles observed.

Full backlog convergence and post-boot catalog integrity were not
measured at this checkpoint. Controlled interruption, source retention,
physical power-loss and long-duration endurance tests remain pending.

### Full physical archive audit and qualification gate

Validated on 2027-01-01.

- Restart with SSD present; all four services active.
- Full eligible backlog automatically converged to IDLE.
- Independent read-only physical audit: 166/166 original/archive pairs
  matched catalog SHA-256 and size; 169 originals preserved.
- All 166 durable cleanups complete.
- Unexpected archive entries: zero (excluding ext4 lost+found).
- SQLite integrity OK; foreign key violations: zero.
- Audit duration: 131.75 seconds.
- Current-snapshot qualification: 166 QUALIFIED, 3 UNCERTAIN.
  Two UNKNOWN and one FAILED transfer all decoded successfully but
  remained excluded from automatic archival.

Controlled interruption, source retention, physical power-loss and
long-duration endurance tests still pending.

### Physical SSD hotplug and mount-bound lifecycle

Validated on 2027-01-01 on systemd 257.13.

- Original configuration safely refused missing and ambiguous mount
  evidence; no archive work, catalog or source-binding changes.
- Diagnosed stacked mount entries after a host remount while the
  previously isolated service was still running.
- Verified mount device binding, storage mount binding, generated unit
  dependencies and UUID-specific udev rule syntax.
- Stopping the mount automatically stopped idle storage cleanly.
- With SSD physically absent, the other three services were active,
  storage inactive, and the unmounted directory root:root 0555.
- Physical reconnect alone remounted the SSD, started Storage V1
  automatically and returned to IDLE; NRestarts=0.
- Final service mountinfo: one expected SSD mount.
- Pre/post SHA-256 of operational catalog and source binding identical.

See [hotplug deployment](../docs/storage-hotplug.md). Abrupt interruption
during archive I/O, boot regression with the revised configuration,
source retention, physical power-loss and endurance remain pending.

### Revised mount-bound lifecycle boot regression

Validated on 2027-01-01.

- Boot with SSD present: intended mount, all four services active,
  storage IDLE.
- Controlled unmount and stop before physical removal: success.
- Boot with SSD absent: SSH accessible; FTPS, camera monitor and
  ingestion active, storage inactive with expected dependency failure.
- Attach SSD after absent boot without manual mount or start:
  intended mount and storage active, NRestarts=0, repeated IDLE.
- Catalog/source-binding SHA-256 unchanged at 14:22:05 CET.

Abrupt active-operation interruption, physical power-loss, source
retention and endurance remain open.

### Archive process interruption tests

Validated on 2027-01-01. New suite:
`test_archive_process_interruption.py` (4 tests).

- Real child-process SIGKILL at four deterministic checkpoints:
  partial copy, completed staging before journal, completed
  publication before journal, and unlink during cleanup transaction.
- Partial copy rejected for REVIEW with preserved original and
  partial data; complete staging/publication recovered; cleanup
  completed on retry and cleaned archive confirmed idempotently.
- Original identity, SQLite integrity and foreign keys checked.
- All four passed on isolated synthetic fixtures and repeated
  successfully with fixture TMPDIR on real SSD ext4.
- Fixture volume/source eligibility checks are simulated; no physical
  power cut or cross-volume production write was performed.
- Full regression: 1842 tests reported passed on Noctua.
- Operational catalog SHA-256 unchanged, no benchmark directory
  residual, operational service active afterward.
- Tests merged into main (8694518).

Physical disconnect/power-loss during I/O, source retention,
partial-copy review handling and endurance remain open.

### Read-only retention simulation

Validated on 2027-01-01. New suites:

- `test_retention_policy.py` — 15 tests.
- `test_retention_preview_cli.py` — 9 tests.
- Full regression: 1866 tests reported passed on Noctua.

Policy tests cover capacity boundary, target estimates, age, protection,
missing qualification/local/remote evidence, deterministic ordering,
invalid inputs and read-only volume. Catalog preview tests verify
read-only access, noncreation of missing catalog, complete archive
snapshot acceptance, planned or changed source/destination rejection,
unavailable volume rejection and timestamp parsing.

Operational preview: 169 assessed, zero skipped; 166 QUALIFIED,
3 UNCERTAIN, 166 archive snapshots matched, 87.48% source capacity
available, no pressure, zero selections and zero deletions.
All originals and the operational catalog SHA-256 were preserved;
storage remained active. No actual deletion or remote-copy proof
implementation exists. The preview does not rehash archive files and
is not part of production orchestration.

### Verified partial archive recovery

Validated and deployed on 2027-01-01 (main merge 6a7e242).

- `test_archive_partial_copy.py` — 13 primitive tests.
- `test_archive_execution.py`, `test_archive_reconciliation.py`,
  `test_archive_process_interruption.py` — 7 additional tests
  across integration, reconciliation and process interruption.
- Archive suite: 936 tests; full regression: 1886 tests reported
  passed on Noctua.
- Eighteen isolated tests passed on physical SSD ext4 (13 primitive,
  5 process-interruption tests; synthetic fixture volume/source
  checks are simulated).

Recovery verifies exact partial prefix, source SHA-256, file
identity and safe publication prerequisites before append-only
continuation. Unsafe evidence remains blocked. Tests include
interruption during resumed staging, original/partial preservation
and archive verification.

A separate real cross-volume benchmark used a 44,489,612-byte
incoming original and verified physical SSD with an isolated
catalog. SIGKILL at 524,288 staged bytes; successful recovery in
the same partial inode, full SHA-256 match, original unchanged,
durable cleanup, idempotence, SQLite integrity and foreign-key
checks passed. Artifacts removed. Total: 2.666 s.

Production restart checked at 15:12:28 CET: active service with
repeated IDLE cycles, unchanged operational catalog SHA-256 and
169 originals retained. Physical interruption during I/O,
electrical power loss and endurance have not been tested here.
