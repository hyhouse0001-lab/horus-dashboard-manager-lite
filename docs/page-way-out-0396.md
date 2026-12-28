# DBM 0.3.96: every page has a way out, and buttons that answer

Installs two dashboard files, `horus-security-kiosk.js` (`experience.2-remote.15`) and `horus-sports-data.js`, pinned to one commit with size and SHA-256. What they change is described and tested in horus-home-os (`docs/page-way-out-0396.md`).

- Offered only when both files and their registrations are exactly the ones the last dashboard updates installed.
- Both files and both registrations are kept first. A failure at any step puts everything back; an interrupted install or an interrupted way back has its own button.
- The dashboard update below stays "applied". Its file was replaced on purpose, so it is not offered again: applying it again would undo this release. Going back brings exactly that file back.
- No component, script, configuration, restart or device command. The wall tablet reloads once.
