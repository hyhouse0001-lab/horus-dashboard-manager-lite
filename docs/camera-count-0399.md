# DBM 0.3.99: the camera history count no longer holds up the wall tablet's reports

Replaces three files of `horus_blink_recovery` (1.5.4 → 1.5.6), pinned to one commit with git blob and size: one database index and the version. What it does is described and tested in horus-home-os (#114).

- Offered only on the exact 1.5.4 files. A verified copy is written to `/data/horus-camera-count.before` first, and deleted once the 1.5.4 files are back.
- The component folder is swapped as a whole. Prepared folders stay outside `custom_components`, because Home Assistant looks into every folder there.
- A failure, also of the configuration check, puts the 1.5.4 files back. An add-on stop at any step leaves a button to go back or lets the update be repeated. Files changed later by anybody else are never overwritten.
- One Home Assistant restart, asked for only when neither sleep switch is on. Otherwise the change starts with the next restart, and the page says so.
- The Nanit coverage release from 0.3.78 owns the files below. It counts as installed while this one is, and can be taken back only after it.
- The index stays in the history file after going back; 1.5.4 works with it.
- No dashboard file, script, helper, setting or configuration line.
