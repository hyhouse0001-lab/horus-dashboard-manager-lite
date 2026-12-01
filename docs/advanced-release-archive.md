# Advanced release archive and publication contract

Effective with DBM 0.3.42 (owner-requested November 30, 2026). The owner confirmed Ceremonial Awakening 1.0.8 displayed correctly following a kiosk cache clear and browser restart. Advanced is a single pending-release slot, not an install history. DBM-only upgrades publish no Advanced card.

## Historical projects

The complete original project cards, approval actions, descriptions and rollback labels are preserved in [DBM 0.3.41 manager.py](https://github.com/hyhouse0001-lab/horus-dashboard-manager-lite/blob/171a6ea67cbcf36e34203dadfb9578314bbca329/horus_dashboard_manager/manager.py). The [pinned release source tree](https://github.com/hyhouse0001-lab/horus-dashboard-manager-lite/tree/171a6ea67cbcf36e34203dadfb9578314bbca329/horus_dashboard_manager) contains the corresponding installers, integrity pins and restoration methods. Historical projects are retired from the UI; retirement is not a claim that every historical candidate was applied.

| Project | Installer or recovery reference |
|---|---|
| Native Blink Camera Recovery | blink_recovery_install.py |
| Household Awake/Sleep | manager.py (household setup) |
| Native Household Watchdogs | household_watchdogs_install.py |
| Nanit Insights candidate | nanit_install.py |
| Nanit sleep latency trial | nanit_latency_upgrade.py |
| 10-second Camera Playback Recovery | playback_recovery_install.py |
| Camera White-Dot Telemetry | playback_dot_install.py |
| Reolink Stream Isolation & Back of House | reolink_isolation_install.py |
| Camera Reliability 1.2.4 | camera_reliability_workflow.py |
| Living Gallery Intelligence | gallery_upgrade.py |
| Living Gallery & Ambient Security Intelligence | ambient_upgrade.py |
| Project ILLUMINATED | illuminated_install.py |
| Dynamic Readiness | illuminated_progress.py |
| Strict Completion | illuminated_title_gate.py |
| Continuous Eye | illuminated_eye_only.py |
| Renderer Lock | illuminated_renderer_guard.py |
| TV Standby Fix | illuminated_standby_tv.py |
| Zero Exposure & Priority Readiness 1.0.5 | illuminated_readiness.py |
| Zero Exposure & Continuous Readiness 1.0.6 | illuminated_continuous.py |
| Early Readiness 1.0.7 | illuminated_early_progress.py |
| Ceremonial Awakening 1.0.8 | illuminated_mystery.py |

## Future publication requirements

1. Declare exactly one ACTIVE_ADVANCED_RELEASE in manager.py: unique immutable id (release/version plus pinned source revision), explicit permitted actions tuple, render callable for one card, and applied callable that checks authoritative application evidence. Return True only when the release's actual required writes and verification have succeeded, False only for a known pending transaction, and raise or return None for uncertain state. A staged file, backup existence, HTTP success, or DBM installation alone is not sufficient if the release requires a restart or runtime verification.
2. Keep the release visible while application or verification remains pending; support safe resume actions for interrupted transactions. A failed action must not write a completion receipt. On verified completion the UI writes a durable release-specific receipt under /data and renders only "No pending updates". Never reuse release IDs or clear receipts to reopen completed work.
3. Before publishing the next release, archive the previous descriptor and exact source/PR references here, and add retired project actions to ARCHIVED_ADVANCED_ACTIONS. Do not append another card to a historical list. Include regression tests for pending, failed, unverified, completed and repeated submissions. Do not expose old install/rollback forms in Advanced.
4. Verify both Safety Checks and ARM64 for each candidate, then publish and install DBM. Owner approval is required for production project application. DBM-only UI changes need no second project approval.

## Recovery

Source, release history and rollback instructions live in this private GitHub repository. Actual protected rollback snapshots stay on the HA host; do not upload potentially sensitive configuration or delete, overwrite, rename, or expose existing snapshots. For a requested rollback, inspect the current live revision and matching snapshot, validate the exact previous pinned revision and any dependency chain, then publish a new explicitly authorized single recovery candidate with its own id. Do not reinstall an old DBM just to bypass the archived-action guard. Never assume an old snapshot remains valid after unrelated changes.

Existing live operational controls (not historical project installation cards) remain separate from Advanced; normal dashboard Preview/Apply/Restore remains available. No change to HA configuration, dashboard assets, existing automations, or rollback contents is intended by this UI-only release.

## Permanent interface rule (DBM 0.3.43)
All six home controls use the same `.control` style and one `.home-actions` grid. Shared fixed height is 58 CSS px on mobile and 64 CSS px elsewhere, with identical width per grid column, 12 px radius, 15 px/1.35 font at weight 600, centered labels, and consistent spacing. Operational Controls is a normal navigation link opening the dedicated admin-only ingress page. Advanced alone uses native details/summary with the standard primary gold-dot appearance and a right-hand chevron that rotates on expansion. Preserve native keyboard access. Keep all future home actions in this grid and add no separate visual geometry for section toggles. DBM-only UI change: no project approval or Core restart.

DBM 0.3.44: Operational Controls opens its own page with all prior live maintenance controls and a return link. Advanced is the sole dropdown, retaining the one-pending-release contract and shared control dimensions. No additional Core restart or project approval.

## DBM 0.3.45 — Project AUREUS (pending owner approval)
Single ACTIVE_ADVANCED_RELEASE `aureus-frontend-1.0.0@97f43092e3227cde0e48282aaa8292964e679edf`, action `/aureus-apply` only. Installs one pinned module, `/local/horus/horus-security-kiosk.js`, from horus-home-os `feat/aureus-security-20261201` (sha256 `8131c98c98add4a07c5b70c6ac844ea645e6408718fd6e1c92b7eceb1edb7c99`, 347,061 bytes) only when the live asset and resource are exactly the Living Gallery & Ambient Security build (sha256 `c9ac02a9…`). Frontend only: no dashboard JSON, configuration, integration or automation change, therefore **no Core restart**; one kiosk refresh after verification. `applied()` returns True only after a verified install, False only for the exact prior, otherwise unverified. Rollback: Operational Controls → "Restore previous Security page" (appears only when installed; restores the asset-journal backup after conflict preflight). Source PRs: horus-home-os AUREUS uniformity and security branches; this DBM branch `feat/aureus-frontend-0345`.
