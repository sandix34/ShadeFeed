# ShadeFeed — Work Log

Track operator work sessions separately from technical decisions and unattended recording time. Record confirmed durations and clearly labeled conversation-based reconstructions separately; unknown historical durations are excluded from the cumulative total.

## Session register

| Date | Start (local) | End (local) | Duration | Focus |
| --- | --- | --- | --- | --- |
| 2026-12-09 | Unknown | Unknown | Not recorded | FTPS revalidation after router replacement |
| 2026-12-11 | 15:35 | 16:23 | 48 min | File segmentation and interrupted-transfer investigation |
| 2026-12-11 | Not recorded | Not recorded | 30 min planned; actual unconfirmed | FTPS outcome qualification and permissions |
| 2026-12-13 | 13:36:25 | 15:49:37 | 2 h 13 min 12 s (reconstructed) | Log rotation investigation, ingestion architecture and initial parser |
| 2026-12-13 | 15:56:40 | 17:17:14 | 1 h 20 min 34 s (reconstructed) | Parser numeric hardening and persistent SQLite store |
| 2026-12-20 | 13:15:08 | 15:28:38 | 2 h 13 min 30 s (reconstructed) | Log reader, scanner, runner, CLI and recovery tests |
| 2026-12-20 | 15:39:17 | 17:21:20 (last retrieved timestamp) | at least 1 h 42 min 03 s (reconstructed) | Transfer correlation, persistent state, expiry, integrated runner, file path resolver |
| 2026-12-22 | 16:08:50 | 18:51:36 | 2 h 42 min 46 s (elapsed) | Media qualification engine, persistent retry/review limits and offline recovery |
| 2026-12-23 | 12:48:59 | 14:47:55 | 1 h 58 min 56 s (elapsed technical checkpoint) | Concurrent ingestion, live FTP, systemd recovery, offline recovery and active-decode interruption |
| 2026-12-27 | 16:53:01 | 17:47:19 | 54 min 18 s (elapsed technical checkpoint) | Storage inventory, SHA-256, persistent catalog and registration |
| 2026-12-28 | 15:35:20 | 16:09:20 | 34 min (elapsed technical checkpoint) | Qualification reader, catalog migration and linkage |
| 2026-12-28 | 16:13:39 | 16:44:16 | at least 30 min 37 s (technical checkpoint) | Capacity, mount inspection, UUID identification and volume guard |
| 2026-12-28 | 16:49:30 | 17:42:51 | 53 min 21 s (elapsed technical checkpoint) | Protected archival writes, schema V3 and archive journal |
| 2026-12-28 | 17:42:51 | 18:26:07 | 43 min 16 s (elapsed technical checkpoint) | Archive reconciliation and transactional recovery |
| 2026-12-28 | 18:26:07 | 19:02:07 | 36 min (elapsed technical checkpoint) | Multi-volume catalog, archive location registration and candidate eligibility |
| 2026-12-28 | 19:02:07 | 19:32:41 | 30 min 34 s (elapsed technical checkpoint) | Ingestion source identity and persistent configuration |
| 2026-12-28 | 19:32:41 | 19:43:39 | 10 min 58 s (elapsed technical checkpoint) | Operational ingestion readiness |
| 2026-12-29 | 16:28:48 | 17:08:30 | 39 min 42 s (elapsed technical checkpoint) | Archive source verification, preparation and execution |

**Cumulative recorded work time:** 48 min confirmed + 3 h 33 min 46 s previously reconstructed + at least 3 h 55 min 33 s reconstructed on 20 December = at least 8 h 17 min 19 s before 22 December; plus 2 h 42 min 46 s elapsed on 22 December = 11 h 00 min 05 s through 22 December; plus 1 h 58 min 56 s elapsed on 23 December = 12 h 59 min 01 s through 23 December; plus 54 min 18 s on 27 December = 13 h 53 min 19 s through 27 December; plus 34 min on 28 December = 14 h 27 min 19 s through the first 28 December session; plus at least 30 min 37 s in the second session = 14 h 57 min 56 s through the second session; plus 53 min 21 s in the third session = 15 h 51 min 17 s through the third session; plus 43 min 16 s in the fourth session = 16 h 34 min 33 s through the fourth session; plus 36 min in the fifth session = 17 h 10 min 33 s; plus 30 min 34 s in the sixth session = 17 h 41 min 07 s through the sixth session; plus 10 min 58 s in the seventh session = 17 h 52 min 05 s through 28 December; plus 39 min 42 s on 29 December = 18 h 31 min 47 s; plus 1 h 03 min 43 s reconstructed on 29 December = 19 h 35 min 30 s; plus 34 min 55 s in the first 30 December session = 20 h 10 min 25 s; plus 2 h 00 min 20 s in the second session = **22 h 10 min 45 s** combined recorded/reconstructed session time. This is not the total time invested since project inception.

Reconstructed times use conversation message timestamps in Europe/Paris, not a stopwatch. On 13 December the explicit snack-break request and resumption bound a 7 min 03 s pause, excluded from the total; the final push confirmation bounds the end. Other idle intervals are not measured. On 20 December, retrieved conversation timestamps bound the first block at 13:15:08–15:28:38 CET and the second block from 15:39:17 CET to at least 17:21:20 CET (last retrieved assistant message before the operator confirmed the final pushes and ended the session). The explicit 10 min 39 s break is excluded; other idle intervals were not measured. The final confirmation time was not available precisely, so the second block and cumulative total are lower-bound conversation reconstructions, not stopwatch measurements. The earlier approximately 15:29 estimate is superseded by the retrieved pause timestamp.

