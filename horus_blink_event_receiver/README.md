# HORUS Blink Event Receiver

Independent fallback for the existing Alexa doorbell routine. Uses CoreyHayward/ha-blink-live-events v0.1.4's ARM64 receiver and its durable delivery worker, with a narrow in-process adapter rather than installing its additional Home Assistant custom component. No camera integration replacement, no dashboard changes, no Home Assistant Core restart. Only the existing script.horus_doorbell_live_view can be called. The app is isolated, has no exposed host port, uses admin-only ingress, and does not map HA configuration.

Install in the existing HORUS app store, start, open Web UI, choose Authorize Blink, follow the Blink-hosted sign-in link, and paste the callback only into the app's private field. No password or MFA is requested by HORUS. After authorization, test a physical press and a motion-only event. Logs should show FCM connection and a successful delivery; check the script's last_triggered and kiosk visually. Then enable Start on boot. Alexa remains unchanged. Stop/uninstall this app to roll back.

This is an experimental unofficial cloud push receiver, not a guarantee of independent physical notification generation: Blink itself can suppress notifications. It accepts a missing camera name because the household currently has one Blink doorbell; if another is installed, revisit scoping. Eight-second coalescing with Alexa may intentionally ignore repeated presses during that interval. Rejects stale receipts, non-doorbell events, and malformed IDs. Upstream keeps private raw push history and registration state under /data/horus-blink; protect backups, monitor storage, and do not publish logs. Token re-registration may be required. Build and physical tests must pass before relying on this backup.

## 0.1.2 transport candidate

Keeps the existing independent registration and upstream v0.1.4 image. Each reconnect receives a separate socket handler and stop event; heartbeat is capped at 30 seconds, and the inbound-only monotonic watchdog reconnects after 75 seconds without incoming data. Outgoing writes do not extend that deadline. TLS buffered plaintext is drained before waiting on the file descriptor. Reconnect retries back off to 60 seconds. Allowlisted classification and rejection diagnostics do not include raw messages, titles, descriptions or credentials. The existing motion age limit and doorbell script path are unchanged.

Validation: after approval and install, verify the receiver reconnects without reauthorization, record provider-to-HA delay for physical motion across all eight cameras, confirm the separate doorbell press path and inspect battery use. Confirm dashboard playback visually or with authorized display telemetry. Do not assert immediate delivery on the basis of a heartbeat or simulated test. Rollback requires restoring the 0.1.1 add-on from a pre-update backup while retaining its private registration data; do not erase or re-register the Blink session simply to roll back code. No changes to HA Core, Alexa or camera arming.

## 0.1.3 VELOCITY candidate

The Dec 4 17:14–17:16 ET physical walk produced ordinary cv_motion on Back Door and Front Door Bell, and smart_video_description only on six other mapped cameras. This version accepts the exact known description event type on mapped non-doorbell cameras as a secondary display observation. It never interprets a doorbell description as a press or triggers a doorbell script on motion. AI descriptions are not evidence of physical motion onset. Known Faces and Quick Notifications remain user-controlled; no settings changed.

An in-process bounded queue forwards eligible new FCM motion immediately, before the upstream private journal scan. The existing durable worker still handles retry and recovery. One shared delivery gate deduplicates IDs and coalesces related description fallback events; raw motion retains priority. Strict timestamp, mapping, schema and age checks remain. No new camera polling or extra registrations. Queue full/failure falls back to durable delivery. Real event delivery latency must be measured; the cloud may not deliver an early notification while Known Faces is enabled.

Before release: pass safety and actual ARM64 image regression, back up 0.1.2 registration, verify login and eight camera motion paths, separate press path, delayed/duplicate handling, and display timing. Never publish raw payload, title or descriptions. Rollback to pre-update 0.1.2 backup if receiver fails; preserve registration.

## 0.1.4
Fix fast-lane eligibility for FCM IDs already inserted by the upstream raw-message callback. The shared delivery gate still deduplicates fast and durable delivery; stale provider timestamps cannot enter the fast lane. No changes to login, recording, Alexa or Known Faces.
