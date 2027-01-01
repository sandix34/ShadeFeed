# Storage V1 — Mount-bound SSD lifecycle

Physical controlled hotplug acceptance: 2027-01-01, Noctua, systemd
257.13. This procedure applies to an existing protected Storage V1
deployment with a provisioned archive SSD and operational catalog.
It does not format storage or delete source data.

## Rationale

The original service could run safely without the SSD but a manual
remount could introduce stacked entries in its protected mount namespace.
The volume guard correctly refused the ambiguous destination.
A new service process with a clean namespace resolved the problem.

Keep the existing application checks, ProtectSystem=strict,
ProtectHome=read-only, and the targeted ReadWritePaths exception.
Bind the mount to the physical device and the service to the mount;
use udev to activate the storage service when the expected partition
appears. The existing base service remains unchanged; the drop-in is
required for the hotplug lifecycle.

## Installation

1. Confirm the currently mounted archive SSD's ext4 UUID, its match
   with the protected storage environment configuration and catalog,
   and the ownership/modes of the mounted and unmounted mountpoint.
   The mount must be /mnt/shadefeed-archive; the unmounted directory
   is root:root 0555. Do not copy a different station's UUID.
2. Stop only the storage service gracefully, verify exit success, and
   back up /etc/fstab. Add `x-systemd.device-bound` to the existing
   UUID-based archive entry's options, preserving the other options.
   Do not change the root or boot partition entries. The tested entry
   uses `defaults,noatime,nodev,nosuid,noexec,nofail,x-systemd.device-timeout=15s,x-systemd.device-bound`
   with filesystem type ext4 and final fields 0 2.
   Run `sudo findmnt --verify --verbose` and check for errors.
3. From the repository root, install the tested drop-in:

   ```bash
   sudo install -D -m 0644 \
     config/systemd/shadefeed-storage.service.d/10-archive-lifecycle.conf \
     /etc/systemd/system/shadefeed-storage.service.d/10-archive-lifecycle.conf
   ```

4. Reload systemd; with SSD still connected and storage stopped,
   cleanly stop and start the generated mount unit so the new
   device binding applies. Do not force unmount if it is busy.

   ```bash
   MOUNT_UNIT='mnt-shadefeed\x2darchive.mount'
   sudo systemctl daemon-reload
   sync
   sudo systemctl stop "$MOUNT_UNIT" &&
   sudo systemctl start "$MOUNT_UNIT"
   findmnt --mountpoint /mnt/shadefeed-archive
   systemctl show --no-pager "$MOUNT_UNIT" -p BindsTo -p ActiveState
   systemctl show --no-pager shadefeed-storage.service -p BindsTo -p After
   sudo systemd-analyze verify "/run/systemd/generator/$MOUNT_UNIT" \
     /etc/systemd/system/shadefeed-storage.service
   ```

   Confirm the active mount binds to the SSD partition device, and
   storage binds to the named mount with ordering after it.

5. Render the udev example using the verified archive filesystem
   UUID (set ARCHIVE_UUID to that exact value, not a device name).
   Validate the rule and reload rules; do not trigger unrelated devices.

   ```bash
   # Only proceed after setting and verifying ARCHIVE_UUID.
   test -n "$ARCHIVE_UUID" &&
   sed "s/__ARCHIVE_UUID__/$ARCHIVE_UUID/g" \
     config/udev/99-shadefeed-archive.rules.example |
   sudo tee /etc/udev/rules.d/99-shadefeed-archive.rules > /dev/null
   sudo udevadm verify /etc/udev/rules.d/99-shadefeed-archive.rules
   sudo udevadm control --reload-rules
   ```

6. Start storage normally and verify it returns to IDLE if no work
   remains. Use the existing service journal and catalog checks.

## Acceptance and maintenance

- Stop the mount using systemctl, not force-unmount or unplug.
  Check that storage stopped with exit 0 and that findmnt reports
  no archive mount. Disconnect only after successful unmount.
- The other three services must remain active; storage is now
  intentionally inactive without its destination.
- Reconnect the exact SSD. Do not manually mount or start the service
  during this acceptance test. Check that the device property
  SYSTEMD_WANTS contains shadefeed-storage.service, the correct
  filesystem is mounted and storage runs again with a fresh process.
- Confirm just one exact archive entry in the service mountinfo.
  Compare pre/post catalog and source-binding SHA-256 in idle tests.
- A manual service stop or disable does not remove a udev activation
  rule. For maintenance, prevent automatic activation explicitly before
  reconnecting a device (for example by masking the stopped service
  temporarily); restore the normal configuration afterward.

Controlled hotplug was tested during idle, with a clean unmount before
physical removal. A subsequent boot regression on 2027-01-01 passed:
boot with SSD present (all four services active, storage IDLE), boot
with SSD absent (SSH and the three independent services active,
storage inactive with expected dependency failure), and attachment
after absent boot (automatic mount and storage IDLE, NRestarts=0).
Operational catalog and source-binding SHA-256 remained unchanged.
Abrupt disconnect during actual writes and power-loss endurance
remain separate acceptance tasks.

References: [systemd.mount(5), v257](https://www.freedesktop.org/software/systemd/man/257/systemd.mount.html),
[systemd.unit(5)](https://www.freedesktop.org/software/systemd/man/latest/systemd.unit.html),
[systemd.device(5)](https://www.freedesktop.org/software/systemd/man/latest/systemd.device.html).