## 2026-12-11 — Acquisition and transfer behavior

Session start confirmed by the operator; end based on the last reported test time (Europe/Paris).

- Observed Linux inotify CREATE and CLOSE_WRITE events during native FTPS delivery.
- Compared camera file-size settings of 100 MB and 50 MB. Observed sample durations of 126.016 s and 64.000 s respectively.
- Tested a connection interruption and subsequent file creation. The affected file measured 36,562,343 bytes and 46.016 s; ffprobe read its metadata and the video-only FFmpeg decode check returned exit code 0.
- Practiced filesystem event monitoring, metadata inspection and video decode validation.

**Limitations:** A decodable file does not establish complete event coverage or successful FTPS delivery. CLOSE_WRITE alone is insufficient to establish transfer success, and no CLOSE_WRITE for the affected file was visible in the captured interruption trace. Audio and recovery completeness remain unqualified.

**Next:** Design completed-transfer detection, reconciliation of stale files, integrity checks and metadata indexing while preserving original files.

Related: [Technical decision log](decision-log.md), [9 December revalidation](umbra-ftps-revalidation-2026-12-09.md).

## 2026-12-11 — Second session: ingestion preparation

Planned duration: 30 minutes; actual start/end and duration not confirmed. Excluded from confirmed cumulative total pending confirmation.

- Identified OK UPLOAD and FAIL UPLOAD in vsftpd logs and observed live outcome reporting.
- Compared logged and on-disk byte counts for both reference samples.
- Consulted installed timeout documentation; exact failure delay remains unexplained.
- Diagnosed Linux path permissions and verified unprivileged reference-video access after group membership adjustment.
- Confirmed archived log read access is denied; defer rotation and dedicated service permissions to ingestion design.
- Practiced grep, tail, stat, man, id, namei, usermod, newgrp and read-access tests.

Next: implement and test the ingestion state model, log parsing and reconciliation. See [transfer validation](umbra-transfer-validation-2026-12-11.md).

## 2026-12-13 — Ingestion architecture and initial parser

Conversation timestamp reconstruction: 13:36:25–15:49:37 local, 2 h 13 min 12 s; not stopwatch-confirmed.

- Inspected logrotate configuration, timer, service journal, archive permissions and inode changes. Observed a transfer spanning the rotation service execution and late writes to the archived log; exact rename instant was not independently timestamped.
- Approved lightweight ingestion architecture. Created feature/ingestion-v1 and implemented native vsftpd parser with standard-library regex and unittest.
- Practiced Git branches, staging, commits, push, Python virtual environments, dictionaries, regex, functions, indentation, manual negative tests and automated regression tests.
- Reproduced malformed speed conversion failure and verified correction. Operator reported 26 passing tests (15 parser, 11 monitor); 23-test run captured in 0.009 s.
- Scanned 513 current-log lines without observed exception; marker audit of current and .1 logs reported zero missed STOR/OK UPLOAD/FAIL UPLOAD candidates. This is not a completeness or correlation guarantee.
- Published parser code and tests on feature/ingestion-v1; reviewed remotely. No independent test rerun. Main remains outside this development checkpoint.

Next: finalize bounded parser error handling, define durable SQLite event/checkpoint schema and test replay and transactional recovery. See [ingestion design and evidence](ingestion-v1.md).

## 2026-12-13 — Parser hardening and persistent SQLite store

Conversation timestamp reconstruction: 15:56:40–17:17:14 local, 1 h 20 min 34 s; not stopwatch-confirmed.

- Hardened PID and byte-count conversion, SQLite signed integer limits and finite speed validation; added eight numeric subcases to regression tests.
- Implemented SQLite connection, three-table schema, source registration, monotonic checkpoints and atomic event/checkpoint persistence. Added replay, conflict, gap, overlap and UTF-8 byte-length checks; retained unparsed lines.
- Practiced SQL, primary and foreign keys, UPSERT, parameterized queries, byte offsets, transactions, rollback and temporary databases.
- Operator confirmed 51 passing tests (11 monitor, 16 parser, 24 SQLite) and clean staged diff check; pushed parser and SQLite commits 2da3430 and 11afa2a. SQLite source and tests independently inspected remotely, not rerun by reviewer.
- Next: Log Reader integration, rotation and restart handling, sensitive log review, least-privilege access and later transfer correlation. No actual power-cut test or production ingestion validation yet.

## 2026-12-20 — Incremental reader, scanner, runner and recovery (first block)

