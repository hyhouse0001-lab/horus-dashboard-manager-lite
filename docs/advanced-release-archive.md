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

## DBM 0.3.46 — Project AUREUS after Continuous Camera Intelligence (pending owner approval; revision 3)
Supersedes the unmerged AUREUS 0.3.45 candidate (PR #59), which conflicted with the published Continuous Camera 0.3.45. `ACTIVE_ADVANCED_RELEASE` = `aureus-frontend-1.0.3@489c52093894ec40c8c830731302eefcf23faeaf`, action `/aureus-apply`. The previous descriptor (`continuous-camera-125`) is **not archived**: until `camera_continuity_applied()` is True the single card renders the unchanged Continuous Camera controls (apply/resume/rollback routes stay live) and offers no AUREUS action, and `/aureus-apply` itself refuses. AUREUS installs one pinned module, `/local/horus/horus-security-kiosk.js` (sha256 `7a1fcfd631e1238138ea1d8511c59985c5a98f2fab4944986853211e0edb6b85`, 351,016 bytes), only over the exact Continuous Camera build (`edbae3cc…`, `?v=edbae3cced719f1f`). Frontend only: no Core restart; one kiosk refresh after verification. Rollback: Operational Controls → "Restore previous Security page" (restores `edbae3cc…`). A later Continuous Camera rollback is refused by the asset journal while AUREUS is installed; roll AUREUS back first.
Revision 3 (ChatGPT review): the AUREUS prerequisite is the Continuous Camera *transaction* (journal `installed` and native 1.2.5 running), not its frontend fingerprint, which AUREUS replaces; once AUREUS is installed its completion is judged only from its own journal and asset. `effective()` reconciles interrupted transactions read-only: a pending asset journal reports *recovering* (use Recover assets); a completed journal with the AUREUS asset reports *installed* (Approve records it without reinstalling); an untouched prior reports *new*. A failure after the file swap restores the previous asset automatically. Release id `aureus-frontend-1.0.3@489c52093894ec40c8c830731302eefcf23faeaf`.
Revision 4: includes the Gallery presentation fix (horus-home-os `fix/gallery-presentation-20261201`): cameras stay mounted and streaming while the Gallery shows, but are parked beneath it — no camera tiles or captions on the Gallery, original full-screen geometry, no player recreation on entry/exit. Pin `aureus-frontend-1.0.3@489c52093894ec40c8c830731302eefcf23faeaf`, sha256 `7a1fcfd631e1238138ea1d8511c59985c5a98f2fab4944986853211e0edb6b85`, 351,016 bytes; PRIOR unchanged (Continuous Camera `edbae3cc…`).

Revision 5 (owner-approved Gallery refinements): iPhone placard and clock form one caption row centred under the painting; kiosk/iPad painting placement unchanged (an approved-then-declined centring change was reverted). Adds the three-showings rule on the kiosk (`galleryEligible`). Release `aureus-frontend-1.0.4@489c5209…`, asset sha256 `7a1fcfd6…`, 352,432 bytes. Pairs with DBM `feat/gallery-view-cap` (curator retirement), which is independent and can ship before or after.


Revision 6 (owner scope revision): AUREUS 1.0.5 retains approved Gallery geometry, invisible persistent cameras, Security and uniformity, permits repeat artwork, and reads up to 160 curated works. Strict count enforcement is deferred. Final draft asset `952154b9633f319983282f4650b7c255c7a5fae4`, SHA-256 `53177104525ed0f16f576be123acc1aaed32173de8e0f28c49a7053c23886e5c`, 351,788 bytes. PRIOR is unchanged. No deployment until integrated regression and exact rebuild checks pass. Earlier revisions above are historical, not current pins.


## DBM 0.3.47 — repeat-friendly Gallery discovery (draft)

Retains AUREUS 1.0.5. Curator pages through the approved museum sources, backs off on rate limits, checks image integrity and deduplicates works. Strict count-based retirement is disabled; no existing art is removed. Up to 160 curated works, four per artist. New additions stop at capacity or exhausted sources; continuous rotation at capacity is deferred. No HA Core restart required for the curator changes. Final package validation and owner approval required.


## DBM 0.3.48 — frontend efficiency 1.0.0 (draft)

Independent approval-gated successor to AUREUS 1.0.5. Uses the shared asset journal, exact predecessor `53177104525ed0f16f576be123acc1aaed32173de8e0f28c49a7053c23886e5c`, and candidate `2cf339612edbdd4be41f87b11ce918b006e70b3b` SHA-256 `f8724313beb9abac870baac5059d7a7bb2e38ecd6beaf8a74ade394ba1846712` (347,962 bytes). The active card selects AUREUS until the exact prior is verified; efficiency then gets its own approval and rollback. No Core restart. Roll efficiency back first, then AUREUS if required. Retains repeat-friendly Gallery discovery. Pending final package CI and owner approval.
