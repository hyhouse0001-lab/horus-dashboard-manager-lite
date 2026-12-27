# DBM 0.3.91: TV buttons without SmartThings

SmartThings needs a paid plan since December 15, 2026. Both TV power scripts used it as the only way to send and to check, so On and Off sent nothing and failed after a minute. The owner declined the plan and asked for wake over the network.

| | Living room | Bedroom |
|---|---|---|
| Off | Samsung TV integration, on the home network | The same, once the TV is paired with Home Assistant. Until then: a failure at once |
| On | Wake-on-LAN, and the Apple TV over HDMI as before | Wake-on-LAN |
| Says on or off | The TV itself | The TV itself once paired; before that, the network media player |

## The power key toggles

The integration switches a Samsung TV off with the power key. The same key switches it on. So:

- It is pressed only when the TV was asked after the request, and said it is on.
- For 20 s after a press the integration answers "off" by itself. Only a later report counts.
- When the Apple TV goes to sleep it can switch the TV off over HDMI, so the TV is looked at 15 s later. Without that, the key would switch it on again.
- Only the integration's *remote* is believed. Its media player is also rewritten, unchanged, by update_entity calls and volume events.
- An "on" from before a recent Off is not believed either: On keeps trying until the TV says so again.

An Off that needs the key while the Apple TV is awake therefore takes about 15 s, and the answer about 20 s more.

## Install and go back

One approval, no restart, no TV command. Adds one Wake on LAN entry if there is none, with a placeholder address: it only makes Home Assistant offer the action, and its button does nothing. The TVs' addresses are read from Home Assistant when needed and are not stored here. Then four new scripts and four replaced ones (`horus_living_tv_power`, `horus_bedroom_tv_power`, `horus_living_remote_power`, `horus_living_open`). Going back restores the released four exactly and removes the rest. An edited script is never overwritten.

## Not proven here

Whether each TV wakes over the network. That depends on its own setting ("Power On with Mobile", also called IP Remote or Remote Access) and on Wi-Fi standby. Tests use Home Assistant's real integrations with a simulated TV (`tests/ha`).
