# ShadeFeed — Work Log

Track operator work sessions separately from technical decisions and unattended recording time. Record confirmed durations only; unknown historical durations are excluded from the cumulative total.

## Session register

| Date | Start (local) | End (local) | Duration | Focus |
| --- | --- | --- | --- | --- |
| 2026-12-09 | Unknown | Unknown | Not recorded | FTPS revalidation after router replacement |
| 2026-12-11 | 15:35 | 16:23 | 48 min | File segmentation and interrupted-transfer investigation |

**Cumulative recorded work time: 48 minutes.** This is not the total time invested since project inception.

## 2026-12-11 — Acquisition and transfer behavior

Session start confirmed by the operator; end based on the last reported test time (Europe/Paris).

- Observed Linux inotify CREATE and CLOSE_WRITE events during native FTPS delivery.
- Compared camera file-size settings of 100 MB and 50 MB. Observed sample durations of 126.016 s and 64.000 s respectively.
- Tested a connection interruption and subsequent file creation. The affected file measured 36,562,343 bytes and 46.016 s; ffprobe read its metadata and the video-only FFmpeg decode check returned exit code 0.
- Practiced filesystem event monitoring, metadata inspection and video decode validation.

**Limitations:** A decodable file does not establish complete event coverage or successful FTPS delivery. CLOSE_WRITE alone is insufficient to establish transfer success, and no CLOSE_WRITE for the affected file was visible in the captured interruption trace. Audio and recovery completeness remain unqualified.

**Next:** Design completed-transfer detection, reconciliation of stale files, integrity checks and metadata indexing while preserving original files.

Related: [Technical decision log](decision-log.md), [9 December revalidation](umbra-ftps-revalidation-2026-12-09.md).