- Implemented binary complete-line reader with provisional 64 KiB maximum, strict UTF-8, atomic SQLite persistence, size/anchor consistency checks, open-descriptor identity, archive discovery, per-source error isolation, periodic runner, transition-based reporting and CLI with SIGINT/SIGTERM. No new external Python dependencies.
- Practiced BytesIO, yield, byte offsets vs characters, boundary values, unittest fixtures/mocks, temporary files, subprocesses and signals, fstat, logrotate, SQL aggregation, integrity checks, replay and measured optimization.
- Natural log rotation observed at logrotate service execution time 13:54:42 CET. Inode 1699 moved to .1; fresh active inode 732. Older .3 inaccessible; no permission changes.
- Real memory scan: 3,856 lines recorded, zero new on repeat; 141 OK UPLOAD, one FAIL UPLOAD, 143 STOR, 1,570 FTP_RESPONSE, 2,001 UNPARSED. Live three-minute polling: 81 new lines, including three STOR and three OK UPLOAD. Counts are not paired transfers.
- Persisted 4,018 real rows in 0.390 s in a temporary 811,008-byte database. After closing and reopening with a new PID, 23 new rows in 0.006 s, quick_check ok. Idle SQL row changes measured 3 before optimization and 0 after; added regression test. These are not physical writes.
- Manual CLI SIGINT: 28 cycles/~140 s/50 new lines; SIGTERM: 3 cycles/~15 s/4 new lines; both exit 0. SIGKILL exit 137, then integrity_check ok, foreign_key_check empty, 4,126 unchanged rows and zero duplicate positions.
- Targeted SIGKILL between event insertion and checkpoint update passed with synthetic data; rollback and replay restored exactly two expected lines. Actual CLI process with synthetic rename/new active log and write through old descriptor passed.
- Operator reported 102 passing tests (51 new); 101-test run in 0.818 s captured before final test. Code verified on GitHub through a4ff8db on feature/ingestion-v1; reviewer did not independently rerun. Main unchanged. Private real-log test database remains outside Git; cleanup pending on Noctua.

**Next:** Agree Transfer Manager design; explicitly handle retries, ambiguity, evidence gaps, file/media validation, source generations, raw-log sensitivity, retention, permissions, live-service rotation, physical power loss and endurance. See [detailed ingestion evidence](ingestion-v1.md). No ingestion systemd installation or field deployment yet.

## 2026-12-20 — Transfer tracking and integrated monitoring (second block)

- Implemented conservative batch correlation, persistent transfer attempts, unmatched outcomes and candidate links, transactional event-ID cursor, monotonic expiry, integrated CLI and logical file-path resolver; no new dependencies. Practiced relational modeling, constraints, indexes, batch processing, read-only SQLite inspection, statistics, dependency injection, simulated clocks, real subprocess testing and path handling.
- Initial real-log correlation: 153 STOR attempts, 152 terminal outcomes matched (151 OK, 1 FAIL), one unresolved STOR, no unmatched outcomes. Persistent processor matched prototype results exactly: 4,126 events in 0.139 s; 864,256-byte DB, idle replay and SQL row changes both zero. After reopening, new batches of 50 and 4 rows advanced cursor to 4,180; 155 attempts, 153 SUCCESS, one FAILED and one IN_PROGRESS before expiry. No foreign-key violations or duplicate replay observed.
- Historical unresolved event 670: 19,104,570-byte MP4 present; FFprobe reported 24 s, two streams, score 100; video-only FFmpeg -xerror decode exit 0, real 13.499 s, user 23.824 s, sys 0.129 s. Completeness and FTPS success not established.
- Investigated 159,505 s apparent outlier among 153 successful transfers (median 59 s, next highest 129 s). Filename date 13 December while STOR dated 11 December; adjacent events show discontinuity. Operator confirmed disconnect/reconnect across days. On 20 December current boot showed stale 13 December clock, NTP synchronization at monotonic 34.49 s to 20 December 13:08:36 CET. Historical cause strongly supported, not directly confirmed from historical system journal. Chose monotonic observation with provisional 600 s timeout and renewed grace after restart.
- 149 tests passed after resolving a regression in the STOR/UPLOAD branch. On a read-only real DB copy with simulated clock, event 670 expired once at 600 s, not 599 s; original unchanged. Integrated monitoring real 17:07:39–17:18:39 CET, 132 cycles, expiry at 17:17:39, exit 0, archive .3 permission warning isolated; no new log lines reported during this specific run. Reopened DB verified 153 SUCCESS, one FAILED, one UNKNOWN (event 670), integrity_check ok, foreign_key_check empty.
- Receiving directory inventory: 167 regular readable entries, 164 MP4 and 3 TXT, 8.235 GiB total; no subdirectories or symlinks observed at snapshot. Logical path resolver tests passed, no automatic physical file/media qualification yet.
- Operator reported 171 passing unittest methods (69 additional since first block; 120 since 51-test previous session checkpoint). Final code push verified at c12bbbe on feature/ingestion-v1. No independent rerun by reviewer. Private temporary test DB remains outside Git; clean up only after further experiments or before deployment. No credentials or raw logs committed.

**Next:** Physical file snapshots with identity and type checks, independent size agreement, closure/stability, retry/overwrite reconciliation and FFprobe/FFmpeg automation; persistent recording index and transition audit, source generations, cross-rotation correlation, permissions, retention, actual power-loss/endurance and systemd remain open. See [ingestion evidence](ingestion-v1.md).


## 2026-12-22 — Media qualification engine, 18:15:15 checkpoint

Operator supplied Noctua terminal timestamps 16:08:50 and 18:15:15 CET; elapsed session time 2 h 06 min 25 s, including test waits and any unmeasured pauses. This is a checkpoint, not a separately measured active-work stopwatch or unattended recording duration.

