# Continuous Camera Intelligence — staging candidate only

No production approval, update, restart or device configuration change is authorized by this branch. Existing milestones remain untouched.

Pinned asset: HOME OS 61953eee70bc41fb7b73fef1df69806a7c09a56b (324245 bytes, SHA256 edbae3cced719f1fac7c9977dd6105ea6b6d6be97bdd823da9db007ca4bbcd00).
Native watchdog: HOME OS ff2fcaadc368bd576acd9af4c4764f37697576d2 (1.2.5). Only the fixed reporting roster and report protocol change. Existing recovery timing and modes remain intact.
Receiver 0.1.1 is a separate optional passive observation pilot, no new camera control calls. Existing doorbell action remains unchanged. Do not enable motion switching until physical tests pass.

## Release gates
- Verify CI, Python syntax and tests, JS/browser tests, ARM64 images, and exact live prior asset/native file checks before publication. Review the full diff before any merge.
- Confirm nine security players on kiosk and independent preloaded nursery stream, 8 thumbnails visible in Gallery. Monitor actual frame advancement and white dots across every in-app card/panel/gallery action. Test 10-minute sustained playback, recovery and repeated transitions; verify Reolink stays live without new sessions. Check mobile layouts and active stream continuity. True browser unload or OS background throttling is not covered.
- Native v3 reporting rejects older clients until matching asset is active; validate 8 bottom / 9 total security counts. Heru independent video is not counted by this security sensor. Existing source recovery guard remains intact.
- Motion observer requires existing authorized receiver and physical tests across all eight Blink cameras: measure event arrival, timestamp validity and per-camera mapping, at least 20 events per camera, >=95% within 2 seconds. Check for missed pushes and duplicates. Only after passing, owner may create/enable input_boolean.horus_motion_switching_verified (default OFF). Test Heru local motion independently; switching never creates a stream, maximum 15 seconds, no restart/extension, ends early when Blink white dot is lost. Manual overlays, Gallery, alarms and sound popup take priority; no interruption to those interactions.
- Heru's proposed LAN address 192.168.1.157 is NOT yet applied. Generic camera is attached to the existing internal Nanit relay; verify which source actually needs the IP change without exposing credentials or replacing a working relay endpoint. Preserve audio, path, protocol, credentials and preload.
- Rollback: use guarded transaction restore while pending. On successful completion, preserve snapshots and use approved recovery procedure; never overwrite Golden Milestone.
