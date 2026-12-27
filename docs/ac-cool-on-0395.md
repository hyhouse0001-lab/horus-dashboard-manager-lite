# DBM 0.3.95: On puts every AC in Cool at 70

Adds one script per AC, `horus_ac_<room>_power`, called by the dashboard's power button with `desired` on or off. On sends power, Cool, then 70. It runs in Home Assistant, so it finishes when the phone is locked right after the press. Before this, On only sent power (0.3.93) and the dashboard waited for the AC to report, which took up to 30 seconds.

- A new press ends the run before it. Off right after On drops the commands of On that were not sent yet, and is the last one.
- While Heru's own routine is setting his AC, On leaves that one alone. Off always works.
- Off or another mode from somewhere else (voice, the Frigidaire app, the AC itself) while On is running: if Home Assistant has it when the Cool command is through, 70 is not sent. If it lands between the writes of that command, the integration still sends the rest.
- Installed only on top of the released plus and minus scripts, which must not go back first. A script edited by the owner is never overwritten or deleted. Going back removes these five, and On works as before.
- No restart, no dashboard file, no AC command at install. The dashboard uses them from `experience.2-remote.14` on; an older dashboard ignores them.

Tested in horus-home-os against the real Frigidaire integration with a simulated cloud (`tests/ha_integration/test_ac_cool_on_real_frigidaire.py`). Not proven here: how long a real AC takes.
