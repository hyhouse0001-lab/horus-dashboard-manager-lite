# DBM 0.3.78: VERITAS Nanit coverage (horus_blink_recovery 1.5.3 → 1.5.4)

**Source:** horus-home-os `fd90b17` (merged into `release/production` as `df144d2`, PR #82).

## Defect
VERITAS reported Nanit coverage as "coordinator not found (integration not loaded)" while the Nanit sensors were working. The installed HACS Nanit 1.14.1 keeps its cloud event coordinator at `entry.runtime_data.cameras[uid].cloud_coordinator`, and VERITAS 1.5.3 never looked there.

## Change
Four files change: `veritas_runtime.py`, `veritas_sources.py`, and the version in `manifest.json` and `__init__.py`.
- Discovery reads only LOADED Nanit entries, walks `cameras` and `babies`, and adds no Nanit requests.
- Status vocabulary is unchanged. An unrecognized layout, a lookup error and a not-loaded integration are now reported distinctly.
- Each camera's fault is isolated, and one healthy camera can never mask a failing one.
- Event ids are Nanit's own message ids, the same format as 1.5.3.

No frontend, `configuration.yaml`, enrollment, nursery or automation change.

## Install
Use **Approve & Apply** in DBM. It:
1. requires the exact STABILIZATION 1.5.3 files;
2. writes and verifies a rollback snapshot (`/data/horus-veritas-nanit.before`);
3. replaces the directory atomically and verifies the git blob pins;
4. runs a Core configuration check;
5. performs one Core restart. The kiosk cache is **not** cleared; the post-restart kiosk reload still runs.

## Rollback
Use **Restore 1.5.3** in DBM. It restores the exact 1.5.3 bytes from the snapshot, then restarts Core. Nothing is stored in a new format and source ids are unchanged, so no ledger migration is needed in either direction. Production had no Nanit source rows before this release.

## Acceptance (live)
After the restart, `sensor.horus_background_reconciliation` → `coverage.heru` is no longer "not found", and a manual or hourly reconciliation stores real Nanit MOTION events.
