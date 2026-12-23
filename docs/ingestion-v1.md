# Ingestion V1 — architecture and bench evidence

## 2026-12-13 — Accepted design (not implemented)

The project owner approved a lightweight, single-camera ingestion architecture. Umbra retains native acquisition and FTPS delivery; RTSP remains available for live viewing and fallback. No custom animal AI, Docker or database server in V1.

Components: FTPS log reader, log parser, transfer manager, file validator, media inspector, SQLite storage and ingestion orchestrator. Use Python standard library (re, dataclasses, pathlib, sqlite3, unittest), with inotify_simple as a candidate dependency, FFprobe, selective FFmpeg checks and eventual systemd supervision. Keep existing camera monitor independent.

Persist log events and checkpoints atomically from early development. Track each transfer attempt separately from file identity and media inspection. Use STOR and correlated OK UPLOAD/FAIL UPLOAD as primary server evidence; PID, account, client, path and session context support correlation. Do not equate PID with a permanent session ID. Missing or ambiguous evidence remains UNKNOWN; timeout alone never implies success. File stability, closure and byte counts are complementary checks. Preserve originals and suspect files; no automatic deletion or repair. Probe media separately from full decode; measure resource costs before choosing decode frequency.

## Bench observations — 2026-12-13

- Successful PID 1247: STOR 13:44:46, OK UPLOAD 13:45:43, 50,516,144 bytes, 226 confirmation and normal QUIT.
- Historical failed PID 4572 (11 December): STOR 16:16:57, FAIL UPLOAD 16:26:57, 36,562,343 bytes, followed by 421 Data timeout. Reconnect. Sorry. Exact inactivity duration remains unknown; the 600-second elapsed interval is not a universal timeout.
- Local logrotate policy: weekly, four archives, create 640 root adm, missingok, notifempty. Global compression and date suffix options commented out. No copytruncate observed in the two inspected files.
- Timer/service ran successfully at 14:02:55 CET. Before/after listings show active inode 4893 renamed to .1, previous .1 inode 2311 renamed to .2, new active inode 1699. New .1 remains root:adm 640 and operator read without sudo succeeded; old .2 remains root:root 600.
- PID 2071 STOR at 14:02:29 and OK UPLOAD at 14:03:29, QUIT at 14:03:30 all appear in archived .1. New active log begins with CONNECT at 14:03:30; PID 2161 STOR 14:03:31 and OK UPLOAD 14:04:29. This strongly supports late writes to the renamed log after rotation; exact rename instant was not independently timestamped.
- New connection uses different PIDs for CONNECT, OK LOGIN and STOR; STOR and terminal outcome share PID in observed examples.
- Incoming storage resides on root partition /dev/mmcblk0p2: 235 GiB total, 207 GiB available, 9% used at observation.

## Recovery design

Track log generation/device/inode and byte offsets; account for inode reuse and partial lines. Revisit readable archives as well as current log, including late writes, and flag inaccessible archives or evidence gaps. Do not assume EOF means a rotated log is finished. Reconcile startup and periodically; use filesystem notifications as hints, not sole truth. Dedicated least-privilege service access and power-loss recovery remain unqualified.

## Development gates

1. Parser and synthetic/redacted fixtures: STOR, OK, FAIL, response codes, malformed/unknown lines.
2. Persistent model and SQLite transactions, idempotent replay.
3. Correlation including retries and ambiguous matches.
4. File identity, size and stability checks.
5. FFprobe and measured selective decode policy.
6. Live reader, filesystem monitoring and periodic reconciliation.
7. Rotation/restart integration tests and archive permissions.
8. systemd deployment and measured CPU/RAM/I/O/storage performance.

Acceptance requires no false success or duplicate logical index entries in tested scenarios, documented recovery and evidence gaps, original preservation and reproducible unit/integration tests. Initial active-work estimate 25–41 hours, excluding endurance and SSD integration.

No code or configuration changes were made during the preparatory investigation. Automated rotation handling and ingestion are not validated. Actual session duration is not yet confirmed.

## 2026-12-13 — Parser implementation checkpoint

