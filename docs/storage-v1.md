# Storage V1 — Architecture and bench evidence

## 2026-12-27 — Initial development baseline

Storage V1 will manage original recordings independently
from Ingestion V1.

The intended field workflow is local buffering, remote
download of original 4K videos over 4G, verification and
authorized space reclamation. Long-term storage and
heavy analytical workloads remain at the operator's home.

Development is isolated using a Git worktree and a separate
Python virtual environment. The operational ingestion
service remains on the main checkout.

## Recording inventory

Implemented a read-only inventory of flat MP4 candidates,
reusing the existing ingestion FileSnapshot component.

The inventory reports physical identity, byte counts,
ignored entries, individual inspection issues and observed
directory changes. An unavailable or replaced root is not
treated as an empty inventory.

### Bench evidence

- Baseline: 442 automated tests passed.
- Added 15 recording inventory tests.
- Full regression suite: 457 tests passed on Noctua.
- 169 original MP4 files inspected.
- Total size: 9,093,972,524 bytes (8.469 GiB).
- No empty videos; three ignored non-MP4 entries.
- No inspection issues or observed directory changes.
- Complete inventory reported.
- Command wall time: 0.091 seconds.
- Initial reconciliation: all 169 physical snapshots
  matched the latest ingestion qualification records.

### Limitations

The inventory is observational, not an atomic filesystem
snapshot or proof of transfer completion.

It does not yet verify SSD mount identity, calculate content
hashes, persist a catalog, move files or delete recordings.

## Next development stage

Implement bounded SHA-256 content identification with
physical identity verification before and after reading.

No automatic retention or deletion is authorized.