- Implemented 11 modules: physical file snapshots, transfer byte-count checks, FFprobe, selective FFmpeg decoding, qualification policy and runner, SQLite qualification history, conservative cache, monotonic file stability, transfer evidence index and bounded qualification engine. Standard-library Python; installed FFmpeg/FFprobe 7.1.5 used for bench media checks.
- Operator reported 349 passing unittest methods (178 additional since 171-test checkpoint); clean working tree and branch synchronized at 18:15:15. Engine source verified remotely; reviewer did not independently rerun tests on Noctua.
- Fresh temporary test database reconstructed 4,180 accessible log events and 155 transfer attempts (153 SUCCESS including one non-video, 1 FAILED, 1 IN_PROGRESS); archived .3 remained inaccessible. Stock: 164 MP4 and 3 TXT, approximately 8.235 GiB video, no empty videos. All 164 MP4 metadata inspections OK, HEVC 3840x2160/AAC, total duration 197.63 min; probe sweep 23.804 s (median 0.141 s). Metadata success is not a full decode guarantee.
- Investigated false null-muxer timestamp errors in two clips; native timestamp preservation corrected the checks. The samples had no missing DTS/PTS or duplicate/decreasing DTS and no duplicate PTS in input packet inspection. Selective real decoding and SQLite history verified; four qualifications persisted in 54.386 s. Cache lookup on four samples: 2 hits, 2 misses, 0 SQL row changes, 0.009313 s.
- Real stability sweep: 164 files stable after 15.037 s, no errors, scan durations approximately 7–11 ms; staged temporary-file growth reset the stability timer, stable after 15.001 s unchanged. Transfer evidence index: 155 paths, 0.026084 s; full 164-file lookup and size inspection 0.039491 s, 152 SUCCESS/MATCH, 1 FAILED/MATCH, 1 IN_PROGRESS/UNKNOWN, 10 NO_LOG/UNKNOWN, zero row changes.
- Five-cycle engine bench added eight records; then 40-cycle stock catch-up added 143 records in 211.711 s. History: 155 records (152 METADATA_OK, 2 DECODE_OK, 1 WAIT), not 155 unique qualified videos; cache reused 153 videos (152 metadata, 1 confirmed failed-transfer decode). Idle cycle 0.046 s, 0 new qualifications or row changes. New process after 15-second observation: 153 cache hits, zero new qualifications/row changes, 0.044764 s. Integrity check OK and foreign_key_check empty. Original videos retained; temporary database not committed.

**Next:** Persist retry/review scheduling and define manual/automatic recovery for 10 videos without accessible log evidence and one unresolved transfer (one NO_LOG video has prior sample decode evidence). Integrate qualification with fresh log scanning, prevent long decoding from blocking ingestion, test real concurrent FTPS, actual rotation, restart/power loss, retention, dedicated permissions and endurance. Camera was disconnected during these stock tests; readiness was manually asserted. No field deployment, energy measurements, or permanent ingestion service yet.


## 2026-12-22 — Persistent retry and offline recovery (extension to 18:51:36)

Operator terminal timestamp confirms the session boundary at 18:51:36 CET. Extension after the 18:15:15 checkpoint: 36 min 21 s elapsed; full session 2 h 42 min 46 s elapsed including test waits and unmeasured pauses. The earlier checkpoint is included in this session, not counted again.

- Implemented `qualification_retry.py` and integrated it into the bounded engine. Latest matching REVIEW survives process restart; three consecutive matching RETRY results suspend automatic retries; provisional 60 s monotonic delay; a fresh cooldown after restart rather than reliance on wall time. Changed file/evidence/plan/version permits reconsideration. No new table or history modification. Non-cacheable positive-result suppression remains local to the process.
- Implemented `qualification_recovery.py` and explicit offline-only recovery mode in the engine. Recovery accepts NO_LOG/UNKNOWN, deep qualification only; IN_PROGRESS remains waiting, AMBIGUOUS not automatically recovered, SUCCESS/FAILED excluded in recovery mode. Mode switches reset stability observation. Cached deep qualification requires the same context and latest positive result; FTP evidence is not promoted or rewritten. Operator-confirmed offline and log readiness are required, not hardware detection.
- Operator reported 399 passing unittest methods (50 new after the 18:15 checkpoint, 228 since 171-test starting baseline). Clean working tree synchronized to the feature branch at 18:51:36. Tests include simulated retry, hold, cooldown, engine restart, recovery budget and mode separation; no independent rerun on Noctua.
- Real offline recovery completed in 16 cycles, 353.534 s elapsed. Nine new deep qualifications; one previously decoded NO_LOG sample reused. Final history 164 rows: SUCCESS/METADATA_OK 152; FAILED/DECODE_OK 1; NO_LOG/DECODE_OK 10; IN_PROGRESS/WAIT 1. Final recovery cache hits 10, waiting 1, integrity_check OK, foreign_key_check empty. Thus 163 of 164 stock videos have a positive qualification at the recorded level (152 metadata-only, 11 deep); original completeness and transfer success are not thereby proven. No original media modified; temporary database only.

**Next:** Integrate qualification with fresh log scanning and source health, isolate long decoding from log collection, provide explicit operator reconsideration of held records and safe resolution of the historical pending transfer. Live concurrent FTP, rotation, restart/power loss, retention, dedicated permissions, systemd and endurance remain open. No field deployment or energy measurements.


## 2026-12-23 — Concurrent ingestion and supervised service (14:21:19 checkpoint)