Implemented on feature/ingestion-v1 (operator commits e2fd128 and fb34331): parse_header, parse_stor, parse_upload, parse_response and parse_line. All recognized event types expose an event field. Standard library only. Operator reported 26 passing unittest methods (11 monitor, 15 parser); earlier 23-test run visibly passed in 0.009 s. Real current-log scan processed 513 lines: 209 FTP_RESPONSE, 19 STOR, 19 UPLOAD and 266 unrecognized. Separate marker audit returned MISSED: 0 in both active and .1 logs for STOR, OK UPLOAD and FAIL UPLOAD. This checks recognition, not correlation or file integrity. Malformed speed 59..51 initially raised ValueError; corrected pattern rejected it and abc in manual and regression tests. No independent rerun by reviewer.

Known limitations: header requires username and does not validate timestamps; unsupported and malformed lines both return None; extreme numeric values and atypical reply formats remain unqualified. CWD context is not parsed. No durable storage, continuous reading, correlation or automatic rotation recovery yet. The initial parser milestone is tested only within observed scope.

## Historical design gate — SQLite (proposal before implementation)

Start with a local database via Python sqlite3, no database server. Proposed first tables: log_sources (durable generation identifier and source identity metadata), log_events (source generation plus byte offset unique, structured fields and relevant raw evidence), log_checkpoints (next unread byte offset per generation). Keep transfer_attempts and media_files as separate subsequent entities, with separate server transfer outcome and media inspection state. A PID or filename alone must not be a unique transfer key. Store raw timestamp and explicit time-zone interpretation separately; do not assume UTC. Preserve unparsed candidate evidence and flag gaps. Insert event and advance checkpoint in the same transaction, only after complete lines; repeated replay must not duplicate events. Never advance past unread or unrecorded critical evidence. Use temporary databases for tests, parameterized SQL, explicit transaction boundaries and foreign keys. Evaluate journal mode and durability with measurements before deployment. No live database path or retention policy approved yet.

First acceptance tests: schema creation/reopen, insert/read, replay of identical source position, distinct identical text at different offsets, rollback of event and checkpoint together, persistence after reopen. Power-loss durability, rotation identity and resource cost require subsequent integration tests.

## 2026-12-13 — Numeric hardening and SQLite Store implementation

Implemented on feature/ingestion-v1 (parser commit 2da3430; SQLite commit 11afa2a). Parser rejects failed numeric conversions, values above signed SQLite INTEGER maximum and non-finite speeds. SQLite 3.46.1 observed on Noctua. The store implements log_sources, log_events and log_checkpoints; source identity is device/inode/generation, with latest path updated on registration. Event identity is source_id plus byte_offset. Foreign keys are enabled. Sequential store_event writes the event and advances the checkpoint in one transaction; exact raw-line replay is ignored, gaps, overlaps, conflicting content and incorrect UTF-8 byte lengths are rejected. Unrecognized lines are retained as UNPARSED. Checkpoint update times are UTC; raw log timestamps are not yet normalized.

Operator bench validation: 51 passing unittest methods (11 monitor, 16 parser including eight numeric subcases, 24 SQLite). Tests cover source rename simulation, generation reuse, idempotence, foreign keys, rollback via injected checkpoint failure, mixed events and disk close/reopen persistence. Remote code and SQLite tests reviewed; tests not independently rerun. No power-loss qualification claimed.

Next: implement a single-writer binary Log Reader, complete-line boundaries, lossless encoding policy, actual source-generation detection and late writes after rotation. Evaluate raw log sensitivity (including FTP credentials), permissions, retention, schema versioning, storage and durability before deployment. Explicit transaction ownership and concurrent writers remain unqualified; no production database location selected. Transfer correlation and media validation remain separate future components.

## 2026-12-20 — Log ingestion pipeline implementation and bench qualification

**Status:** Implemented through a4ff8db on feature/ingestion-v1; operator reported 102 passing tests. Initial real-log continuous ingestion and process recovery observed on Noctua. Not a complete transfer/media ingestion or field deployment.

### Implementation

