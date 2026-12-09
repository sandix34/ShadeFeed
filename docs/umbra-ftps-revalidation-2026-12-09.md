# Umbra FTPS revalidation — 2026-12-09

## Scope
Restore the bench acquisition chain after replacement of the home router.

## Observations
- DHCP reservations configured for Noctua Wi-Fi and Umbra; SSH alias updated to the new Noctua address.
- VS Code Remote SSH restored; Git fetch and fast-forward pull succeeded.
- vsftpd initially failed with exit status 2; its listen_address still referenced the old LAN address. After editing the local configuration and restarting, systemd reported active (running).
- Umbra FTPS server destination updated; camera connection test succeeded with plaintext FTP disallowed and passive mode selected.
- Five new MP4 files and one event TXT file observed in `/srv/shadefeed/umbra/incoming/`.

## Video quality check
First sample `Umbra_00_20261209170151.mp4`: HEVC, nominal 25 fps, average 350000/13997 fps, time base 1/150000, container duration 125.973 s. Default FFmpeg null-output decode reported two equal-DTS errors (1463 and 1465) from the output muxer; no decoder errors were displayed.

Repeat with video-only mapping, cadence passthrough and native encoder time base:

```bash
sudo ffmpeg -v error -i /srv/shadefeed/umbra/incoming/Umbra_00_20261209170151.mp4 -map 0:v:0 -fps_mode passthrough -enc_time_base 1:150000 -f null -
```

No errors displayed for this sample or `Umbra_00_20261209170353.mp4` with the same options. This supports a timestamp conversion/rounding hypothesis, but does not isolate the responsible option or prove source packet timing is flawless. Exit codes were not separately recorded. Audio was not checked by the video-only repeat. No source files were modified.

## Decision and limitations
Retain native FTPS acquisition and preserve original files. Use the source stream time base (probe each file rather than assume a universal value) for video decode checks. Do not repair timestamps without evidence of a source defect. Two samples passed the revised check; full batch integrity, reboot recovery, event coverage, clock accuracy and endurance remain unqualified. Local network addresses and credentials are intentionally omitted.

Next: ingestion and indexing, including completed-transfer detection and quality status, consistent with the [decision log](decision-log.md).
