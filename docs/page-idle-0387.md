# DBM 0.3.87: untouched pages return to Home

One approval, no Home Assistant restart, on the installed and verified centred standby lock (0.3.85). One pinned dashboard file from horus-home-os. 0.3.86 is an unreleased candidate and is skipped.

| Step | What | If it fails |
|---|---|---|
| Approve | Replaces the dashboard file and its resource entry, reads both back, reloads the wall kiosk browser | The previous file and entry return |
| Restore | The previous file and entry; the wall kiosk browser reloads | Can be repeated |

No component, script, helper, automation or configuration changes, and no device is commanded. Older releases cannot be rolled back while this one is installed; restore this one first.