- `log_reader.py`: binary incremental complete lines, byte offsets, 64 KiB provisional limit (including newline), strict UTF-8. Invalid encoding or oversized lines raise a source error at the last committed checkpoint; no lossy replacement or skip. The anchor compares the final stored line and offset against the opened file before resuming; size checks detect shrinkage below the checkpoint. A lightweight consistency check, not an absolute file fingerprint.
- `sqlite_store.py`: latest generation and last-line lookups; existing atomic event/checkpoint transactions retained. New device/inode pairs register generation 1; known pairs select latest registered generation. Mismatches reported, never automatically reset. Reused inodes with coincident anchors/zero checkpoints or changes outside the anchor remain ambiguous. Avoid path updates when unchanged.
- `log_scanner.py`: numbered uncompressed archives in descending numerical order and active log last; isolate per-file OSError/ValueError; report unsupported formats, inaccessible/missing paths. SQLite errors propagate. Archive order is not guaranteed event chronology; older files can receive late writes. Reopen files each pass; missing archives between passes or retention expiry not tracked durably.
- `log_runner.py`: serial periodic scan, configurable positive finite delay (5 s provisional), one-shot mode, transition-based reporting. Delay follows scan, so start-to-start includes scan duration; a growing source has no per-cycle work bound yet. Repeated same path/error not logged each cycle; errors not yet persisted.
- `ingestion_cli.py`: required database path, optional log path, interval, one-shot flag; cooperative SIGINT and SIGTERM at scan/wait boundaries; exit 0 normal termination (including reported source-local issues), 1 handled critical failure, 2 invalid arguments. Private umask for CLI-created files. Single-writer use assumed, not enforced across processes. Camera monitor independent.

### Natural rotation on Noctua

Device 45826. logrotate.service succeeded, start and exit 2026-12-20 13:54:42 CET; service timestamp is not an independently measured rename instant.

| Before | Inode | Bytes | After |
| --- | ---: | ---: | --- |
| vsftpd.log | 1699 | 53,561 | vsftpd.log.1 |
| vsftpd.log.1 | 4893 | 349,111 | vsftpd.log.2 |
| vsftpd.log.2 | 2311 | 64,024 | vsftpd.log.3 |
| New file | 732 | 0 | vsftpd.log |

Active, .1 and .2 root:adm 640; .3 root:root 600. Actual scan reported PermissionError for .3 and continued with readable files. No forced rotation or permission change; Runner was not yet executing during natural rotation.

### Real-log and recovery measurements

| Experiment | Observation |
| --- | --- |
| Initial memory scan | .2: 3,343; .1: 513; active: 0; .3 inaccessible; total 3,856 |
| Immediate memory replay | 0 new lines, .3 still inaccessible |
| Event-type counts | 1,570 FTP_RESPONSE; 143 STOR; 2,001 UNPARSED; 141 OK UPLOAD; 1 FAIL UPLOAD |
| Three-minute polling, memory | 81 new rows across three lots: 33 FTP_RESPONSE, 3 STOR, 42 UNPARSED, 3 OK UPLOAD |
| Temporary persistent DB first scan | 4,018 rows; 0.390 s; 811,008 bytes (792 KiB) after close; PID 3670 |
| Persistent DB reopened | PID 3699; 4,018 before, 23 new, 4,041 after; 0.006 s; quick_check ok |
| Idle SQL updates before/after optimization | 0 new lines both times; total_changes delta 3 then 0 |
| Manual CLI SIGINT | 15:09:14.928–15:11:34.957 CET; 28 cycles, 50 new rows, exit 0; inaccessible archive warning once |
| Manual CLI SIGTERM | 15:13:03.881–15:13:18.884 CET; 3 cycles, 4 new rows, exit 0 |
| Manual CLI SIGKILL and restart | exit 137, then integrity_check ok, foreign_key_check empty, 4,126 rows before/after, 0 duplicate source positions |
| Targeted transaction interruption | Linux child killed after INSERT and before checkpoint update; rollback left first row/checkpoint unchanged, replay committed second row exactly once; synthetic files |
| CLI running during simulated rotation | Separate process, real temporary files, rename while old writer holds descriptor, new active file and late append; three exact expected rows, two sources and exit 0 |

