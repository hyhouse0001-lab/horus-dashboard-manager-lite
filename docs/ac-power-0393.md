# DBM 0.3.93: On only switches an AC on

Installs one small Home Assistant component, `horus_ac_power` 1.0.0, from a pinned and reviewed horus-home-os commit. It offers one action that sends an AC its power command and nothing else. Home Assistant's own ways also send the mode and the last setpoint.

- Apply: three files in `custom_components/horus_ac_power`, one line in `configuration.yaml`, Home Assistant's configuration check, one restart. That check covers configuration.yaml; whether the component loaded shows after the restart, on the page. A failure before the restart leaves nothing behind.
- Go back: the line, then the files, one restart. Other changes in `configuration.yaml` are kept. An edited line or file stops it before anything changes.
- Offered only with the Frigidaire version it was tested with, and only if nothing of that name is there.
- No script, dashboard file or other component changes. The dashboard uses the action when Home Assistant offers it and works as before without it, so the dashboard update (horus-home-os #108) and this one can be applied and undone in any order.
- Until Home Assistant has restarted, the page says so. An outage is shown as such, not as something to repair.
