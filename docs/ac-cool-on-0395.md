# DBM 0.3.95: On puts every AC in Cool at 70

Adds one script, `horus_ac_cool_on`. The dashboard's On button calls it with the AC: power, Cool, then 70. It runs in Home Assistant, so it finishes when the phone is locked right after the press. Before this, On only sent power (0.3.93) and the dashboard waited for the AC to report, which took up to 30 seconds.

- Only the five known ACs. While Heru's own routine is setting his AC, the script leaves that one alone.
- An AC that is switched off or given another mode while the script runs is left as it is.
- Installed only on top of the released plus and minus scripts. A script edited by the owner is never overwritten or deleted. Going back removes this one, and On works as before.
- No restart, no dashboard file, no AC command at install. The dashboard uses it from `experience.2-remote.14` on; an older dashboard ignores it.

The script is tested in horus-home-os against the real Frigidaire integration with a simulated cloud (`tests/ha_integration/test_ac_cool_on_real_frigidaire.py`). Not proven here: how long a real AC takes.