Single bench measurements, not endurance or electrical measurements. Ingestion time differs with data volume and cache state. total_changes measures SQL rows, not disk writes. Counts do not establish completeness, pairing or media integrity; inaccessible history remains a known evidence gap. Actual SIGKILL on the real-log CLI likely occurred between cycles; targeted in-transaction kill used a synthetic fixture. Process failure is not physical power failure.

### Reproduction

Run `python -m unittest discover -s tests -v` from repository root in the active Python environment. See [test inventory](../tests/README.md).

Safe manual example with a private temporary directory and synthetic input:

```bash
TEST_DIR=$(mktemp -d /tmp/shadefeed-ingestion.XXXXXX)
printf 'first\n' > "$TEST_DIR/test.log"
python -m src.wildlife_station.ingestion.ingestion_cli \
    --db "$TEST_DIR/ingestion.db" --log "$TEST_DIR/test.log" --once
```

Second invocation should ingest no new lines if fixture unchanged. For real bench logs, specify `--log /var/log/vsftpd.log` (default) only with authorized read access and private disposable DB; never commit/export raw logs or DB. Raw FTP debug logs may contain sensitive fields. After experiments, stop all processes, remove only the explicitly created temporary DB and synthetic log, and remove the now-empty directory. No production DB location, retention or service account selected yet.

### Next development gate (proposal)

Build a transfer manager consuming persistent log events, with durable processing cursor and separate attempt records. First agree correlation rules: match STOR/terminal UPLOAD cautiously using PID, account/client/path context and source chronology, handle missing and ambiguous evidence separately, retain retries as distinct attempts and avoid falsely inferring success. Do not equate event count or server-reported OK with decoded/validated media. Design deterministic fixtures, test unmatched/duplicate/late/out-of-order and restart cases, then integrate size/closure and media checks. Generation ambiguity, evidence-gap tracking, per-cycle work bounds, raw-log policy, least privilege and actual live-service rotation/power-cut qualification remain open before production.

## 2026-12-20 — Transfer correlation, expiry, integrated runner and file resolver

**Status:** Implemented on feature/ingestion-v1 through c12bbbe; operator reported 171 passing tests. Short real bench observations and synthetic integration tests only; no field or systemd deployment.

### Implementation and evidence

- `transfer_manager.py`: bounded-batch prototype, match STOR and UPLOAD by source ID, same PID, username, client IP, byte-offset order and configured FTPS directory/name. Ambiguity and missing context remain UNKNOWN; unmatched results retained. 221/421 session end marks unresolved attempts UNKNOWN. Retry attempts use distinct STOR IDs. Cross-source matching, full session identity and CWD interpretation remain unresolved.
- `transfer_store.py`: transfer_attempts, unmatched_outcomes, unmatched_candidates, transfer_cursor tables; foreign keys, state checks, unique outcome event, fixed configured directory. Process increasing event IDs in transactional lots (default 500); state and cursor commit together. Event ID is insertion order, not global chronological order. Cursor must be caught up before expiry. Separate from raw event checkpoint transaction; one writer assumed. Current state only, no full transition audit; no schema migration or retention policy yet.
- `transfer_expiry.py`: monotonic observation timers, provisional 600 s, grace resets on process restart or loss of source eligibility/backlog. Expiry means UNKNOWN, not failure; late results may reopen expired attempts only when unambiguous. Explicit session closure or ambiguity closes that eligibility. Expired candidates can accumulate; PID reuse and duplicate terminal events remain risks requiring further qualification. No extrapolation to months-long operation.
- `log_runner.py` / `ingestion_cli.py`: opt-in `--transfer-directory /incoming`, `--transfer-timeout 600`, `--transfer-batch-limit 500`; default retains log-only mode. Each cycle scans logs, correlates one bounded lot, observes only successfully scanned source IDs. `--once` handles a single cycle/lot, not necessarily all backlog. Existing scanner work itself is not bounded per cycle.
- `file_resolver.py`: logical flat-directory mapping of absolute UPLOAD paths and observed bare STOR filenames to the configured incoming root; reject invalid, noncanonical and outside paths; MP4 extension is a candidate filter, not validation. No file identity/readability, symlink, closure, size, overwrite or media checks implemented by resolver. Configuration root assumed trusted.