- Began 12:48:59, clean feature branch, 399 tests passed; archived log .3 read permission corrected for adm group. Incremental log cycles processed history and blocked qualification until caught up.
- Implemented coordinator, worker, queued completion reports and concurrent CLI. Operator reported 442 tests passed. Real isolated decoding test verified four independent FTP cycles during a 23.162 s qualification.
- Umbra moving-foliage test: five new files; observed live waiting-to-SUCCESS/METADATA_OK transition and size agreement on completed sample.
- Real service initialized a persistent database; 169 stable files, 167 reusable qualifications, two waiting. Graceful restart and idle SIGKILL recovery preserved all 167 records with SQLite checks OK. Reboot: all three services active, 167 cache hits, zero new qualifications, no automatic restarts on current boot.
- Added [architecture diagrams](ingestion-architecture.md), [SVG overview](ingestion-architecture.svg), and [systemd deployment/evidence](ingestion-systemd.md).
- Duration to last technical checkpoint: 1 h 32 min 20 s including observation waits, excluding subsequent documentation time. Not a declared end of session. Remaining validation: active work interruption, power loss, operator holds, retention, storage, endurance and animal filtering.


### 23 December — closure extension

- Two historical pending transfers expired to UNKNOWN. With camera disconnected and service stopped, operator backed up the permanent database and recovered both via explicit offline deep decoding. Two records added, 46.636 s; 169 qualified files, transfer evidence preserved, integrity OK, foreign-key violations empty. Service restarted.
- Isolated concurrent CLI interrupted during active FFmpeg decoding: exit -9, no qualification records, integrity OK; restart produced exactly one DECODE_OK record with FAILED transfer evidence, clean exit and database checks OK. 35.285 s, temporary files removed.
- Independent rerun of 442 tests using the repository Python sources on Linux/Python 3.12.16: OK (5.884 s). Final technical checkpoint at 14:47:55 CET: clean synchronized branch, 442 tests passed in 3.702 s on Noctua, ingestion service active (PID 2297, NRestarts=0). Total elapsed on 23 December 1 h 58 min 56 s, including test waits; repository closure work after the checkpoint is excluded.

**Closure decision:** Ingestion V1 implementation is accepted for the bench baseline; merge to main preserving history and start storage on a separate feature branch. Field deployment is not approved by this milestone. Real power failure, sustained endurance, general review/overwrite/rotation and least-privilege hardening remain open.


## 2026-12-27 — Storage V1 foundation

- Confirmed terminal timestamps: 16:53:01–17:47:19 CET.
- Elapsed technical session: 54 min 18 s, including test waits.
  Subsequent documentation work is excluded.
- Created a separate Git worktree and Python virtual environment,
  preserving the operational ingestion checkout on main.
- Implemented read-only recording inventory, SHA-256 content
  identity, persistent SQLite catalog and transactional registration.
- Added 81 unit tests; operator confirmed 523 total tests passed
  on Noctua.
- Validated 169 original recordings totaling 9,093,972,524 bytes.
- All recordings had unique content hashes.
- Two-pass registration validation completed in 201.385 seconds,
  with no duplicate registrations or changed recording identities.
- Original file snapshots remained unchanged.
- SQLite integrity check passed; no foreign key violations.
- Four implementation commits pushed through eb9e336.
- Umbra disconnected; SSD not required for this session.

**Next:** Integrate ingestion qualification evidence with storage,
verify physical storage volumes, implement disk monitoring and
design recoverable archival operations. No automated deletion.



## 2026-12-28 — Ingestion and storage catalog linkage

- Confirmed terminal timestamps: 15:35:20–16:09:20 CET.
- Elapsed technical session: 34 minutes, including test waits.
- Ingestion service active; isolated storage worktree retained.
- Implemented read-only qualification reader and conservative
  storage assessment.
- Migrated the catalog schema from version 1 to version 2.
- Implemented transactional qualification linkage.
- Added 69 unit tests; operator confirmed 592 total tests passed
  on Noctua.
- Validated 169 recordings and 169 qualification links.
- Assessment: 166 QUALIFIED and 3 UNCERTAIN.
- Two complete integration passes in 200.392 seconds.
- No duplicate registrations or qualification links.
- SQLite integrity OK; zero foreign key violations.
- Original file snapshots and persistent identifiers unchanged.
- Development commits pushed through ea197bb.

**Next:** Physical volume identification, disk capacity monitoring,
SSD mount protection and operational source identity management.
No automatic archival or deletion enabled.



## 2026-12-28 — Physical storage verification

- Recorded timestamps: 16:13:39–16:44:16 CET.
- Elapsed documented interval: 30 min 37 s.
- Implemented filesystem capacity monitoring, mountinfo parsing,
  UUID resolution, block device topology and volume guard.
- Added 96 unit tests; operator confirmed 688 total tests passed
  on Noctua.
- Available microSD capacity: 204.906 GiB at measurement time.
- All six real volume rejection scenarios passed.
- Development commits pushed through 7ee0a45.
- No SSD was connected and no archival writes were performed.

**Next:** Descriptor-based safe archival writes, verified file
copies, transactional archive tracking and interruption recovery.



## 2026-12-28 — Protected archival operations

- Recorded timestamps: 16:49:30–17:42:51 CET.
- Elapsed technical interval: 53 min 21 s.
- Implemented protected directory descriptor access.
- Implemented verified staging and exclusive archive publication.
- Migrated the catalog to schema version 3.
- Implemented transactional archive planning and event history.
- Added 153 unit tests; 841 total tests passed on Noctua.
- Validated persistent journal states using a real recording
  and an isolated temporary destination.
- Integration duration: 3.002 seconds.
- Original recording and catalog locations unchanged.
- SQLite integrity OK; zero foreign key violations.

