# DBM 0.3.96: living room Volume follows the Apple TV

Volume + and − in the living room did nothing, because the HomePods report no level while they play the TV's sound. The one script behind them now steps from the level the Apple TV reports. A small component, `horus_living_volume` 1.0.0, finds a level that was not reported yet: one real press of Volume up, one of Volume down.

- Apply: three files in `custom_components/horus_living_volume` from a pinned and reviewed horus-home-os commit, one line in `configuration.yaml`, Home Assistant's configuration check, then one released script replaced. A failure at any step puts everything back.
- The script works before the component is loaded. So Home Assistant restarts only if both sleep switches are plainly off; unknown counts as asleep. Otherwise the search starts with the next restart, and the page says so.
- Go back: the released script first, then the line, then the files, with the same restart rule. Other changes in `configuration.yaml` are kept. An edited script, line or file stops it before anything changes.
- Offered only if the released script is unchanged and nothing of the component's name is there. The remote release below cannot go back first.
- No dashboard file and no volume command at install.

Tests here cover files, script, record, page and restart rule. The script and the component run in horus-home-os (`tests/ha_integration/test_living_volume_real_pyatv.py`) in a real Home Assistant with its own Apple TV player and pyatv classes. Not proven: whether the real Apple TV answers the plain volume key when its sound goes to HomePods. If it does not, no level is sent.
