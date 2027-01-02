![ShadeFeed — Station autonome d’observation de la faune sauvage](docs/shadefeed-banner.png)

# 🦉 ShadeFeed — Autonomous Wildlife Observation Station

An experimental, autonomous wildlife observation station built to support long-term, low-disturbance field monitoring.

**Detection V1 bench trial (2 January 2027).** Animal-only FTPS captured a brief tit visit. The two overlapping clips have been reviewed. The sampled RTSP monitor now follows the configured stream endpoint. All 1,887 tests passed on Noctua and a fresh service sample decoded successfully. [Bench observations and limits](docs/work-log.md#2027-01-02--feeder-trial-and-camera-monitor-recovery).

**Storage V1 development (1 January 2027):** Catalog schema version 8, verified archival, persistent discovery and cleanup cursors, bounded scheduling and integrated recoverable storage orchestration are bench-validated. Full regression: 1886 tests reported passed on Noctua. Integrated archive and cleanup benchmark passed on two real 4K HEVC recording copies. Protected persistent storage service prepared and bench-validated. Physical PNY SSD mounted and bench-validated; initial operational archives and durable cleanup independently verified. Systemd startup, graceful stop, restart and automatic boot with the physical SSD validated on Noctua. Full eligible backlog convergence and a read-only physical audit validated all 166 archive/original SHA-256 pairs; 169 originals preserved, three uncertain transfers excluded, no residual archive entries, and catalog integrity OK. Controlled SSD removal and automatic remount/service restart on USB reconnection validated with mount-bound systemd lifecycle and a UUID-specific udev rule. [Hotplug deployment](docs/storage-hotplug.md). Boot regression with the revised lifecycle passed with SSD present and absent; SSD attachment after absent boot recovered storage automatically with unchanged catalog and source binding. Four deterministic SIGKILL process-interruption scenarios passed on isolated fixtures, including on physical SSD ext4: unrecorded complete staging/publication and interrupted cleanup recovered; the initial partial-staging REVIEW behavior has since been extended to verified partial recovery. Read-only retention simulation validated against the operational dataset: 169 assessed, 166 durable archive snapshots matched, zero selected, all originals preserved. The simulator is not part of the production service and has no deletion capability. Verified append-only recovery of valid interrupted partial archive staging implemented, tested and deployed. A physical cross-volume SIGKILL benchmark resumed 524288 staged bytes of a 44489612-byte original on the real SSD in 2.666 s total, preserved the partial inode and original, verified SHA-256, durable cleanup and idempotence; operational catalog unchanged. Independent remote-copy evidence, effective retention, operator review of inconsistent evidence, abrupt physical disconnection/power-loss and endurance testing remain pending. [Storage V1 evidence](docs/storage-v1.md).

**Project status (23 December 2026, ingestion V1 bench milestone):** Continuous FTPS ingestion and bounded media qualification are implemented, bench-tested and running under systemd on Noctua. Live new-file qualification, concurrent log processing during deep decoding, controlled restart, idle SIGKILL recovery and automatic boot observed. 169 videos qualified (166 metadata-only, 3 deep decodes including 2 explicitly recovered UNKNOWN transfers); 442 automated tests passed on Noctua per operator and in an independent Linux rerun. Active-decode SIGKILL and restart passed on isolated test data. Storage retention, general operator review, physical power-loss/endurance and animal detection remain open; the two historical FTP outcomes remain UNKNOWN. No field deployment. Next development stage: storage and recording retention. [Ingestion V1 implementation and evidence](docs/ingestion-v1.md).

**Previous RTSP status (26 November 2026):** Local RTSP reception and initial performance measurements validated. Network and sampled video monitoring implemented. Automatic startup and process-failure recovery were validated for the earlier network-only monitor; the revised RTSP service configuration still requires deployment and hardware revalidation. The latest 10-minute 4K recording decoded to 14,999 frames in 600.007 seconds. Millisecond rounding explains three equal DTS pairs in a separate two-minute capture. Monitor the missing first-packet PTS at capture startup. **The station is not yet autonomous or field-deployed.**

> **Observe → Test → Measure → Document → Improve**

## Architecture direction — 28 November 2026

Before implementing custom event recording, assess Umbra's native detection, pre/post-recording, local API and FTP delivery. Prefer camera-native acquisition when validated; retain RTSP for live viewing and fallback recording. Noctua will focus on ingestion, storage, metadata and supervision. Existing bench evidence remains valid within its documented limits.

**Next priority:** [Reolink Native Capabilities Assessment](docs/reolink-native-capabilities.md). Initial native recording and FTPS delivery are now validated on the bench; see [29 November validation](docs/umbra-ftps-validation-2026-11-29.md).

## Project goals

- Continuous wildlife observation, including day and night
- Record wildlife events for remote download and later manual publication
- Long unattended operation, ultimately measured in months
- Local recording, monitoring and fault recovery
- Cellular connectivity and off-grid power
- Reproducible tests and documentation without exposing sensitive wildlife locations

## Components and status

| Component | Status | Notes |
| --- | --- | --- |
| Raspberry Pi 5 (ShadeFeed) | **Installed and tested** | Linux, SSH, Git access, Python virtual environment and basic health checks |
| Reolink RLC-811A (Umbra) | **Received and tested** | RTSP secondary H.264 and main 4K H.265 streams accessed |
| PLANET IPOE-162 PoE injector | **Received; operating setup used for camera tests** | Exact wiring, labeling and electrical compatibility still require a documented inspection |
| LEICKE NT03242, 24 V / 2 A | **Measured** | 24.46 V DC at the supply output; not a measurement of PoE output or station power consumption |
| Kali Linux + VS Code + GitHub | **In use** | Development, remote administration and documentation |
| USB 3 SSD | **Physical archive bench validated** | PNY SATA SSD, UASP, ext4, verified archival |
| Teltonika RUT241 | **Planned; not validated** | Cellular networking and remote access |
| Battery, solar panel and charge controller | **Not finalized** | Design depends on measured energy requirements |

The architecture and selected parts may change after tests. A selected component is not necessarily purchased, installed or validated.

## Completed tests

- Raspberry Pi startup, system update and SSH access
- Raspberry Pi GitHub SSH access and Python virtual environment
- Local RTSP service available on TCP port 554
- Python Umbra TCP/554 availability monitor tested on 2026-10-20: detected an intentional disconnect and reconnect, logging only status transitions
- Secondary camera stream identified as **H.264, 640 × 360**, nominal metadata **25 fps**
- Main camera stream identified as **H.265/HEVC, 3840 × 2160**, nominal metadata **25.5 fps**
- Short video processing tests on the Raspberry Pi 5
- Initial CPU and memory comparison for 4K video processing

### Initial 4K results (30-second tests)

| Measurement | Full video decode | Compressed stream copy |
| --- | ---: | ---: |
| Average FFmpeg CPU | 163% | 1% |
| Peak resident memory | 372,368 KB (~364 MiB) | 60,144 KB (~59 MiB) |
| Wall-clock time | 30.66 s | 31.60 s |
| Exit status | 0 | 0 |

**Interpretation:** handling the compressed 4K stream without decoding is far less CPU-intensive than decoding every frame. These are short tests, **not proof of long-term stability**. The stream-copy test emitted non-monotonic DTS warnings, which must be investigated before relying on recordings.

The preliminary design direction is to use the lower-resolution H.264 stream for analysis and reserve the 4K H.265 stream for high-quality recording or selected captures. This architecture remains to be implemented and validated.

## Timestamp investigation — 26 November 2026

Both traced clips decoded completely. In the two-minute clip, SHA-256 checks confirmed distinct decoded images within all three equal-timestamp pairs. The ten-minute capture had strictly increasing DTS throughout. Keep the current recording settings and warnings visible. The previously planned manually triggered event clip remains a fallback test; native camera capabilities are now the first priority. [Full measurements and reproduction steps](docs/umbra-4k-timestamps-2026-11-26.md).

## Recording validation — 22 November 2026

- Recorded a 60-second 3840 × 2160 HEVC clip (60.04 s; 73,024,818 bytes).
- Complete decode succeeded; the operator watched the recording and reported no visible playback problems.
- A separate 10-minute HEVC recording was measured at 600.038 s, 684,599,304 bytes and 15,003 read frames. The stream-copy/remux tests still emitted non-monotonic DTS warnings; this does not validate timestamp integrity or endurance.
- Non-monotonic DTS warnings remain unresolved; these tests do not validate long-term integrity.
- See [the 22 November 4K recording validation](docs/umbra-4k-recording-validation-2026-11-22.md).

## Monitoring update — 7 November 2026

- Network-only service boot and SIGKILL recovery tests recorded.
- Network + RTSP monitoring merged via PR #1; its description reports a successful Raspberry Pi RTSP test.
- Audit corrections require explicit video mapping and positive decoded-frame counts.
- Credentials are loaded locally by systemd; they are never committed.
- Eleven standard-library unit tests cover network, decoding, configuration and status transitions.
- These checks do not establish long-term stability or image quality.

## Documentation

- **[Ingestion architecture diagrams](docs/ingestion-architecture.md)** — module overview, qualification decision tree and sequence; [zoomable SVG](docs/ingestion-architecture.svg)
- **[Ingestion systemd deployment and validation](docs/ingestion-systemd.md)** — continuous operation and recovery evidence

- **[Ingestion V1 — architecture, implementation and bench evidence](docs/ingestion-v1.md)** — log reading, SQLite, rotation, qualification, cache and engine bench tests
- **[Transfer validation — 11 December 2026](docs/umbra-transfer-validation-2026-12-11.md)** — segmentation, filesystem events, transfer outcomes and access qualification
- **[Work log](docs/work-log.md)** — recorded session durations and activities
- **[FTPS revalidation — 9 December 2026](docs/umbra-ftps-revalidation-2026-12-09.md)** — router replacement and video checks

- **[4K recording validation — 22 November 2026](docs/umbra-4k-recording-validation-2026-11-22.md)** — 60-second and 10-minute captures, frame counts and unresolved timestamp warnings
- **[Umbra: beginner-friendly setup, RTSP and Raspberry Pi performance tests](docs/umbra-installation-rtsp-performance.md)** — observed commands, expected outputs, troubleshooting, measurements and safety notes
- **[Project map (Markmap source)](project-map.md)** — architecture, validation stages and open questions
- **[Raspberry Pi setup](docs/raspberry-pi-setup.md)** — initial configuration and observed system checks
- **[V1 test-bench plan](docs/test-bench-v1.md)** — electrical design caveats, measurement points and endurance-test plan
- **[Service installation and validation](docs/camera-monitor-systemd.md)** — local secrets, upgrade steps and evidence
- **[Camera availability monitor](docs/camera-monitor.md)** — usage, test evidence, scope and limitations
- **[Technical decision log](docs/decision-log.md)** — dated choices, evidence and open decisions

![Project architecture map](docs/project-map.svg)

**Note:** The SVG is a simplified visual overview; the Markdown project map contains the more detailed plan.

## Native acquisition — 29 November 2026

Umbra produces HEVC 4K MP4 files with AAC audio and delivers them to Noctua via explicit FTPS in passive mode. Date subfolder generation was disabled to resolve a directory creation failure. Audio was enabled and verified by measurement and VLC playback. See the [test record](docs/umbra-ftps-validation-2026-11-29.md) for evidence and limitations.

## Next validation stages

- [x] Validate initial native FTPS delivery, video integrity and audible playback
- [x] Initial bench tests of motion rearming and one-minute FTP Postpone
- [ ] Qualify stationary wildlife, repeated triggers and interrupted-transfer recovery
- [x] Bench-test native FTPS outcome logs, live monitoring and byte-count agreement
- [x] Implement and bench-test incremental FTPS log reading, persistent checkpoints and periodic CLI (development branch)
- [x] Test process restart, targeted transaction interruption and simulated late-write rotation
- [ ] Qualify actual live-service rotation, ambiguous generations, archived log access and least-privilege ingestion service
- [x] Implement conservative transfer correlation, persistent state/cursor and monotonic expiry; bench-test integrated tracking
- [x] Implement and unit-test logical FTPS file-path resolution
- [x] Implement and bench-test read-only file identity, byte counts, monotonic stability, FFprobe and selective FFmpeg checks
- [x] Implement persistent qualification history, conservative cache, evidence index and bounded engine; validate disconnected-camera stock and process restart
- [x] Implement persistent retry/review holds and explicit offline recovery; all ten NO_LOG sample stock videos decoded, evidence preserved
- [x] Integrate live log scanning and qualification, isolate long jobs, validate concurrent qualification and sample live FTP acquisition
- [ ] Provide general operator review/reset, verify overwrite reconciliation, recording index and retention
- [x] Bench validate ingestion systemd, controlled restart, idle SIGKILL and automatic boot
- [x] Recover both historical UNKNOWN videos offline and test isolated active-decoding SIGKILL recovery
- [ ] Qualify offline clock reliability, interruption during active result writes, real power loss and endurance

- [ ] Inspect and document the precise PoE connections, supply specifications and wiring
- [ ] Verify camera firmware and software versions and document Reolink settings
- [ ] Rotate any camera credentials exposed in earlier test screenshots
- [x] Validate network-monitor startup with systemd and recovery after SIGKILL
- [ ] Deploy the revised RTSP service configuration and repeat boot/failure tests
- [x] Implement sampled RTSP decoding checks and hardware-independent tests
- [ ] Validate the revised frame-count check with Umbra and simulated stream failures
- [x] Validate a short real 4K recording by full decode and visual playback (22 November 2026)
- [x] Compare capture and readback timestamps and verify full decoding on two- and ten-minute 4K clips
- [ ] Complete the native camera capabilities assessment and select the recording architecture
- [ ] If needed, validate a manually triggered RTSP event clip and monitor first-packet timestamps
- [ ] Measure longer-term disk usage
- [ ] Test stream stability, temperatures and reconnection over longer periods
- [ ] Measure complete-system power consumption, including night/IR operation
- [ ] Implement secure remote event downloads and verify recovery after outages
- [ ] Integrate storage and cellular networking
- [ ] Run a **72-hour test bench** before sizing off-grid power
- [ ] Select the installation site without publishing sensitive coordinates

## Reproducibility and security

Each test should record its purpose, prerequisites, exact commands, observations, limitations and next steps. Do not commit credentials, expanded RTSP URLs containing passwords, private keys, site coordinates or sensitive wildlife observations.

The goal is a reliable and understandable station, not just a demonstration that video can be displayed.