**Next:** Inspect physical archive evidence and reconcile
interrupted operations conservatively. Physical SSD acceptance
and unexpected interruption testing remain pending.


## 2026-12-28 — Archive reconciliation and recovery

- Recorded timestamps: 17:42:51–18:26:07 CET.
- Elapsed technical interval: 43 min 16 s.
- Implemented read-only physical evidence inspection.
- Implemented conservative reconciliation decisions.
- Implemented catalog-to-volume identity binding.
- Implemented archive recovery durability verification.
- Implemented transactional recovery of missing journal events.
- Added 144 unit tests; 985 total tests passed on Noctua.
- Verified recovery of missing STAGED and PUBLISHED events.
- Simulated synchronization failure and transaction rollback.
- Successful staging recovery: 0.528 seconds.
- Successful publication recovery: 0.856 seconds.
- Full recovery integration test: 4.031 seconds.
- Original recordings and location records preserved.
- SQLite integrity OK; zero foreign key violations.

**Next:** Explicit source location selection, catalog schema
migration and registration of verified archive locations.


## 2026-12-28 — Multi-volume archive catalog

- Recorded timestamps: 18:26:07–19:02:07 CET.
- Elapsed technical interval: 36 minutes.
- Implemented explicit archive source location selection.
- Migrated the catalog to schema version 4.
- Implemented transactional archive location registration.
- Validated current transfer evidence and archive eligibility.
- Added 92 unit tests; 1077 total tests passed on Noctua.
- Archive candidates: 166; uncertain recordings: 3.
- Original recordings and catalog identities preserved.
- No original recordings deleted.

## 2026-12-28 — Persistent ingestion source identity

- Recorded timestamps: 19:02:07–19:32:41 CET.
- Elapsed technical interval: 30 min 34 s.
- Implemented ingestion database identity verification.
- Implemented protected persistent source configuration.
- Added 56 unit tests; 1133 total tests passed on Noctua.
- Verified source identity across two independent processes.
- All 169 qualification records remained accessible.
- Ingestion database writes: 0.
- Existing source identity replacement rejected.
- Operational source configuration not installed.

**Next:** Verify operational ingestion log readiness,
integrate archive components into an orchestrator and
prepare physical SSD acceptance.


## 2026-12-28 — Operational ingestion readiness

- Recorded timestamps: 19:32:41–19:43:39 CET.
- Elapsed technical interval: 10 min 58 s.
- Implemented read-only operational ingestion readiness.
- Added 30 unit tests; 1163 total tests passed on Noctua.
- 100 real readiness assessments returned READY.
- Mean assessment duration: 0.701 milliseconds.
- Database writes: 0.
- Original recordings preserved.

**Next:** Storage V1 archival orchestration.
Physical SSD acceptance and endurance testing remain pending.


## 2026-12-29 — Integrated archive execution

- Recorded timestamps: 16:28:48–17:08:30 CET.
- Elapsed technical checkpoint: 39 min 42 s.
- Implemented integrated archive source verification.
- Implemented durable and idempotent archive preparation.
- Implemented recoverable incremental archive execution.
- Added 82 tests; 1245 total tests passed on Noctua.
- Validated normal execution on a real recording.
- Validated recovery from simulated staging and publication
  journal interruptions on another real recording.
- Full execution benchmark: 8.207 seconds.
- Independent SHA-256 verification: passed.
- Duplicate archive registrations: 0.
- SQLite integrity OK; zero foreign key violations.
- Original recordings and operational volume protection preserved.
- Development commits pushed through 2eccf9d.

**Next:** Bounded operational archive scheduling, persistent
service configuration, physical SSD acceptance and controlled
hardware interruption testing.

## 2026-12-29 — Archive scheduling continuation

- Reconstructed interval: 17:08:30–18:12:13 CET.
- Elapsed interval: 1 h 03 min 43 s.
- End bounded by GitHub commit 1053345.
- Implemented prioritized archive queue and optimized queries.
- Implemented persistent retry state and bounded scheduling.
- Implemented bounded archive discovery.
- Original recordings and operational ingestion preserved.

## 2026-12-30 — First storage session

- Recorded timestamps: 13:29:19–14:04:14 CET.
- Elapsed interval: 34 min 55 s.
- Implemented fair candidate rotation, backlog protection
  and coordinated storage orchestration.
- Validated integrated execution on real recordings.
- Physical SSD and USB adapter ordered.

## 2026-12-30 — Durable archive cleanup

- Recorded timestamps: 14:16:53–16:17:13 CET.
- Elapsed interval: 2 h 00 min 20 s.
- Implemented persistent discovery continuation.
- Implemented transactional archive cleanup authorization,
  verified removal and recoverable cleanup execution.
- Implemented bounded rotating cleanup selection.
- Migrated catalog schema from version 5 to version 8
  through successive validated migrations.
- Full regression: 1759 automated tests passed on Noctua.
- Cleanup execution benchmark: 3.575 seconds.
- Cleanup queue: 5000 operations, 0.119 seconds median.
- Original recordings and historical evidence preserved.
- SQLite integrity verified; no foreign key violations.

**Next:** Persistent cleanup cursor access, cleanup cycle
integration, operational service configuration and physical
SSD acceptance.

## 2026-12-31 — Integrated storage cleanup

