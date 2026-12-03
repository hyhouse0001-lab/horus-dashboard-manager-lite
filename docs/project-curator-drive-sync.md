# Project CURATOR — private Drive to local gallery

Candidate only; no autonomous sourcing or gallery replacement. Existing manual catalog is append-only, and the original five artwork assets are not touched. The frontend already reads the local manual catalog. No external media URLs or credentials reach the kiosk.

## Configure

Use a dedicated Google identity with Viewer access to the single approved-artwork folder (do not make it public), and a Google OAuth client with a refresh grant for https://www.googleapis.com/auth/drive.readonly. Google Drive read-only OAuth scope itself is account-wide, so the dedicated identity limits the accessible files. Enter folder ID, OAuth client ID, client secret and refresh token privately in DBM add-on configuration; never commit or paste credentials into a chat. Enable gallery_drive_enabled only after the approved index is ready. Restart DBM once for its new image/configuration; no Home Assistant Core restart is needed for subsequent artwork imports. The existing gallery_autonomous_enabled option is unrelated and stays false.

In the approved folder, maintain exactly one ordinary uploaded JSON file named HORUS Living Gallery Index.json (not a native Google Doc). Schema:
```json
{"schema":1,"works":[{"file_id":"example_file_id","source_sha256":"<64 lowercase hex SHA-256 of original>","title":"Verified original title or explicitly marked provisional title","artist":"Verified artist or Unknown","year":"Unknown","life":"","medium":"","source":"https://example.org/verified-reference","description":"A figure appears. Light shapes the scene. The composition invites reflection."}]}
```
File IDs and checksums belong only in the private Drive index, not this public repository. Optional fields accept strings, maximum 400 characters per field. Use a 3–5 sentence original description; source is required. Add only owner-approved originals, JPEG/PNG/WebP, max 12 MB and 20 megapixels. Files not referenced in the index, archives, documents, shortcuts and other folders are ignored. Source downloads are hash-verified; WebP display copies are decoded and optimized to at most 1920px and 2 MB. Existing manual import performs content-addressed, locked atomic publication.

## Operation

Open DBM > Private Living Gallery > Sync Gallery for a manual request and read the receipt. Worker checks every 15 minutes and imports up to five new works per run. On errors, existing cached images remain available; no deletion or automatic replacement of previous artwork or attribution. Drive deletions do not remove cached art. A changed source/metadata requires review. No internet means no new sync but local display continues. The worker does not log OAuth responses or expose credentials. The index is the explicit approval boundary. Keep future submissions' original image and metadata in Drive and append each approved record to the index.

## Acceptance gates

CI unit tests, ARM64 image and real WebP decode/encode must pass. Then verify using dedicated read-only credentials on HA Green: one approved image, duplicate run, unplug internet/reconnect, manual sync, offline playback, frontend refresh across kiosk/iPhone/iPad and preservation of existing artwork. No release/version bump or production activation before review. To disable, set gallery_drive_enabled false and restart DBM; existing local catalog remains untouched.
