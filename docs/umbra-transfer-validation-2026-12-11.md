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
