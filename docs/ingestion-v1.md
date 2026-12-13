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
