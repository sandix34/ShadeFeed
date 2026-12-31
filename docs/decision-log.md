# Technical Decision Log

This document records **decisions**, their rationale and their validation status. A design choice is not the same as a completed installation.

## 2026-08 — One camera for V1

**Status:** Accepted.

**Decision:** Build and validate a single-camera station before considering a second camera.

**Rationale:** Limit integration complexity and make faults easier to diagnose.

**Consequence:** Multi-camera operation is deferred.

## 2026-08 — 72-hour test bench before final power sizing

**Status:** Accepted; test not yet performed.

**Decision:** Measure the assembled station for 72 hours before final battery and solar sizing.

**Rationale:** Real day/night loads, IR illumination and network behavior must be measured.

**Consequence:** Battery, solar panel and charge controller remain provisional.

## 2026-08 — USB 3 SSD for local storage

**Status:** Architecture decision accepted; integration pending.

**Decision:** Plan local recording on a USB 3 SSD.

**Rationale:** Provide dedicated recording storage while keeping the Raspberry Pi PCIe interface available for possible future extensions.

**Consequence:** Capacity, endurance, file integrity and power draw still require validation.

## 2026-09 — Headless Raspberry Pi OS Lite

**Status:** Accepted and initially validated.

**Decision:** Use Raspberry Pi OS Lite 64-bit on Raspberry Pi 5.

**Rationale:** The station will usually be administered remotely over SSH and does not require a graphical desktop.

**Observed:** Debian GNU/Linux 13 (Trixie), SSH operational, hostname `noctua`.

**Consequence:** Administration uses the local network initially; secure remote access remains to be designed.

## 2026-10 — Separate video acquisition from full-resolution decoding

**Status:** Provisional technical direction; not yet implemented as a continuous pipeline.

**Evidence:** The main 4K HEVC stream was received and processed during 30-second tests. Full-frame decoding averaged **163% FFmpeg CPU** and approximately **364 MiB peak RSS**; compressed stream copy averaged **1% CPU** and approximately **59 MiB peak RSS**.

**Direction:** Prefer the secondary H.264 stream for future analysis and preserve the compressed 4K stream for selected recordings where appropriate.

**Open questions:** Stream-copy timestamp warnings, recording integrity, synchronization, actual energy consumption and long-term stability.

**Reference:** [Umbra RTSP and performance guide](umbra-installation-rtsp-performance.md).

## 2026-10 — Reassess the test-bench power topology

**Status:** Open; **no final electrical decision**.

**Reason:** The original conceptual test-bench diagram uses a 12 V distribution concept, while a LEICKE 24 V / 2 A supply has been measured and used during the recent camera integration phase.

**Decision:** Do not treat the historical 12 V diagram as a validated wiring instruction. Verify the actual PLANET IPOE-162 input requirements, the camera's PoE mode and all power conversions before choosing the final topology.

**Consequence:** Final distribution voltage, converters, fuse ratings and battery/solar design remain pending.

**Reference:** [V1 test-bench plan](test-bench-v1.md).

## 2026-10 — English documentation and protected field locations

**Status:** Accepted documentation policy.

**Decision:** Keep repository documentation in English, label measured versus planned features, and never publish credentials or sensitive wildlife locations.

**Consequence:** Technical records can be shared publicly without disclosing field sites or secrets.

## 2026-10-20 — Initial camera network availability monitoring

**Status at 2026-10-20:** Implemented and manually tested; automatic startup was pending. See the 7 November update below.

**Implementation:** `src/wildlife_station/camera_monitor.py` checks whether Umbra's TCP port 554 accepts connections every 30 seconds. It prints each check and appends only state changes to `logs/camera_monitor.log`.

**Observed:** An intentional network disconnection produced `ONLINE → OFFLINE → ONLINE` on 2026-10-20, and the log retained the transitions. The log is excluded from Git.

**Limitation:** A successful TCP connection does not prove that RTSP authentication or video frames are working. The script is currently run manually, does not recover itself after a process or system restart, and uses a test-bench LAN address.

