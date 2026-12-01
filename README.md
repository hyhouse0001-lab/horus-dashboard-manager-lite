# HORUS Dashboard Manager Lite

**Engineering standard (permanent):** every DBM, add-on or installer change must pass the [Integration & Redundancy Assessment](docs/ENGINEERING_STANDARD.md) before implementation (KEEP / COMPLEMENT / CONSOLIDATE / CORRECT / RETIRE).

A narrowly scoped Home Assistant add-on for **Fuller Family Test** only. Version **0.2.4** supports authenticated live read, private GitHub snapshot sync, reviewable proposed changes, user-approved Lovelace writes, local backup, verification, and rollback.

**No dashboard code copy/paste required.** The user does a one-time, narrowly scoped GitHub token setup in the add-on configuration and explicitly approves deployments in the Web UI.

**Status:** CI syntax and unit checks pass. Home Assistant Green read access has been verified; write and rollback require on-device validation.

[Installation / setup](INSTALLATION.md) · [Add-on details](horus_dashboard_manager/README.md)

## Visual interface
The admin-only Web UI uses a matching dark neon layout with consistent action buttons for Sync, Preview, Connection Test, Apply, Cancel, and Rollback. No JavaScript or public dashboard configuration is shipped.

## Optional 15-second updater
The same repository includes **HORUS Update Watcher**, a separate add-on requiring a one-time installation and Supervisor manager-level authorization. It checks the public GitHub release every 15 seconds, waits for passing CI, then refreshes the store and auto-updates **only HORUS Dashboard Manager Lite**. It does not manage other apps or alter dashboards. Automatic updates are **not active** until installed and started on Home Assistant Green.

## Owner-approved family controls
The Manager v0.2.9 has an explicit **Install Family Controls** button, which creates **one Heru sleeping helper and four fixed scripts** for the bedroom Alexa volume and basement dehumidifier setpoint. The button does not run device actions during installation. All family device interactions occur only when the user subsequently taps a dashboard button; the bedroom-TV turn-off requires a separate confirmation.

## Frigidaire & Nest Controls (v0.2.9)
When the selected dashboard proposal references a fixed HORUS helper script that isn't installed yet, **Preview** displays an **Install Required Controls** button instead of an unhelpful error. The installation step creates the required scripts, then provides a button to preview again. No physical AC, thermostat, lock, or alarm action occurs during setup.

The immutable device allowlist covers Nest Learning Thermostat 4th generation and five Frigidaire room AC entities: living room, primary bedroom, dining room, Heru's room, and guest room. Ten fixed AC ±1°F scripts clamp target setpoints to 60–90°F. The Lovelace card uses `climate.set_hvac_mode` with **cool** / **off** for each AC, and only exposes current temperature and adjustment buttons while powered on. The independent dashboard proposal is stored only in the private repository.


## Required agent release and installation workflow (owner-approved)

When the owner requests a HORUS DBM enhancement or upgrade, the implementing agent owns the release through installation and verification, not merely a PR or instructions. This standing authorization is limited to HORUS DBM itself; dashboard proposals still require the owner's explicit Approve & Apply.

1. Inspect the installed version and repository main; implement on a branch, bump the manifest and corresponding version assertions, and add relevant regression tests. Open a PR and require passing safety checks on its exact head. Merge only the validated head. Never bypass failing checks.
2. Confirm the intended version on main and its release checks. Read Home Assistant entity `update.horus_dashboard_manager_lite_update` using render_template; inspect installed_version, latest_version, in_progress and state.
3. **Mandatory store refresh on every validated HORUS DBM release:** immediately after merge, request a supported Home Assistant Supervisor app/add-on store reload before checking availability, even if the owner does not mention refreshing. Verify the existing HORUS Update Watcher is installed/running before relying on it; if available, use its authorized store refresh and confirm the exact validated version is discovered. If no supported store-reload action or verified watcher is available, immediately request `homeassistant.update_entity` for `update.horus_dashboard_manager_lite_update` as a fallback (not a true store reload), then re-read the update entity. If discovery is still pending, recheck in the current session; report any remaining actual store-access blocker and the one-time manual store reload if required. Do not wait for the owner to remind you to refresh or install. Never invent a reload action, claim a UI click, bypass approval, or install a version other than the validated release.
4. When latest_version equals the intended validated release, state is on, and no installation is running, call `update.install` with target entity_id `update.horus_dashboard_manager_lite_update` and no version argument (specific-version installation is unsupported). Do not install an unexpected version or update unrelated entities.
5. Re-read the entity until installed_version equals the intended version, latest_version matches, and in_progress is false. Verify manager availability where possible. Report actual evidence, any remaining functional test, and blockers; do not claim success from an action acknowledgement alone.
6. For v0.3.2 and later, successful Approve & Apply requests cache clear and start-URL reload of the fixed entryway Fully Kiosk browser. Never reboot the tablet or refresh on failed apply. Dashboard approval remains mandatory.

### Mandatory restart-aware Approve & Apply (owner requirement, 2026-11-29)

For all future HORUS advanced code, native integrations, YAML/configuration, dashboard-related releases, or other changes that require a Home Assistant Core restart, build the required restart into the owner-approved **Approve & Apply** workflow itself (including the equivalent Advanced install/approval button). The approval screen must disclose that a Core restart is required; that click authorizes the restart for the exact approved change. Stage and back up the validated changes first, verify the staged files and configuration, then request one supported Home Assistant Core restart automatically. For a paired native/dashboard release, restart Core at the correct dependency boundary and verify the native version/readiness before activating dependent dashboard assets. Reconnect and verify Core availability and the intended applied version/configuration, then perform any required kiosk cache clear/reload and report the actual outcome. Make restart orchestration idempotent and recoverable across the temporary connection loss; never claim success from a request acknowledgment. If staging or validation fails, do not restart; if a restart fails or readiness cannot be verified, stop dependent activation and report the blocker with rollback instructions. No unnecessary Core restart for changes that do not require one. Do not reboot the host or tablet as a substitute. The user should not have to separately ask for a required restart after approval.

This is a standing future implementation requirement, not a claim that existing releases already implement it. Dashboard approval, backups, validation, and scoped authorization remain mandatory.

Verified precedent: v0.3.2, PR #7, merge 425a465e152b914b1ec2f9992991ad1bb13dce22; Home Assistant reported installed=0.3.2, latest=0.3.2, in_progress=False after update.install. Physical post-apply refresh remained to be observed.


### Dashboard proposal transport and Advanced update ordering

- Serialize dashboard proposals and snapshots as compact UTF-8 JSON (`ensure_ascii=False`, `separators=(",", ":")`); check the serialized byte size before publishing. The Contents API stops returning inline content above 1 MiB. DBM resolves `encoding: none` through the exact immutable Git blob SHA, validates content size and SHA, and refuses oversized (>2,000,000 bytes) or invalid documents without changing the dashboard. Keep large artwork in pinned external assets rather than growing embedded graphics.
- Add every new installable Advanced Setup & Maintenance update by appending its card to `advanced_install_cards()` in `manager.py`. The renderer labels the final entry **Latest update** and places it at the bottom. Never insert new release cards earlier in the page. Update the latest-card regression assertion for the new release; retain older controls and rollback routes.
