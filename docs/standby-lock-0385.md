# DBM 0.3.85: centred lock on the standby screen

One approval, no Home Assistant restart, on the installed and verified AC target sync (0.3.83 or 0.3.84). One pinned dashboard file from horus-home-os.

| Step | What | If it fails |
|---|---|---|
| Approve | Replaces the dashboard file and its resource entry, reads both back, reloads the wall kiosk browser | The previous file and entry return |
| Restore | The previous file and entry; the wall kiosk browser reloads | Can be repeated |

Presentation only: no component, script, helper, automation or configuration changes, and no device is commanded. Older releases cannot be rolled back while this one is installed; restore this one first.