**Next steps:** Document and test a systemd service, validate startup/restart behavior, then add an actual video-stream health check.

**Reference:** [Camera monitor guide](camera-monitor.md).

## 2026-11-07 — Supervised network and video monitoring

**Observed:** Network-only service boot at 14:39:10 CET and automatic restart
following SIGKILL at 14:55:16 CET; Umbra ONLINE in both cases.

**Implemented:** PR #1 merged network and RTSP checks plus six initial tests.
Its validation notes report a successful Raspberry Pi RTSP test.

**Audit corrections:** Require a video stream and positive decoded-frame count,
load RTSP_URL through a mandatory root-only local environment file, explicitly
reject missing configuration at startup, isolate unit tests from real environment
variables, and document the actual check-duration-plus-30-second cadence.
Eleven standard-library tests replace the six environment-dependent tests.

**Validation boundary:** Unit tests cover mocked behavior. Revised service
installation, real video samples, reboot and failure recovery must be revalidated
on the Raspberry Pi. No endurance or off-grid readiness is claimed.

**References:** [Monitor](camera-monitor.md), [deployment](camera-monitor-systemd.md),
[tests](../tests/README.md).

## 2026-11-28 — Assess native camera acquisition before custom development

**Status:** Accepted investigation priority; final recording architecture pending validation.

**Decision:** Assess Umbra's native detection, pre/post-recording, API and local file delivery before implementing custom buffering or event recording on Noctua.

**Rationale:** Avoid duplicating existing firmware functionality and unnecessary processing. Preserve RTSP live viewing, monitoring and previous capture experiments as evidence and fallback options.

**Validation gate:** Verify firmware support, stationary-subject and retrigger behavior, file continuity, timestamps, offline transfer and recovery. Defer custom AI until native limitations are measured.

**Reference:** [Reolink Native Capabilities Assessment](reolink-native-capabilities.md).

## 2026-11-29 — Prefer native FTPS acquisition for the next bench phase

**Status:** Initial bench validation passed; final architecture pending.

**Decision:** Use Umbra-native MP4 recording and explicit FTPS delivery as the primary acquisition candidate. Keep RTSP for live viewing and fallback. Disable automatic date subfolders for the current configuration; future ingestion can organize files after completion.

**Evidence:** Encrypted passive transfer, successful MP4 decode, 4K playback and audible audio after enabling Record Audio.

**Open:** Event timing, transfer recovery, retention, clock accuracy, audio peaks, endurance and power.

**Reference:** [29 November validation](umbra-ftps-validation-2026-11-29.md).


## 2026-12-01 — Retain native event acquisition

Use one-minute FTP Postpone and defer custom presence detection. Two relevant bench clips measured 97.024 s and 75.977 s. Stationary wildlife coverage and exact post-motion timing remain unqualified. Prioritize Noctua ingestion and indexing. See [bench evidence](umbra-event-validation-2026-12-01.md).

## 2026-12-09 — Revalidate native FTPS after router replacement

**Status:** Acquisition restored; revised video decode check passed on two samples (no errors displayed).

**Decision:** Preserve original MP4 files and use cadence passthrough with the probed source time base for video quality checks. Do not repair timestamps without evidence of source defects.

**Limitation:** Exact cause of default FFmpeg equal-DTS messages remains unisolated; full batch, audio and endurance are not qualified by this check.

**Reference:** [9 December revalidation](umbra-ftps-revalidation-2026-12-09.md).

## 2026-12-11 — Use filesystem events as ingestion candidates

**Status:** Bench observations complete; ingestion implementation pending.

**Direction:** Observe CLOSE_WRITE, reconcile missed events and stale files, and independently qualify transfer outcome and media integrity. Automatic segmentation observed at 100 MB and 50 MB; retain 50 MB provisionally for bench tests. An interrupted sample decoded successfully, so decoding alone cannot establish completeness.

**Reference:** [Transfer validation](umbra-transfer-validation-2026-12-11.md).

## 2026-12-11 — Qualify transfer outcome using native vsftpd logs

**Status:** Bench evidence obtained; automated ingestion not implemented.

