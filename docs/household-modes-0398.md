# DBM 0.3.98: Home, Sleep and Away set the heat

Installs two `input_select` helpers, two scripts and one dashboard file, `horus-security-kiosk.js` (`experience.2-remote.16`), pinned to one commit with size and SHA-256. What they do is described and tested in horus-home-os (`docs/household-modes.md`).

- The card states the three temperatures and asks for the one of Away. Approving is that confirmation. Nothing is sent to the thermostat at install; the first press of a mode does that.
- Offered only on top of the release below, unchanged, and only if nothing else uses the names. Refused on a Home Assistant older than 2026.10, the oldest the scripts were run on.
- Helpers and scripts come first and must answer, the dashboard file is last. Going back starts with the file. So the new buttons are never live without what they call.
- A failure at any step puts everything back; an interrupted install or an interrupted way back has its own button. A script, helper or file edited later is never overwritten or deleted.
- `household_climate_presets.py` is byte-identical with the one tested in horus-home-os; a test holds its SHA-256.
- The dashboard update further below stays "applied", as with 0.3.97. The way back of 0.3.97 is offered again once this release was taken back.
- No component, configuration line or restart. The wall tablet reloads once.
