# HORUS Dashboard Manager Lite v0.2.4

**One dashboard, no copy/paste.** This Home Assistant add-on reads and edits only `fuller-family-test`, using the Home Assistant Core WebSocket API with Supervisor authentication.

## Safeguards
- The Home Assistant WebSocket command allowlist contains only `lovelace/config` and `lovelace/config/save` for the exact `fuller-family-test` URL path.
- The add-on is reachable via Home Assistant admin-only ingress; no host ports are published.
- Live dashboard configuration and changes are synchronized through the **private** `hyhouse0001-lab/horus-home-os` GitHub repository.
- GitHub credential is stored only in the add-on's password-type configuration and read from `/data/options.json`. Do not disclose credentials.
- Every proposed change requires an owner click in the add-on Web UI. There is no automatic remote push/deploy endpoint.
- The live configuration hash must match the original synchronized snapshot before an apply is allowed.
- A copy of the previous config is saved on the add-on's persistent `/data` volume before writing. Save is verified and rollback is available.
- The editor blocks new direct `lock.unlock` and `alarm_control_panel.alarm_disarm` card shortcuts until separately reviewed.
- This add-on does not execute GitHub code, shell scripts, or Home Assistant device actions.

For setup, see [INSTALLATION.md](../INSTALLATION.md). The public repository contains source code only, not the household dashboard.

## v0.2.4 narrow household exception
Although Lovelace synchronization remains restricted to `fuller-family-test`, clicking **Install Family Controls** explicitly opts in to create one named Home Assistant toggle helper and four pre-defined scripts. The operation accepts no arbitrary script bodies, entity IDs or external commands from the browser or GitHub. It is not performed automatically by applying a dashboard proposal. It requires a separate approval click.

The 15-second updater is an independent add-on with its own Supervisor manager permissions, not included in the Dashboard Manager runtime.

## v0.3.19 fixed app configuration staging
The admin-only DBM ingress can review `app_config/nanit_relay.proposal.json` in the existing private HORUS home-os repo. It supports only the installed `002bc97a_horus_nanit_relay` v0.1.3, only two private IPv4 settings, no arbitrary app/path/payload. The Supervisor manager role is necessary for cross-app options reads and writes; HA grants a broader capability than this application's deliberately narrow allowlist. Do not install if that expanded permission is unacceptable. Preview binds the exact proposal revision and current options via HMAC; Apply requires existing CSRF approval. A password is generated on-device if empty; full options backups stay mode 0600 in /data. Rollback is separate and refuses drift. No activation, port mapping, restarts, token exports or dashboard changes. Existing enrollment is untouched. Actual HA Supervisor permission and options readback are live acceptance checks.