| Experiment | Observation |
| --- | --- |
| Initial real-data correlation | 153 STOR, 152 terminal outcomes, all 152 matched within readable snapshot; 151 SUCCESS, 1 FAILED, 1 pending; zero unmatched. Not independent proof of correct pairing across all scenarios. |
| Persistent first batch processing | 4,126 events, nine lots (8 x 500 + 126), 0.139 s; transfer rows and unmatched outcomes identical to prototype; DB 864,256 bytes after close; idle replay 0 and SQL row changes 0; quick_check ok. |
| Real incremental reopen | First idle reopen unchanged; then 50 and 4 new events, each measured at 0.001 s rounded; cursor 4,126 -> 4,176 -> 4,180; attempts 153 -> 155 -> 155; second pending transitioned to SUCCESS while original remained pending. |
| Historical missing outcome | Event 670, STOR 9 December 18:37:40, subsequent 150 only in same source/PID; file exists, 19,104,570 bytes, mtime 18:37:58; FFprobe 24 s, two streams, probe score 100; video-only FFmpeg decode exit 0 (real 13.499 s, user 23.824 s, sys 0.129 s), approximately 1.77 core-equivalents average; audio not decoded, no transfer-completeness or power measurement. |
| Simulated expiry on real-data copy | 0 and 599 s pending, 600 s UNKNOWN, 601 s no further expiration; original opened read-only; integrity_check ok. |
| Real integrated CLI | 17:07:39.032–17:18:39.163 CET, timeout sends SIGTERM after 660 s, 132 cycles; 17:17:39.152 one expiration; exit 0. .3 PermissionError isolated. No new lines reported during this run. Reopened DB: 155 attempts = 153 SUCCESS, 1 FAILED, 1 UNKNOWN (670), integrity_check ok, foreign_key_check empty. |
| Incoming inventory | 167 regular readable entries (164 MP4, 3 TXT), 8.235 GiB at snapshot, no symlinks or subdirectories observed. Inventory and logical resolver are not file-level qualification. |

### Clock discontinuity investigation

153 observed successful pairs had wall-clock median 59 s, minimum 1 s, mean 1,109.22 s and maximum 159,505 s; the next highest was 129 s. Adjacent events 2528–2531 in source 1/PID 1136 contain STOR/150 dated 11 December 17:15:34 and OK UPLOAD/226 dated 13 December 13:33:59; filename indicates 13 December 13:33:01, 50,849,476 bytes, reported speed 0.31 Kbyte/s. The operator reported disconnecting between 11 and 13 December sessions. A system clock correction is strongly supported, but no retained system journal directly confirms the 13 December correction. On the 20 December boot, journal initially displayed 13 December, then systemd-timesyncd reported initial synchronization to 20 December 13:08:36 CET at 34.49 s monotonic since boot. Thus wall timestamps and derived transfer speed/duration cannot be assumed reliable. Preserve original timestamps, distinguish monotonic elapsed time and civil time trust, qualify RTC/backup power and offline timestamp reliability separately before deployment. Do not silently normalize historical values.

### Reproduce integrated bench monitoring

Use authorized logs and a private disposable DB; never commit it. The CLI must run from repository root in active venv, one writer at a time:

```bash
python -m unittest discover -s tests -v
timeout --preserve-status --signal=TERM --kill-after=20s 660s \\
  python -m src.wildlife_station.ingestion.ingestion_cli \\
    --db "${SHADEFEED_TEST_DIR:?}/ingestion.db" \\
    --transfer-directory /incoming --interval 5 \\
    --transfer-timeout 600 --transfer-batch-limit 500
```

Operator reported 171 passing tests; see [test inventory](../tests/README.md). Live synthetic CLI test verified expiry and late success with actual monotonic time and 0.3 s test timeout. No independent test rerun, physical power failure, long-term performance, live-service rotation, automatic file/media validation or animal AI claimed. Next gate: inspect local files without modifying originals, validate identities/size/stability, reconcile retries and missing/overwritten files, automate metadata and selective decode; persistent recording index, retention, safeguards and deployment remain pending.


