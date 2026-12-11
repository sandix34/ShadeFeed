# Umbra FTPS transfer validation — 2026-12-11

## Configuration and method
Native FTPS, passive mode, plaintext disallowed, Clear video, Any Motion, FTP Postpone 1 minute, overwrite disabled. Moving foliage provided sustained motion. Compare maximum file sizes 100 MB and 50 MB. Monitor incoming directory with inotifywait (CREATE, CLOSE_WRITE, MOVED_TO).

## Observations
| Setting | File suffix | CREATE | CLOSE_WRITE | Duration (s) | Bytes |
| --- | --- | --- | --- | ---: | ---: |
| 100 MB | 154449 | 15:44:51 | 15:46:50 | 126.016 | 100128696 |
| 100 MB | 154651 | 15:46:52 | 15:48:52 | 126.016 | 100140692 |
| 100 MB | 154852 | 15:48:54 | 15:50:54 | 126.016 | 100040572 |
| 50 MB | 160712 | 16:07:13 | 16:08:12 | 64.000 | 50756520 |
| 50 MB, interrupted | 161656 | 16:16:57 | Not observed in captured trace | 46.016 | 36562343 |

Times are local. File durations and sizes from ffprobe. The sustained-motion sequence shows automatic rollover without operator intervention; the observed durations are not fixed guarantees. Container creation times for the three 100 MB samples were 14:44:51Z, 14:46:52Z and 14:48:54Z. Frame-level continuity has not been established.

Following the intentional network interruption, a new file was created at 16:19:27. The affected file remained readable and video-only decoding returned 0 using the following check:

```bash
sudo ffmpeg -v error -xerror -i /srv/shadefeed/umbra/incoming/Umbra_00_20261211161656.mp4 -map 0:v:0 -fps_mode passthrough -enc_time_base 1:150000 -f null -
echo $?
```

The time base is specific to the tested stream; probe it for future files. No originals modified.

## Implications
Use CLOSE_WRITE as a candidate-processing signal, not proof of successful transfer. Reconcile stale files and missed events on startup and periodically; distinguish transfer outcome from media decodability. Investigate server transfer logs, retries, duplicate handling and interrupted-file recovery before acceptance. Keep 50 MB as a bench setting, not a finalized field parameter. Audio, exact event coverage, continuity, endurance and energy cost remain unqualified.

See [work log](work-log.md) and [decision log](decision-log.md).

## Second session — FTPS outcome and access qualification

The existing configuration enables `xferlog_enable=YES` and `log_ftp_protocol=YES`. No explicit timeout setting was found. The installed manual documents a default data_connection_timeout of 300 seconds; the observed 600 seconds from STOR to failure is not a measured inactivity interval and its cause remains unresolved.

| Sample suffix | STOR (local) | Outcome time | Outcome | Logged bytes | stat bytes | Video decode |
| --- | --- | --- | --- | ---: | ---: | --- |
| 160712 | 16:07:13 | 16:08:12 | OK UPLOAD | 50756520 | 50756520 | Exit 0 |
| 161656 | 16:16:57 | 16:26:57 | FAIL UPLOAD | 36562343 | 36562343 | Exit 0 |

Both samples have readable metadata. Byte-count agreement and successful video decoding do not establish successful delivery. Fifteen recent outcome lines were all OK UPLOAD; a live follow test displayed another OK UPLOAD at 16:50:30. This is not a full-session success rate.

### Reproduction

```bash
sudo grep -nE 'log|xferlog' /etc/vsftpd.conf
sudo grep '20261211161656' /var/log/vsftpd.log
sudo grep '20261211160712' /var/log/vsftpd.log
man vsftpd.conf | grep -A 8 data_connection_timeout
tail -n 0 -F /var/log/vsftpd.log | grep --line-buffered -E 'OK UPLOAD|FAIL UPLOAD'
stat -c '%n | %s bytes' /srv/shadefeed/umbra/incoming/Umbra_00_20261211160712.mp4
```

### Permissions

Current log is root:adm and readable by the operator without sudo. Incoming directory is umbra_ftp:umbra_ftp mode 750; reference MP4 is mode 640. Initial unprivileged ffprobe failed. Operator added their account to the umbra_ftp supplementary group using usermod -aG and activated it with newgrp. Unprivileged ffprobe then returned duration 64.000000 and size 50756520. No file modes or vsftpd settings were changed. Archived vsftpd.log.1 is root:root and the unprivileged read test failed. Dedicated service permissions, log rotation and access to future files remain to be qualified.

### Ingestion design direction (not implemented)

Correlate STOR and terminal OK/FAIL UPLOAD records by session and path; use filesystem events as supporting signals. Check stable file identity, closure and byte count before processing. Persist transfer outcome separately from media quality. Preserve failed or unknown transfers even when decodable. Never infer success from size, timeout or decode alone. Reconcile startup, missed events, log rotation, retries and duplicate names; use durable checkpoints and idempotent indexing. Do not grant root access to the ingestion service. SQLite is a candidate for persistent state. Full video decoding policy depends on measured energy cost.
