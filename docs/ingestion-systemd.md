# Ingestion V1 — systemd bench service

Unit: [shadefeed-ingestion.service](../config/systemd/shadefeed-ingestion.service).
This is a Raspberry Pi bench configuration, not a fully hardened field deployment.
It runs as the existing operator account with supplementary groups adm and
umbra_ftp. The existing camera monitor and vsftpd are independent services.

## Install / upgrade on Noctua

From the repository root with a clean tree and the branch synchronized, ensure
the Python virtual environment exists and all tests pass. Adapt user, paths and
groups before deploying elsewhere. Verify read access to all supported logs and
the receiving directory using the intended service identity. Do not copy raw
FTP logs, SQLite DB files, credentials or sensitive observation coordinates into Git.

The 23 December archive access correction aligned the ownership of
`/var/log/vsftpd.log.3` to root:adm and mode 0640, matching the other existing
archives on this bench. This enables adm-group readers, not writers. Verify
local log access policy before applying elsewhere; future rotation and dedicated
least-privilege access remain open.

```bash
python -m unittest discover -s tests -q
sudo systemd-analyze verify "$PWD/config/systemd/shadefeed-ingestion.service"
sudo install -m 644 config/systemd/shadefeed-ingestion.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl start shadefeed-ingestion.service
systemctl status shadefeed-ingestion.service --no-pager
sudo journalctl -u shadefeed-ingestion.service -n 20 --no-pager
```

systemd creates the persistent directory `/var/lib/shadefeed-ingestion`
(StateDirectory; mode 0750); the CLI creates `ingestion.db` and an instance lock.
SQLite uses WAL, FULL synchronous and 5 s busy timeout. The worker opens its own
connection; do not run the old synchronous CLI, offline recovery or other
writers against this DB while the service is running. The CLI lock only protects
cooperating instances. The original media remain in the existing FTPS incoming
directory. Do not copy a live SQLite database by copying only its main file:
use a consistent SQLite backup or stop all writers first.

The first startup rebuilds readable log history in bounded transfer batches
(default 500), then waits for file stability before media qualification.
A blocked report during backlog or source error is expected; investigate
persistent blocks. Bench settings are 5 s log interval, 15 s stability,
4 jobs and 1 deep decode per qualification cycle. No measured energy savings.

Once manual checks pass:

```bash
sudo systemctl enable shadefeed-ingestion.service
systemctl is-enabled shadefeed-ingestion.service
sudo reboot
```

Reconnect by SSH and check:

```bash
systemctl is-active vsftpd.service shadefeed-camera-monitor.service shadefeed-ingestion.service
systemctl show shadefeed-ingestion.service -p ActiveState -p MainPID -p NRestarts
sudo journalctl -b -u shadefeed-ingestion.service -n 15 --no-pager
```

Do not infer RTSP stream health from service status alone. To intentionally stop
ingestion without disabling boot startup: `sudo systemctl stop shadefeed-ingestion.service`.
Use `sudo systemctl disable --now shadefeed-ingestion.service` when testing is
finished and boot startup is no longer desired. An in-progress media job may
delay stop; KillMode=mixed allows the main process to coordinate shutdown,
with a 240 s systemd timeout. The service uses Restart=on-failure with 10 s delay.

## Bench evidence — 23 December 2026

- Service started at 14:02:15 CET; imported 4,937 lines from four accessible
  files by 14:02:28. Qualification blocked during correlation backlog.
- At 14:07:18: 169 inspected/stable, 167 cache hits, 2 waiting, 0 new jobs,
  0 budget skips and 0 blocked. Persistent history: 166 METADATA_OK + 1
  DECODE_OK. Initial convergence took 5 min 03 s.
- Controlled systemd restart: PID 5300 stopped cleanly after 106 cycles at
  14:11:18; PID 5962 started, 167 cache hits after fresh stability observation.
  History remained 167 records, integrity_check OK, foreign_key_check empty.
- Idle main-process SIGKILL at 14:13:26; new PID 6077 at 14:13:36,
  NRestarts=1; 167 cache hits at 14:13:56, 167 history rows, same integrity
  checks passed. This is not an active-write or physical power-cut test.
- Enabled and rebooted. At 14:16:30 the service began automatically (PID 1120);
  167 cache hits, 0 new qualifications at 14:16:55. At 14:21:19 all three
  services reported active, NRestarts=0 for ingestion. The current boot's
  log result is evidence of cache reuse; full RTSP health was not inspected
  in this check. Earlier integrity measurements precede reboot.

## Pending

Active-job abrupt termination and physical power failure; real log rotation and
source-access policy, bounded storage/retention, operator review and safe
historical pending resolution, service account separation, storage migration,
72-hour endurance, power/thermal/network measurements and field validation.
See [architecture diagrams](ingestion-architecture.md) and
[ingestion validation evidence](ingestion-v1.md).


### Additional active-job recovery check (23 December)

On Noctua, with Umbra disconnected and production ingestion restarted, an isolated concurrent CLI instance used copied logs, a copied FAILED video and its own database. SIGKILL of the private process group during observed FFmpeg execution produced exit -9 and zero qualification records; integrity and foreign-key checks passed. Relaunch produced exactly one FAILED/PROBE_AND_DECODE/DECODE_OK record, then stopped cleanly. Final checks passed; elapsed 35.285 s, temporary files removed. This is not a physical power-loss test or a systemd-supervised crash during an active SQLite write.
