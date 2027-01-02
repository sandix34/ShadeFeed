---
markmap:
  colorFreezeLevel: 2
  initialExpandLevel: 3
---

# ShadeFeed — Autonomous Wildlife Observation Station

## 1. Mission

### Field observation
- Long-term, low-disturbance wildlife monitoring
- Day and night operation
- Live video accessible remotely
- Protect sensitive observation locations

### Method
- Observe
- Test
- Measure
- Document
- Improve
- Deploy only after validation

## 2. Current status — 2 January 2027

### Completed
- Raspberry Pi 5 purchased and initialized
- Linux updates and health checks
- SSH access and GitHub SSH configuration
- Python virtual environment
- Reolink RLC-811A camera received and named Umbra
- PLANET IPOE-162 received
- RTSP connectivity and video stream identification
- Initial 4K CPU and memory comparison
- Beginner-friendly RTSP documentation
- Network-only systemd boot and SIGKILL recovery validated
- Sampled RTSP monitor follows the configured stream endpoint; deployed and decoded on Noctua on 2 January
- Animal-only FTPS feeder trial: brief tit visit captured; sensitivity comparison remains open
- Eleven hardware-independent unit tests

- Native Umbra MP4 recording and encrypted FTPS delivery to Noctua
- Initial 4K playback, full decode of first clip and audible audio after correction

- FTPS restored after router replacement
- Automatic segmentation observed at 100 MB and 50 MB
- Filesystem event monitoring and interrupted sample video decode tested
- Native vsftpd OK/FAIL outcome distinction and live log following tested
- Logged byte counts matched both reference files; operator read access to current log and reference video verified without sudo

### Implemented and tested within bench scope
- Incremental binary log reader, parser, SQLite event/checkpoint store, numbered archive scanner, runner and CLI
- Real historical scans and live event ingestion; persistent restart, SIGINT/SIGTERM and process SIGKILL recovery observed
- Synthetic targeted transaction interruption and active CLI rename/late-write rotation tested
- Conservative transfer correlation, persistent attempts and cursor, monotonic expiry and integrated CLI; 155 real attempts tracked, short real expiry run passed
- Logical FTPS path resolver and MP4 candidate filter unit-tested
- Physical snapshots, transfer size checks, FFprobe metadata, selective FFmpeg deep decoding, qualification policy/runner and SQLite history
- Latest-record cache, monotonic stability, read-only transfer evidence index and bounded qualification engine
- Existing stock bench: 164 MP4 files, 153 reusable qualifications after process restart, zero idle SQLite row changes, 10 unconfirmed and 1 waiting
- Persistent retry/review holds and operator-confirmed offline recovery; 10 NO_LOG files deeply decoded, 1 FAILED deeply decoded, 152 metadata-only and 1 WAIT; transfer states preserved
- Concurrent log cycles and isolated bounded qualification worker; live FTP closure/qualification sample validated
- Persistent ingestion service, controlled restart, idle SIGKILL and automatic boot bench-tested; 169 stable videos, 167 ordinary online reusable qualifications; 2 historical UNKNOWN videos additionally recovered offline
- 442 automated test methods passed per operator and independent Linux rerun; isolated active-decode SIGKILL recovery passed; no new external Python dependencies

### Storage V1 foundation
- Read-only inventory of 169 original recordings
- Verified SHA-256 content identity
- Separate persistent SQLite recording catalog
- Transactional and idempotent recording registration
- Read-only ingestion qualification assessment
- Catalog schema version 2 migration
- Persistent qualification linkage: 169 recordings, 169 links
- Configurable filesystem capacity monitoring
- Linux mount point and UUID identification
- System disk rejection and volume guard
- Descriptor-based protected archival access
- Verified staging and exclusive hard-link publication
- Catalog schema version 3 and persistent archive journal
- Read-only physical evidence inspection
- Conservative reconciliation and volume-bound assessment
- Archive durability and transactional journal recovery
- Explicit archive source location selection
- Catalog schema version 4 and multi-volume locations
- Transactional archive location registration
- Current transfer evidence and archive candidate eligibility
- Ingestion database identity verification
- Protected persistent ingestion source configuration
- Operational ingestion readiness assessment
- Integrated archive source verification gate
- Durable archive operation preparation
- Recoverable incremental archive execution
- Catalog schema version 8
- Persistent discovery and cleanup continuation cursors
- Recoverable archive cleanup and idempotent retry
- Integrated bounded storage orchestration
- 1886 automated tests reported passed on Noctua
- Integrated 4K archive and cleanup benchmark passed
- Protected persistent storage service prepared and tested
- Missing-volume protection and graceful shutdown validated
- Physical USB3 SSD acceptance bench passed
- Persistent operational catalog and ingestion binding initialized
- Initial operational archive and cleanup pairs verified
- Operational systemd deployment, graceful stop, restart and automatic boot with the mounted physical SSD validated
- Full eligible backlog convergence and read-only physical audit validated: 166/166 archive/original SHA-256 pairs, 169 originals preserved, three uncertain transfers excluded, zero unexpected archive entries
- Controlled SSD removal and automatic reconnect validated with mount-bound lifecycle and UUID-specific udev activation ([hotplug deployment](docs/storage-hotplug.md))
- Revised lifecycle boot regression passed with SSD present and absent; automatic recovery on attachment after absent boot, catalog and source binding unchanged
- Four isolated SIGKILL interruption scenarios initially validated, including on physical SSD ext4; completed staging/publication and cleanup recover, and safe partial recovery was subsequently implemented
- Read-only retention simulation validated against 169 physical originals, 166 durable archive snapshot matches, zero selected; not integrated into the operational service
- Verified append-only partial staging recovery deployed; physical cross-volume SIGKILL benchmark passed with exact-prefix recovery, preserved inode, SHA-256, durable cleanup and unchanged original/catalog
- Independent remote-copy evidence, effective source retention, operator review of inconsistent evidence, abrupt physical disconnection/power-loss and endurance validation pending
- [Storage V1 evidence](docs/storage-v1.md)