- Documented interval: 12:46:07–13:44:36 CET.
- Elapsed interval: 58 min 29 s, bounded by the first
  recorded commit and the final technical checkpoint.
  Earlier work and subsequent documentation are excluded.
- Implemented persistent cleanup cursor access and bounded
  autonomous cleanup scheduling.
- Implemented cleanup-aware archive retry confirmation.
- Integrated archive execution, cleanup and preparation.
- Full regression: 1812 tests reported passed on Noctua.
- Integrated benchmark: two real 4K HEVC recording copies.
- Total benchmark duration: 4.860 seconds.
- Original recordings and SHA-256 identities preserved.
- SQLite integrity OK; no foreign key violations.
- Implementation commits pushed through 860fc97.

**Next:** Permanent storage service configuration, physical
SSD acceptance, operational retention and endurance testing.

## 2026-12-31 — Persistent storage service preparation

- Documented extension: 13:44:36–14:05:11 CET.
- Elapsed interval: 20 min 35 s.
- Implemented protected periodic storage supervision and CLI.
- Added 26 automated tests.
- Full regression: 1838 tests reported passed on Noctua.
- Prepared systemd service and destination configuration template.
- Real-process missing-volume and graceful SIGTERM benchmark passed.
- Benchmark duration: 2.241 seconds.
- No archive writes or catalog changes.
- Implementation commit synchronized: 6f12fe7.

**Next:** Receive and identify the physical SSD, provision the
operational catalog and persistent source binding, configure
the verified destination UUID and validate service deployment.

## 2026-12-31 — Physical SSD and operational storage

- Recorded terminal interval: 16:57:31–18:07:58 CET.
- Elapsed interval: 1 h 10 min 27 s, including test waits.
- PNY SSD identified, SMART-verified, partitioned and formatted.
- Secure persistent UUID-based mount configured.
- Physical volume guard and missing-volume protection validated.
- Direct fio benchmark: 330 MB/s write and 374 MB/s read.
- No I/O errors or Raspberry Pi throttling flags.
- First physical archive/cleanup benchmark: 2.699 seconds.
- Operational catalog and persistent source binding initialized.
- Five completed operational archive/original pairs verified.
- No original recordings deleted.
- Storage service mount ordering updated through 9bf9a1b.

**Next:** Merge the validated Storage V1 implementation to
the stable branch and deploy the permanent systemd service.

## 2026-12-31 — Operational systemd deployment and reboot

- Documented extension: 18:07:58–18:30:08 CET.
- Elapsed interval: 22 min 10 s, including test waits.
- Storage V1 merged into main; merged regression: 1838 tests passed.
- Corrected the production systemd Python module launch (9fac650).
- Installed and started the persistent service with the physical SSD.
- Graceful stop after seven cycles: successful exit, catalog integrity OK.
- At stop: 20 completed archives, 15 durable cleanups, zero review items;
  all 169 original videos still present.
- Restart resumed pending work; automatic boot and all four services
  verified after reboot, with storage NRestarts=0 and FINISHED cycles.
- Final terminal checkpoint 18:30:08 CET; backlog convergence not measured.

**Next:** Check the remaining backlog and catalog integrity after restart,
then validate source retention, physical interruption and endurance before
field deployment.

## 2027-01-01 — Full physical archive audit

- Observed terminal/journal interval: 13:15:18–13:35:36 CET.
- Elapsed documented interval: 20 min 18 s, including test waits;
  first observed journal timestamp used as the start checkpoint.
- SSD mounted and all four services active after reconnecting Noctua.
- Full eligible backlog converged to repeated IDLE cycles.
- All 166 durable archive cleanups complete.
- Independent SHA-256 and size audit of 166 original/archive pairs
  passed in 131.75 seconds; all 169 original videos preserved.
- No unexpected archive entries; SQLite integrity OK and zero
  foreign key violations.
- Current qualification results: 166 QUALIFIED and 3 UNCERTAIN.
  Two UNKNOWN and one FAILED transfer excluded from archival.
- No source deletions performed.

**Next:** Controlled interruption and recovery validation, source
retention policy, and endurance testing.

## 2027-01-01 — Physical SSD hotplug lifecycle

- Documented extension: 13:35:36–14:06:56 CET.
- Elapsed interval: 31 min 20 s, including test waits.
- Validated missing-SSD protection on the physical deployment.
- Found hot-reconnect ambiguity caused by stacked namespace mounts;
  original guard rejected it safely, service restart restored IDLE.
- Added device-bound mount option, mount-bound service drop-in and
  exact UUID udev activation.
- Verified automatic graceful storage stop when mount stopped;
  ingestion, camera monitor and FTPS remained active without SSD.
- Reconnection alone automatically mounted and started Storage V1,
  returning to IDLE without service restarts.
- Catalog/source-binding SHA-256 unchanged; single correct SSD
  namespace mount confirmed.
- No production Python changes, no source deletion.

**Next:** Regression boot with SSD present and absent, isolated
active-operation interruption and recovery, retention and endurance.

## 2027-01-01 — Revised lifecycle boot regression

- Documented extension: 14:06:56–14:22:05 CET.
- Elapsed interval: 15 min 09 s including reboot and test waits.
- Boot with SSD present: all four services active; storage IDLE.
- Safe removal followed by boot without SSD: SSH accessible, three
  independent services active, storage inactive as intended.
- SSD attachment after absent boot automatically restored the mount
  and storage IDLE, NRestarts=0, with no manual mount or service start.
