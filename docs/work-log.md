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

**Cumulative recorded work time:** 48 min confirmed + 3 h 33 min 46 s reconstructed = 4 h 21 min 46 s recorded/reconstructed. This is not the total time invested since project inception.

Reconstructed times use conversation message timestamps in Europe/Paris, not a stopwatch. On 13 December the explicit snack-break request and resumption bound a 7 min 03 s pause, excluded from the total; the final push confirmation bounds the end. Other idle intervals are not measured.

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
