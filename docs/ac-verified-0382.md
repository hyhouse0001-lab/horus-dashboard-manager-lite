# DBM 0.3.82: verified AC setpoints

One approval, one Home Assistant Core restart. Source: horus-home-os issue #92 and its `docs/ac-verified-setpoint-release.md`.

| Step | What | If it fails |
|---|---|---|
| Offered | Only on the installed, verified 0.3.81 release with unedited AC scripts and Frigidaire 0.4.6 / library 2.0.1 on disk | The card names the installed version and has no button |
| Approve | Adds `horus_ac_read` and its one line in `configuration.yaml`, runs the Core check, restarts Core once | Removed again; no restart |
| After the restart | Waits up to 24 hours for `sensor.horus_ac_read` = `ready` and a verified read of the ACs. Survives a restart of DBM | The AC buttons keep working as before; the page says why |
| Activate | The five AC scripts, then the frontend; each read back | The released scripts and frontend return; one press tries again |
| Restore | The frontend, the released scripts, then the component and its line; one Core restart | Can be repeated; the component goes last |

No step commands an AC. The releases below cannot be rolled back while this one is staged or installed. Other edits to `configuration.yaml` made since are kept.