### Not yet validated
- Broader live-transfer interruption and overwrite reconciliation, general operator review/reset; historical FTP outcomes remain UNKNOWN despite successful recovery
- Operational recording index integration and retention; interruption during active SQLite result writes and 72-hour continuous endurance
- Full session identity and cross-source correlation, clock reliability offline, persistent state-transition audit
- Automatic resolution of ambiguous log generations, inaccessible archive recovery, live-service rotation, power failure and dedicated service permissions
- Native event timing, transfer recovery, storage retention and audio quality in field conditions
- Verify continued RTSP availability during real acquisition and the endurance trial
- Exact PoE wiring documentation and full electrical checks
- Stable recording and timestamp handling
- Long-duration network and thermal performance
- Complete power consumption
- Cellular connectivity and secure remote viewing
- Solar and battery sizing
- 72-hour endurance test
- Unattended field operation

## 3. Test-bench architecture

### Camera — Umbra
- Reolink RLC-811A
- Ethernet and PoE
- Secondary RTSP: H.264, 640 × 360
- Main RTSP: H.265, 3840 × 2160
- Night and infrared behavior to be measured

### Main computer — Noctua
- Raspberry Pi 5
- Linux, Python and FFmpeg
- SSH administration
- Monitoring and future automation
- vsFTPd receiver: /srv/shadefeed/umbra/incoming

### Power and PoE
- PLANET IPOE-162 injector
- LEICKE NT03242 24 V / 2 A supply
- Measured supply output: 24.46 V DC
- Confirm wiring and electrical compatibility before reproducing
- Complete energy measurements pending

### Storage — planned
- USB 3 SSD
- Recordings and logs
- Retention and capacity tests pending

### Connectivity — planned
- Teltonika RUT241
- 4G connection
- Secure remote access
- Network recovery tests

## 4. Initial video results

### Main 4K stream, 30 seconds
- Decoding: FFmpeg CPU 163%, peak RSS approximately 364 MiB
- Compressed stream copy: FFmpeg CPU 1%, peak RSS approximately 59 MiB
- Both tests exited with status 0
- Non-monotonic DTS warnings observed during copy
- Short tests do not prove endurance

### Working architecture hypothesis
- Prefer camera-native recording and FTPS delivery after initial bench success
- Retain RTSP for live viewing and fallback
- Noctua ingestion: correlate vsftpd outcomes with filesystem events and byte counts
- Track transfer outcome separately from FFprobe/FFmpeg media quality
- Preserve failed and unknown transfers; SQLite selected for durable log-event/checkpoint state and initially bench-tested
- Incremental log ingestion, transfer attempts, file/media processing and bounded qualification engine orchestrated concurrently and bench-tested under systemd; extended and field validation pending
- Lower-resolution H.264 stream for analysis
- Main 4K H.265 stream for selected recordings
- No unnecessary full-frame 4K transcoding
- Implementation and validation still pending

## 5. Planned 72-hour test bench

### Monitoring
- Power draw and day/night differences
- Video stream continuity
- Camera and Raspberry Pi temperatures
- Network interruptions and reconnection
- Storage growth and integrity
- Reboot and power-loss recovery

### Success criteria
- Documented measurements
- Reproducible test procedure
- Known energy and storage requirements
- Explicit record of failures and limitations

## 6. Field power — not finalized

### Proposed components
- Battery
- Solar panel
- Charge controller / MPPT
- Suitable power regulation

### Design requirements
- Several months without manual intervention
- Forest shade and difficult access may limit solar generation
- Size only after realistic consumption and site measurements

## 7. Documentation and security

- [Ingestion architecture diagrams](docs/ingestion-architecture.md) and [SVG](docs/ingestion-architecture.svg)
- [Ingestion service](docs/ingestion-systemd.md)

### Files
- README.md
- project-map.md
- docs/umbra-installation-rtsp-performance.md
- docs/camera-monitor.md
- docs/camera-monitor-systemd.md
- tests/README.md
- docs/project-map.svg (simplified visual overview; not updated for FTPS)
- docs/umbra-ftps-validation-2026-11-29.md
- docs/umbra-ftps-revalidation-2026-12-09.md
- docs/umbra-transfer-validation-2026-12-11.md
- docs/work-log.md
- docs/ingestion-v1.md

### Rules
- English documentation
- Beginner-reproducible commands and explanations
- Mark tested vs planned steps
- Never commit passwords, private keys or expanded authenticated URLs
- Never publish sensitive field coordinates
- Date important decisions and measurements

## 8. Possible future development
- Wildlife event detection
- Audio recording / AudioMoth integration
- Automated monitoring and reports
- Multi-camera expansion
- Embedded AI
