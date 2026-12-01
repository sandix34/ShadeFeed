# Umbra native recording and FTPS validation — 2026-11-29

## Objective
Validate camera-native event recording and encrypted delivery to Noctua without custom RTSP recording.

## Observed configuration
- Reolink RLC-811A (Umbra), Raspberry Pi (Noctua), vsFTPd 3.0.5.
- Explicit FTPS on TCP 21, PASV, unencrypted FTP disabled in camera settings.
- Remote directory: incoming; automatic date subfolders: Off.
- Upload: Video; resolution: Clear; FTP Postpone: 15 seconds; Overwrite File: No (observed settings, not independently qualified).
- Local destination: /srv/shadefeed/umbra/incoming.
- Device > Audio > Record Audio: enabled after initial silent recording.

## Test results
| Test | Evidence | Result |
| --- | --- | --- |
| Authentication and encrypted transfer | AUTH TLS, 230 Login successful, PROT P, PASV | Pass |
| Camera test upload | OK UPLOAD, 226 Transfer complete, 78-byte text file | Pass |
| Native video delivery | MP4 files present in incoming | Initial pass |
| Video integrity | FFmpeg full decode with -xerror, exit 0 on first clip | Pass for tested clip |
| Video playback | Operator viewed first clip in VLC | Pass |
| Audio acquisition | After enabling Record Audio, non-silent signal measured and operator confirmed audible playback | Pass |

First clip: 57.984 s, approximately 46.1 MB, HEVC 3840 x 2160, approximately 25 fps, AAC mono 16 kHz at 64 kb/s. Container creation_time 2026-11-29T16:08:02Z; visible camera overlay and filename use local time. Absolute clock accuracy and packet timestamp continuity are not established.

After enabling audio, two further MP4 files arrived. Latest analyzed clip: 23.36 s, HEVC 4K, AAC mono 16 kHz, 373760 audio samples. Mean volume changed from -91.0 to -36.5 dBFS; maximum from -91.0 to 0.0 dBFS. The latter warrants checking possible peak clipping. Operator confirmed successful audio playback in VLC.

## Troubleshooting
1. Camera error 452: failed to create folder. Server logs showed successful authentication followed by CWD/MKD 026 and server 550 errors at the FTP root. Setting remote directory to incoming and disabling automatic date subfolders resolved the observed failure. Exact reason for the unexpected directory name remains unverified. Do not broaden root write permissions as a workaround.
2. Initial MP4 had an AAC track but mean and maximum levels were both -91 dBFS. Record Audio was disabled. Enabling it resolved the observed silence.

## Reproduction checks
Run on Noctua, replacing the example filename with a completed upload:
```bash
sudo tail -n 40 /var/log/vsftpd.log
sudo ls -lht /srv/shadefeed/umbra/incoming
FILE=/srv/shadefeed/umbra/incoming/Umbra_00_20261129170800.mp4
sudo ffprobe -v error -show_format -show_streams "$FILE"
sudo ffmpeg -v error -xerror -i "$FILE" -f null -
echo $?
sudo ffmpeg -hide_banner -i "$FILE" -vn -af volumedetect -f null -
```
Check transfer completion before processing. Copy a test file for local VLC playback without changing the original. Keep credentials and raw recordings out of Git.

## Remaining qualification
- Confirm detection settings, pre/post-event duration, stationary subjects and repeated triggers.
- Verify file completion handling, duplicate policy, interrupted transfers, restart recovery and storage retention.
- Check clock synchronization, native packet timestamps, audio quality and night behavior.
- Measure resource use and power; qualify SSD, cellular access and endurance before field deployment.
- Retain RTSP live viewing and fallback; prior RTSP timestamp caveats remain open.

Evidence: operator terminal screenshots and playback confirmation during the bench session. No raw media or private screenshots are published. Server installation configuration and firmware revision have not been independently audited.

## Follow-up — 2026-12-01 (SF-NC-001)

At boot, vsftpd failed with status 2/INVALIDARGUMENT at 16:13:16. NetworkManager assigned the configured listening address at 16:13:23. The TLS certificate and private key were present; certificate validity extended to 2027-11-29. Starting vsftpd manually after network availability succeeded. The evidence strongly supports a startup ordering issue, although the exact bind error was not captured.

The vendor unit used `After=network.target`; NetworkManager-wait-online.service was enabled. A systemd drop-in was installed using `sudo systemctl edit vsftpd`:

```ini
[Unit]
Wants=network-online.target
After=network-online.target

[Service]
Restart=on-failure
RestartSec=10s
```

Run `sudo systemctl daemon-reload` and inspect `systemctl cat vsftpd`. With transfers stopped, reboot and check `systemctl is-active vsftpd` and `sudo journalctl -u vsftpd -b --no-pager`. The first reboot passed without manual service startup; a new camera upload arrived and full FFmpeg decode returned 0. Existing recordings were retained. No TLS or listening-address settings were changed.

The network-online target does not guarantee that a specific address is available; repeated boot tests, actual power-loss recovery and interrupted-upload handling remain open. FTP Postpone was subsequently changed from 15 to 60 seconds; see [event validation](umbra-event-validation-2026-12-01.md). This is a follow-up record, not a complete server installation recipe.