## 2026-12-22 — Physical/media qualification and bounded engine (bench checkpoint)

### Implementation

- `file_snapshot.py`: immutable device/inode/size/mtime_ns/ctime_ns identity, regular-file-only read-only descriptor inspection with no-follow and before/after checks. `file_size_check.py`: MATCH/MISMATCH/UNKNOWN independent of transfer status. No cryptographic content identity implied.
- `media_probe.py`: bounded FFprobe metadata extraction. `media_decode.py`: selective deep FFmpeg checks; use native timing (passthrough frame mode and demux encoder time base) to avoid the observed null-output timestamp rounding false failures. Before/after snapshot checks and no original modifications.
- `qualification_policy.py` / `qualification_runner.py`: WAIT, REVIEW, PROBE or PROBE_AND_DECODE based on readiness, transfer evidence, byte count and optional sampling; result statuses WAIT/RETRY/REVIEW/METADATA_OK/DECODE_OK. Successful metadata inspection is not equivalent to full decode or original completeness.
- `qualification_store.py`: append-only SQLite result history with file fingerprint, evidence references, action, version and nested JSON. `qualification_cache.py`: latest record only, exact fingerprint/context/plan/version and explicit SUCCESS or FAILED evidence; no reuse for NO_LOG/UNKNOWN/AMBIGUOUS/IN_PROGRESS or negative results.
- `file_stability.py`: monotonic observation; provisional 15 s unchanged, maximum gap 60 s; reset on change, disappearance, interruption or time regression. Stability is not proof of transfer closure.
- `transfer_evidence.py`: read-only index restricted to configured camera account/directory; active transfer precedence, ambiguity and unmatched outcomes handled conservatively, lookup blocked when correlation cursor lags stored events. Cursor equality does not prove that inaccessible log files or unobserved writes are absent.
- `qualification_engine.py`: opt-in standalone cycles with explicit caller-supplied log readiness, maximum 4 new qualifications and 1 deep qualification per cycle, sequential execution, rotating order, 60 s retry delay, in-memory review/retry suppression. Automatic work currently requires terminal FTP evidence; uncertain stock is retained for separate recovery. No continuous log-runner integration yet; synchronous decode can block a cycle.

### Real stock evidence (camera disconnected)

| Observation | Result |
| --- | --- |
| Disk inventory | 164 MP4, 3 TXT; no empty videos; 8.235 GiB video |
| Accessible log reconstruction | 4,180 events; 153 SUCCESS (one non-video), 1 FAILED, 1 IN_PROGRESS; .3 inaccessible |
| File evidence / sizes | 152 SUCCESS/MATCH; 1 FAILED/MATCH; 1 IN_PROGRESS/UNKNOWN; 10 NO_LOG/UNKNOWN |
| Metadata sweep | 164/164 OK, HEVC 3840x2160, AAC, median duration 64 s, total 197.63 min |
| FFprobe time | 23.804 s total; median 0.141 s; maximum 0.183 s |
| Historical failed / unresolved clip sample decode | 23.124 s / 13.465 s (initial tests); decodability is not FTPS success or full event coverage |
| Timestamp diagnostics | Two false null-muxer DTS failures corrected by native timing; rerun 31.342 s and 31.619 s, OK; input packet diagnostics found no missing PTS/DTS, repeated/decreasing DTS, or duplicate PTS in those samples |
| Persisted four-case sample | METADATA_OK, DECODE_OK, DECODE_OK, WAIT; 54.386 s; integrity OK; no FK violations |
| Cache four-case lookup | 2 hits, 2 misses; 9.313 ms; zero SQL row changes |
| Real stability scan | 164 stable after 15.037 s, 0 errors; ~7–11 ms scan |
| Growth simulation | Stable after 15.001 s unchanged, total 25.005 s |
| Evidence index and scan | 155 paths; build 0.026084 s; total 0.039491 s; 0 row changes |
| Five engine cycles | 8 new records; active cycle ~0.457 s; 20.988 s elapsed |
| Subsequent stock catch-up | 143 new records, 40 cycles, 211.711 s; 155 total history rows (152 METADATA_OK, 2 DECODE_OK, 1 WAIT) |
| Idle engine cycle | 153 cache hits, 0 new qualifications, 0 row changes, 0.046 s |
| New Python process | Four observations; final cycle 153 cache hits, 0 new qualifications, 0 row changes, 0.044764 s |

