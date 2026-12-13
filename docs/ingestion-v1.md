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
