# DBM 0.3.83: AC target sync at power-on

One approval, one Home Assistant Core restart, on the installed and verified 0.3.82 release. Source: horus-home-os issue #92 and its `docs/ac-startup-sync-release.md`.

| Step | What | If it fails |
|---|---|---|
| Approve | Replaces the three `horus_ac_read` files (1.0.0 to 1.1.0) one by one, Core check, one restart | 1.0.0 is put back; no restart |
| After the restart | Waits up to 24 hours for `sensor.horus_ac_read` 1.1.0 `ready`. Asks Frigidaire for nothing | The 0.3.82 dashboard keeps working; the page says why |
| Activate | The dashboard file, read back | The 0.3.82 file returns; one press tries again |
| Restore | The dashboard file, then the 1.0.0 files; one restart | Can be repeated |

The AC scripts and `configuration.yaml` are not touched. No step commands an AC. 0.3.82 and older cannot be rolled back while this one is staged or installed.