- Final catalog/source-binding SHA-256 unchanged.
- No changes to production code or source data.

**Next:** Isolated active-operation interruption and recovery,
source retention and endurance.

## 2027-01-01 — Active-process interruption acceptance

- Documented extension: 14:22:05–14:31:51 CET.
- Elapsed interval: 9 min 46 s, ending at the merge commit timestamp.
- Added four tests with real child-process SIGKILL on isolated
  archive integration fixtures.
- Partial staging safely refused with REVIEW; completed staging and
  publication recovered; interrupted cleanup completed idempotently.
- Four targeted tests passed; full regression: 1842 tests passed.
- Repeated all four on isolated fixture directories on real SSD
  ext4, with simulated volume/source qualification checks.
- At 14:30:15 CET: operational storage active, catalog SHA-256
  unchanged, no benchmark directory residual.
- Merged to main (8694518); no production Python changes.

**Next:** Define partial-copy review/safe-retry and source retention
policies, then physical power-loss and endurance acceptance.

## 2027-01-01 — Read-only retention simulation

- Documented extension: 14:31:51–14:49:57 CET.
- Elapsed interval: 18 min 06 s, ending at the merge commit timestamp.
- Implemented conservative pure retention decision policy and protected
  read-only catalog/qualification preview CLI; no deletion functionality.
- Fifteen policy and nine preview tests passed; full regression:
  1866 tests reported passed on Noctua.
- Operational simulation: 169 originals assessed, 166 qualified and
  durable archive snapshots matched, three uncertain, no capacity
  pressure, zero selections. Remote-copy proof not implemented.
- At 14:48:41 CET, operational catalog SHA-256 unchanged, 169
  originals retained and storage service active.
- Merged to main (b7b31f0); simulator not enabled in the service.

**Next:** Partial-copy safe retry/review, isolated physical interruption
and endurance validation. Effective retention awaits independently
verified remote-copy evidence and explicit deletion authorization.

## 2027-01-01 — Verified partial archive recovery

- Documented extension: 14:49:57–15:12:28 CET.
- Elapsed interval: 22 min 31 s, including test, deployment and
  verification waits.
- Implemented verified append-only recovery of safe interrupted
  partial staging; inconsistent evidence remains blocked.
- Thirteen primitive tests, 936 archive tests and 1886 full
  regression tests reported passed on Noctua.
- Eighteen isolated SSD fixture tests passed.
- Real cross-volume benchmark: a 44,489,612-byte original,
  SIGKILL at 524,288 staged bytes, exact prefix verified and
  original partial inode preserved; SHA-256, original identity,
  durable cleanup, idempotent retry and SQLite checks passed.
  Test artifacts removed; total 2.666 seconds.
- Merged to main (6a7e242) at 15:09:59 CET.
- At 15:12:28 CET, production storage active with repeated IDLE
  cycles; operational catalog SHA-256 unchanged, all 169
  originals retained.
- No physical power cut or source deletion performed.

**Next:** Plan isolated physical interruption and long-duration
endurance acceptance; independent remote-copy evidence and explicit
deletion authorization remain prerequisites for effective retention.

**Cumulative documented work time: 26 h 59 min 36 s.**

## 2027-01-02 — Feeder trial and camera monitor recovery

All times below are CET. The recorded session interval runs from the first
Noctua check at 13:43:35 through the decoded sample reported at 15:34:14
(1 h 50 min 39 s elapsed, including observation and test waits). Published
code revision: `3d124cc`.

- RLC-811A/P430, hardware IPC_560B158MP, firmware v3.1.0.4695_2504301440.
  FTP alarm schedule covered the full week. The timer schedule was empty.
  Switched the FTP alarm filter from Any Motion to Animal only. Animal
  alarm delay was zero, FTP Postpone one minute and maximum file size 50 MB.
- At animal sensitivity 60 (marker 14:02:40), the operator saw a bird
  cross the live view around 14:13 with no corresponding upload at the
  follow-up check. A tit landed near 14:17 and stayed about two seconds.
  Two successful uploads at 14:19:30 and 14:19:36 contained 64.000 s
  and 9.984 s of footage. Human review found the arrival and a later
  return. The image timestamps overlapped by approximately 3–4 s.
  The clips do not establish the number of classified alarms.
- At sensitivity 100 (marker 14:50:27), the operator reported a
  backlit, wind-driven feeder and no bird seen during observation.
  No UPLOAD entry was found through 15:05:30. This is the log window;
  precise bounds of the phone reference recording were not recorded here.
  Around 15:13 a distant bird crossed the live view quickly. No MP4
  upload was logged from 15:12 through the 15:16:36 check. Cause unknown.
  These observations are insufficient to estimate recall or compare settings.
- Following a reported power interruption, Noctua's boot time remained
  13:41:39. The expected SSD was mounted read/write and all four services
  were running. No Pi power-loss recovery was demonstrated. The monitor
  had probed an outdated address even during confirmed FTPS uploads.
- Updated the local RTSP configuration and deployed `3d124cc`, which
  derives the TCP probe target from the stream URL. Twelve monitor tests
  and 1,887 full-suite tests passed on Noctua. After service restart,
  the 15:33:57 sample reported `Network: ONLINE | Stream: OK` at 15:34:14.
- Next: independently compare the two January MP4 originals with SSD
  archive copies, then continue reference observations before endurance testing.

**Cumulative documented session time through 15:34:14: 28 h 50 min 15 s.**