**Decision:** Use correlated OK UPLOAD / FAIL UPLOAD records as primary evidence of server-reported transfer outcome; retain filesystem events and byte counts as supporting checks. Track media quality separately. Preserve failed and unknown samples rather than deleting them.

**Evidence:** Both successful and interrupted samples matched logged byte counts and decoded without detected video errors. The interrupted sample was explicitly marked FAIL UPLOAD 600 seconds after STOR. Live log following worked. Operator read access to current log and reference MP4 was verified without sudo after supplementary group adjustment.

**Open:** Archived log access denied; rotation, durable checkpoints, retry correlation, dedicated least-privilege service, exact timeout behavior and recovery completeness require validation.

**Reference:** [Transfer validation, second session](umbra-transfer-validation-2026-12-11.md#second-session--ftps-outcome-and-access-qualification).

## 2026-12-13 — Lightweight ingestion V1 and parser checkpoint

**Status:** Architecture accepted; parser implemented and tested within observed formats on feature/ingestion-v1. SQLite and automated ingestion not implemented.

**Decision:** Keep native FTPS acquisition and separate parser, reader, transfer correlation, file checks, media inspection and persistent storage. Prefer standard-library Python and SQLite without a database server. Maintain transfer outcome separately from video integrity; do not infer success from decoding or file size.

**Evidence:** Operator reported 26 passing unit tests; both inspected logs returned zero missed transfer-marker candidates. Rotation evidence supports retaining access to renamed logs for late writes.

**Open:** Parser edge cases, durable source identity and checkpoints, retry correlation, permissions, power-loss recovery and performance. See [ingestion design](ingestion-v1.md).

## 2026-12-13 — Persistent SQLite ingestion store

**Status:** Implemented and unit-tested on feature/ingestion-v1; field integration pending.

**Decision:** Use Python sqlite3 with foreign keys, source identity (device, inode, generation), event identity (source_id, byte_offset), and one monotonic checkpoint per source. Store each complete UTF-8 log line and its checkpoint atomically. Reject gaps, overlapping writes and conflicting replay content. Preserve unparsed lines as UNPARSED for initial bench traceability; raw log retention and sensitive-data handling must be reviewed before deployment.

**Evidence:** Operator confirmed 51 passing unit tests, including 24 SQLite tests; simulated rollback and normal disk close/reopen succeeded. Remote SQLite implementation and test file reviewed at commit 11afa2a; no independent execution or physical power-cut validation.

**Open:** Single-writer transaction ownership, actual rotation/generation detection, byte-preserving reader, raw timestamp timezone interpretation, schema migration, permissions, credential exposure prevention, retention and measured resource costs. Next component: Log Reader.

## 2026-12-20 — Incremental, conservative log reading and periodic reconciliation

**Status:** Implemented and tested on feature/ingestion-v1 through a4ff8db. Real-log scans, short periodic ingestion and restart experiments observed on Noctua; rotation during CLI execution tested with synthetic files.

**Decision:** Use open-descriptor fstat identity, device/inode/generation, complete binary lines and strict UTF-8, atomic SQLite event/checkpoint writes and bounded (provisional 64 KiB) line read. Validate file size and last stored line before resume. Revisit numbered archives each cycle; isolate source-specific errors, propagate database failures, report unsupported archives and do not silently reset checkpoints or create a new generation for ambiguous mismatches. Track only actually changed source paths.

**Rationale:** Native rotation preserves inodes under renamed paths and can receive late writes. Incremental polling avoids relying solely on notification delivery. Real idle scan SQL row changes fell from three to zero after path-update optimization; physical write and power savings are not yet measured. Five-second delay is provisional.

**Evidence:** 3,856 real historical lines recorded, zero new on immediate replay; 81 real live rows in three-minute experiment; persistent DB reopened and ingested 23 new lines without archive replay. Manual SIGINT/SIGTERM exit 0; real CLI SIGKILL exit 137 followed by clean database checks and 4,126 unchanged rows. Synthetic targeted SIGKILL within a transaction rolled back and replayed the missing row; synthetic rotation in running CLI preserved two source identities and three expected events. Operator reported 102 tests passed.

**Open:** Detect/qualify reused inodes and other ambiguous source changes durably, protect raw logs, enforce single writer, track evidence gaps and retention, bound cycle work, set least-privilege service permissions, qualify actual rotation during deployed operation, power loss and endurance. Next: transfer-attempt correlation with conservative uncertainty and retry handling. See [detailed evidence and limitations](ingestion-v1.md).

## 2026-12-20 — Persistent conservative transfer tracking

**Status:** Implemented and tested within bench scope. **Decision:** Preserve separate STOR attempt identity, correlate cautiously within a source and matching context, retain unmatched/ambiguous results, and update transfer state plus event-ID cursor transactionally in bounded batches (500 default). Do not infer input completeness or video validity from SUCCESS. **Evidence:** 152 terminal results matched on first real snapshot, exact prototype/persistent agreement; later 155 attempts and real incremental transitions without replay. **Open:** Cross-rotation/session identity, duplicate outcomes and PID reuse, state transition audit, source gaps, schema migration and long-term retention. See [ingestion evidence](ingestion-v1.md).

## 2026-12-20 — Monotonic expiry and clock reliability

**Status:** Implemented; synthetic tests and short real bench monitoring successful. **Decision:** Use monotonic observation time, provisional 600 s; reset grace after restart or source/backlog loss, mark UNKNOWN only, allow unambiguous late outcome. Keep original wall-clock timestamps without treating them as trustworthy elapsed time. **Rationale:** Apparent 44-hour pair spanning a clock discontinuity and directly observed stale civil time at today's boot until NTP at 34.49 s. Exact historical correction not directly confirmed. **Evidence:** Real 132-cycle CLI run expired the old STOR at ten minutes; reopened DB retained UNKNOWN, integrity checks passed. **Open:** Offline RTC/clock quality, state history, tuning and endurance, late outcomes crossing rotation, real outages. See [clock investigation](ingestion-v1.md#clock-discontinuity-investigation).

## 2026-12-20 — Flat incoming path resolution and media separation

**Status:** Logical resolver implemented and unit-tested, physical checks pending. **Decision:** Map configured FTPS directory to configured local incoming root; accept observed flat bare STOR names or canonical absolute paths, reject traversal/outside/subdirectories for V1; select MP4 candidates by extension only, preserve other original files. **Evidence:** Snapshot of 164 MP4 and 3 TXT regular files; tests cover invalid paths. Historical UNKNOWN file decoded without errors, but transfer completeness unproven. **Open:** Secure descriptor-based identity, read access, replacement/symlinks, size, closure/stability, FFprobe/FFmpeg automated qualification, and recording index. No automatic deletion or repair.


## 2026-12-22 — Separate transfer evidence from media qualification

**Status:** Implemented and bench-tested on existing stock; continuous acquisition pending.

**Decision:** Inspect original files read-only, compare transfer byte counts independently, probe confirmed matching transfers and selectively deep-decode uncertain or sampled cases. Preserve explicit metadata-versus-decode status and append qualification history with physical identity, event references and policy version. Do not equate media decodability with transfer success or completeness.

**Rationale:** Reduce unnecessary CPU work without losing traceability or silently discarding data. Preserve native video timing for deep decoding following the observed output timestamp rounding failures.

**Consequence:** Reuse only the latest positive qualification with identical fingerprint, terminal evidence, references, plan and version. File fingerprint is not a content hash. Unconfirmed transfers need a separate recovery policy; no automatic deletion.

## 2026-12-22 — Conservative bounded qualification engine

**Status:** Implemented and bench-tested on 164 existing MP4 files; production integration pending.

**Decision:** Use monotonic stability (15 s, maximum scan gap 60 s), require fresh correlation and caller-confirmed log readiness, process at most 4 qualifications and 1 deep qualification per cycle, execute sequentially and rotate scheduling order. Initially automate only explicit SUCCESS/FAILED outcomes; delay technical retries 60 s and suppress unchanged reviews within the process.

**Rationale:** Avoid repeated analysis, preserve originals and limit work on the Raspberry Pi. Bench catch-up completed with 153 reusable qualifications and idle cycle 0.046 s; no electrical savings measured.

**Consequence:** Parameters remain provisional. Persistent retry/review policy, recovery of uncertain files, independent long-job execution, log source health, live FTP/rotation and endurance must be validated before permanent service deployment. No physical power-loss qualification yet.


## 2026-12-22 — Durable retry holds and explicit offline recovery

**Status:** Implemented, tested with simulated qualification results and offline real stock recovery; live integration pending.

**Decision:** Use existing qualification history for unchanged REVIEW holds and a provisional limit of three consecutive matching RETRY records. Delay technical retry 60 s monotonic, restart the safety delay after process restart and permit reconsideration when context or version changes. Separately permit NO_LOG/UNKNOWN recovery only with explicit operator confirmation of offline state and log readiness; deep decoding and separate exact-context cache required. Preserve FTP evidence, keep IN_PROGRESS waiting, and do not automatically recover AMBIGUOUS files.

**Rationale:** Constrain repeated expensive work and avoid confusing technical decodability with transfer success or original completeness. Offline recovery of all ten NO_LOG videos succeeded (nine additional decodes, one cached), while the unresolved transfer remained held.

**Consequence:** No automatic online recovery or deletion; manual hold override/review workflow, automatic source readiness, long-job isolation, live acquisition tests, dedicated service setup and endurance remain pending. Parameters provisional; no measured electrical savings.


## 2026-12-23 — Concurrent live ingestion and supervised restart

**Status:** Implemented and bench-validated on Noctua; not a field qualification.

**Decision:** Bound log work per cycle, require healthy discovered sources and caught-up transfer processing before qualification, and keep long media work in a separate worker/SQLite connection. Preserve readiness changes and queue worker results; fail explicitly if the bounded report queue overflows rather than silently discarding outcomes. Maintain conservative monotonic stability after restart, preserve prior evidence and cache results; do not assume immediate cancellation of an already running job.

**Deployment:** systemd manages the concurrent ingestion service, persistent state under /var/lib/shadefeed-ingestion, automatic failure restart and ordered shutdown. The bench uses the operator account; dedicated least-privilege access and archive rotation policy are still open.

**Evidence:** Real live file waiting-to-qualified transition; four FTP cycles during 23.162 s deep qualification; controlled restart, idle SIGKILL recovery and system boot retained 167 reusable qualifications. See [bench evidence](ingestion-v1.md) and [systemd record](ingestion-systemd.md). No guarantee of recovery during active writes or physical power failure; field, endurance, storage and animal-filtering work remains.

## 2026-12-23 — Accept ingestion V1 bench baseline

**Status:** Implementation milestone accepted following operator validation and independent unittest rerun. Two historical UNKNOWN transfers deeply decoded without inventing FTP outcomes. 442 tests passed on Noctua, isolated active-decoding SIGKILL recovery passed, and the persistent service was active at 14:47:55 with NRestarts=0. Merge the feature branch into main retaining history; begin storage work on a separate branch. Keep operational code stable during development: the current systemd unit points at the working checkout, so separate deployment before modifying running ingestion behavior. Endurance, physical power failure, active-write interruption, broader rotation/overwrite/review and least-privilege hardening remain pending. No field deployment implied.


## 2026-12-27 — Storage V1 catalog foundation

**Status:** Implemented and bench-validated using temporary
catalogs and the existing recording collection.

**Decision:** Separate logical recording identity, SHA-256 content
identity and physical file location. Use a dedicated SQLite
catalog, independent from the ingestion database.

**Rationale:** Preserve original recordings, prevent duplicate
registration and retain location history without confusing
identical content with identical wildlife observations.

**Safety:** Protect recordings by default, reject conflicting
registration evidence and require explicit review of reused
historical paths. No automatic deletion or archival is enabled.

**Evidence:** 523 automated tests passed on Noctua. Two-pass
registration of 169 recordings preserved all recording identities,
with zero duplicate registrations.

**Open:** Qualification integration, physical SSD identity,
mount protection, archival recovery, remote download verification,
retention enforcement and power-loss validation.



## 2026-12-28 — Persistent qualification linkage

**Status:** Implemented and bench-validated using temporary catalogs.

**Decision:** Read ingestion qualification evidence without writing
to the ingestion database. Associate qualification observations
with matching recording locations and preserve qualification history.

**Schema:** Catalog version 2 introduces recording_qualifications
and transactional migration from version 1.

**Evidence:** 592 automated tests passed on Noctua. Two-pass
validation preserved all 169 recording and qualification links
without duplicates.

**Open:** Operational ingestion source identity, live-file eligibility,
physical volume verification and SSD integration.

**Documentation deliverables:** Maintain database architecture,
entity-relationship diagrams, data dictionary and recording lifecycle
documentation as the storage architecture evolves.



## 2026-12-28 — Conservative storage volume guard

**Status:** Implemented and bench-validated for rejection scenarios.

**Decision:** Require an exact mount point, matching filesystem
UUID and block device, and a parent disk different from the system
disk. Recheck volume identity after capacity inspection.

**Capacity policy:** Configurable warning threshold of 15 percent
and critical threshold of 5 percent available capacity. These
thresholds do not trigger deletion.

**Evidence:** 688 tests passed. Six real rejection scenarios passed
on Noctua, including an alternate partition of the system disk.

**Open:** Valid SSD acceptance, protected descriptor-based writes,
disconnect recovery, physical power failure and archival validation.
Point-in-time verification alone does not ensure safe later writes.


## 2026-12-28 — Persistent ingestion source binding

**Status:** Implemented and bench-validated using a temporary
configuration and the operational ingestion database.

**Decision:** Persist ingestion source identity in a private,
versioned JSON file independent of both SQLite databases.

**Rationale:** Preserve source identity across application
restarts and prevent silent re-enrollment of a replaced
ingestion database.

**Safety:** Require private permissions, exclusive publication,
file and directory synchronization, strict format validation
and read-only ingestion access. Never overwrite an existing
binding automatically.

**Evidence:** 1133 automated tests passed on Noctua.
Independent enrollment and verification processes preserved
the source identity and all 169 accessible qualifications.

**Open:** Operational configuration installation, ingestion
log readiness verification and archival orchestration.

## 2026-12-29 — Durable archive preparation

**Decision:** Separate archive preparation from physical
archive execution. Use stable operation identifiers and
recording UUID-based destination filenames while preserving
original filenames in SQLite.

**Safety:** Require current verified source evidence,
registered distinct filesystem identities and persistent
qualification linkage. Preserve interrupted preparation
progress through independent transactions.

**Evidence:** 29 additional unit tests and 1220 total tests
passed. Real-recording preparation and catalog reopening
preserved all three reservations without duplication.

**Open:** Protected execution, destination SSD acceptance,
interruption testing and operational service integration.

## 2026-12-29 — Recoverable archive execution

**Decision:** Execute one archive transition at a time,
using fresh source evidence, protected destination access
and the persistent operation journal.

**Safety:** Serialize cooperating executors through an
exclusive directory lock. Preserve original recordings
and retain temporary hard links until a separately
validated cleanup policy is implemented.

**Evidence:** 1245 automated tests passed. Two real 4K
recordings completed normal and interruption-recovery
execution in an isolated benchmark.

**Open:** Operational orchestration, hardware acceptance,
safe temporary-link cleanup, remote retrieval and
validated retention policy.

## 2026-12-29 — Persistent archive retry scheduling

**Decision:** Use configurable exponential backoff for
transient archive execution failures. Retain manual review
states and detect backward clock changes.

**Schema:** Catalog version 5 adds archive_retry_state
with a composite relationship to archive journal events.

**Evidence:** 1329 automated tests passed. Historical
version 4 migration preserved all existing catalog rows.
A deferred retry state survived database reopening.

**Open:** Transactional retry updates, bounded scheduling,
periodic execution and operational clock validation.

## 2026-12-29 — Bounded archive scheduler

**Decision:** Execute one transition per selected archive
operation during each bounded scheduling cycle.

**Safety:** Exclude deferred and suspended operations,
serialize cooperating scheduler cycles using a catalog
directory lock, require a verified destination volume
and stop when execution outcome persistence fails.

**Default limits:** Five operations per cycle and a soft
15-second time budget between operations.

**Evidence:** 1402 automated tests passed. Two real 4K
recordings completed an integrated scheduling benchmark
with eight persisted attempts and successful simulated
interruption recovery.

**Open:** Automatic recording discovery, service
configuration, physical SSD acceptance, hardware power
interruption and endurance validation.

## 2026-12-30 — Coordinated storage orchestration

**Decision:** Execute existing archive work before
preparing new recordings within a bounded storage cycle.

**Default limits:** Twenty pending operations, five
execution steps, five preparation attempts and a
soft thirty-second total cycle budget.

**Safety:** Share a catalog directory lock throughout
the cycle and prohibit backlog expansion at warning
capacity or unavailable destination volumes.

**Evidence:** 1527 automated tests passed on Noctua.
Four coordinated cycles completed two real recording
archives and prepared two further reservations.

**Open:** Operational service configuration, persistent
cursor restoration, SSD acceptance and hardware validation.

## 2026-12-30 — Persistent discovery continuation schema

**Decision:** Store advisory discovery continuation
state in the recording catalog rather than introducing
another database or an external checkpoint file.

**Schema:** Catalog version 6 adds
archive_discovery_state with a composite scope and
foreign keys to the registered storage volumes.

**Safety:** Cursor state does not replace recording
identity, qualification evidence or the archive journal.

**Evidence:** Historical version 5 migration on Noctua
preserved existing data, SQLite integrity and original
recordings.

**Open:** Transactional cursor persistence and
coordinated restart recovery.

## 2026-12-30 — Automatic cursor persistence

**Decision:** Restore and save discovery continuation
inside coordinated storage cycles.

**Safety:** Use the shared catalog lock, transactional
compare-and-set persistence and attempted-candidate
verification before advancing the cursor.

**Failure handling:** Stop the cycle when persistence
cannot be verified. Retain committed archive work for
subsequent recovery.

**Evidence:** Four integrated cycles restored persistent
progress and completed two real recording archives.
Original recordings and physical volume protection
remained unchanged.

## 2026-12-30 — Conservative temporary-link cleanup

**Decision:** Separate cleanup authorization, physical
link removal and durable completion verification.

**Safety:** Require an independently registered archive
with matching physical content and publication evidence.
Never treat an unauthorized missing temporary link as
successful cleanup.

**Evidence:** Five physical cleanup decisions passed.
Hard-link removal preserved recording content and inode
while changing ctime. Original recordings were preserved.

**Open:** Persistent cleanup authorization, completion
evidence and recovery after interruption.

## 2026-12-30 — Persistent cleanup state schema

**Decision:** Introduce catalog schema version 7
with a dedicated archive_cleanup_state table.

**Safety:** Bind cleanup authorization to the archive
operation, publication event and registered location.
Preserve the historical publication evidence.

**Evidence:** Historical version 6 migration preserved
all existing rows, including discovery continuation
and archive retry state. SQLite integrity verified.

**Open:** Transactional authorization, durable cleanup
completion and restart recovery.

### 2026-12-30 — Transactional archive cleanup completion

Cleanup authorization must be persisted before temporary
archive link removal.

Cleanup completion requires verified physical evidence,
successful durability synchronization and an atomic catalog
update.

Historical publication evidence must remain immutable.
The updated archive location must reflect the legitimate
ctime change caused by hard-link removal.

Original recordings must remain untouched.

### 2026-12-30 — Persistent cleanup continuation

Store cleanup rotation independently for each destination volume.

The cursor references a historical archive event and is used
only for scheduling. It must never authorize physical removal.

The cleanup executor must independently verify authorization,
volume identity and physical evidence before any removal.