The 155 history rows are not 155 distinct accepted videos: a NO_LOG sample was previously decoded and remains excluded from automatic cache reuse, and the historical IN_PROGRESS sample has a WAIT record. Final automatic stock state: 153 reusable qualifications, 10 unconfirmed, 1 waiting. Original files untouched, temporary SQLite outside Git. Operator reported 349 passing tests; no independent rerun on Noctua. No measured electrical savings. The 22 December tests are not live FTP acquisition, sustained endurance or physical reboot evidence.

### Remaining integration work

Define persistent retry/review scheduling and uncertain-file recovery without claiming missing evidence proves completion. Integrate with fresh log scans and source health, manage concurrent arrival and file changes, separate long decoding from log collection, bound history/index growth and retention, verify restart/power loss, live rotations and dedicated least-privilege permissions. Deploy systemd only after live integration/endurance validation. Native animal-event filtering, energy sizing and field deployment remain separate open work.


## 2026-12-22 — Persistent retry policy and controlled offline recovery (18:51 checkpoint)

- `qualification_retry.py`: read-only latest matching history with same physical identity, evidence/reference/size, plan/reason and version. Durable REVIEW hold and suspension after three consecutive matching RETRY records. Monotonic 60 s cooldown after retry; fresh safety delay after a process restart. Context change/version change allows requalification. Positive non-cacheable suppression is still process-local; explicit operator review/resume workflow remains to be implemented.
- `qualification_recovery.py`: separate cache for latest DECODE_OK result with exactly matching NO_LOG or UNKNOWN evidence and context; no metadata-only reuse. `QualificationEngine.run_cycle(recovery_only=True, offline_confirmed=True, logs_ready=True)` is an explicit operator-confirmed offline mode. It preserves FTP evidence, skips successful/failed terminal transfers, holds IN_PROGRESS, does not automatically recover AMBIGUOUS, resets observations on mode change, and uses the same budgets and retry gate. Normal mode does not consult the recovery cache. Offline status is asserted by operator, not sensed automatically.
- Operator reported 399 passing unittest methods; tests use synthetic inputs and mocked media results for engine integration; no independent rerun on Noctua. Real stock recovery: 16 cycles, 9 new qualifications, 353.534 s, 155 → 164 history rows, final 10 recovery cache hits, 1 waiting, integrity_check OK and foreign_key_check empty.

| FTP evidence | Media qualification | Stock count |
| --- | --- | ---: |
| SUCCESS | METADATA_OK | 152 |
| FAILED | DECODE_OK | 1 |
| NO_LOG | DECODE_OK | 10 |
| IN_PROGRESS | WAIT | 1 |

163/164 positive at their recorded qualification level; 152 metadata-only and 11 deeply decoded. NO_LOG remains NO_LOG and FAILED remains FAILED. These results supersede the earlier stock qualification counts only for the explicit offline recovery checkpoint. Normal cache still has 153 reusable results. All ten NO_LOG videos passed deep decoding; one old IN_PROGRESS attempt remains intentionally held. No proof of original clip/event completeness; no live acquisition or electrical consumption measurements.

**Next:** Connect fresh log scanning/source eligibility to bounded qualification; isolate long jobs, implement documented operator review/reset and safe pending transfer handling; test concurrent FTP and rotation, persistent restart and real power loss, permissions, retention, indexing growth, systemd and endurance. Field AI filtering, networking and power design remain separate work.


### Documentation deliverable after continuous integration

When the continuous ingestion architecture is implemented and bench-validated, produce three English-labeled visual diagrams for GitHub: (1) a complete module/data-flow architecture, including FTPS logs, file inspection, transfer correlation, qualification decisions, retry and offline recovery, cache, storage and orchestration; (2) a qualification decision tree; (3) a chronological sequence diagram from Umbra recording to persistent qualification. Verify the diagrams against the actual code and distinguish implemented/bench-tested components from pending work. Provide maintainable Mermaid sources and a zoomable SVG overview, linked from the ingestion documentation and README. Delivered on 23 December: [three Mermaid diagrams](ingestion-architecture.md) and [zoomable SVG overview](ingestion-architecture.svg).


## 2026-12-23 — Concurrent ingestion and supervised operation

See [architecture diagrams](ingestion-architecture.md) and [systemd installation and validation](ingestion-systemd.md).

### Implementation and real bench evidence

- Bounded log cycles report source health, catch-up and readiness; qualification waits for complete discovered-source processing. Separate qualification worker/connection isolates the long decode from FTP collection. Worker reports are queued rather than overwritten; overflow is explicit. Concurrent CLI supervises both loops and stops cleanly.
- Historical archive access restored on Noctua (root:adm, 0640 for .3). Reconstruction: 4,802 events, 174 SUCCESS, 1 FAILED, 2 IN_PROGRESS, 0.724 s; idle replay and row changes zero; integrity OK and no foreign-key violations. This does not establish a general rotation or permission policy.
- Sequential coordination: 12 metadata qualifications in six cycles (28.212 s). Concurrent isolated FAILED sample: DECODE_OK in 23.162 s, with four FTP cycles during qualification; total 40.033 s; database checks passed. Temporary copies removed.
- Live Umbra test with moving foliage: five new clips observed. One completed file had 50,193,454 bytes matching the successful outcome and METADATA_OK. Another, initially IN_PROGRESS without qualification, later became SUCCESS and received exactly one METADATA_OK row. Controlled concurrent CLI run: 24 cycles, clean exit.
- Persistent systemd service initialized 4,937 log lines, blocked qualification during backlog, and reached 169 stable files, 167 reusable results (166 METADATA_OK, 1 DECODE_OK), 2 waiting, no new work/cache misses on idle at 14:07:18. Metadata-only qualification is not a full decode or proof of original transfer completeness.
- Controlled restart at 14:11 and idle SIGKILL at 14:13: service recovered, 167 records preserved, integrity OK and foreign-key check empty. Automatic boot at 14:16:30; by 14:16:55, 169 stable, 167 cache hits, 2 waiting, zero new qualification and errors. At 14:21:19 all three services active, ingestion PID 1120, NRestarts=0. Database checks were performed before reboot, not repeated in this output.
- Operator reported 442 passing unittest methods (43 added since 399); no independent hardware test rerun by reviewer.

**Remaining:** historical waiting attempts and operator review/reset, overwrite and rotation policy, active-job interruption and physical power failure, dedicated least-privilege service account, recording index/retention, storage integration and 72-hour endurance. Animal-only detection, power and field validation are separate stages. No automatic deletion or field autonomy claimed.


### Additional closure checks — 23 December

- Both historical attempts expired naturally to UNKNOWN after the observation timeout (start event IDs 621 and 1292). The operator disconnected Umbra, stopped ingestion, made a consistent SQLite backup checked for integrity, and ran explicit offline recovery against the persistent database. Both files reached DECODE_OK via PROBE_AND_DECODE, two new records, 46.636 s. The FTP evidence remained UNKNOWN; no fabricated terminal outcomes. Integrity OK, no foreign-key violations. 169 total qualified files: 166 metadata-only and 3 deep-decode results. Ordinary online qualification still treats the two UNKNOWN transfers as unconfirmed by design; offline recovery history remains separate.
- Active-decoding interruption test: fresh isolated database and copies of actual FTP logs/one FAILED sample video; concurrent CLI launched as a private process group. FFmpeg was observed running, then the test group received SIGKILL. Exit -9, zero qualification records, SQLite integrity OK and no foreign-key violations. Relaunch completed exactly one FAILED/PROBE_AND_DECODE/DECODE_OK record; clean shutdown, integrity OK and no foreign-key violations. Total 35.285 s; temporary copies removed. The production database and running service were not the targets. This was an interruption during decode, not during the result transaction or an electrical power loss.
- Independent reviewer rerun of the published 442 unittest methods against copied repository Python sources on Linux/Python 3.12.16: all passed in 5.884 s. Real-device observations remain operator-reported.
