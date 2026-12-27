# DBM 0.3.92: living room On shows the Apple TV home screen

The owner asked for one press that wakes the TV and the Apple TV and shows the Apple TV home screen. Until now an Apple TV that was already awake got nothing, so what it had paused came back.

| When On is pressed | Apple TV |
|---|---|
| TV off | Woken together with the TV, then its home screen, also when something was paused |
| TV on, something playing | Nothing is sent |
| TV on, nothing playing | Home screen |

- The home screen is asked for by holding Back, which Apple documents as going to the Home Screen. The TV button can open the Apple TV app instead, depending on a setting, and a second press does something else.
- It is sent by a script of its own (`horus_living_atv_home`), at the same time as the TV is woken. An Apple TV that does not answer never delays or fails the TV request.
- Off drops a home request that is still waiting. Opening Home or an app from the remote page goes there itself, so nothing is added to it.
- "TV on" is what Home Assistant last heard, up to about 10 seconds old. Pressed right after the TV was switched off with its own remote while the Apple TV still plays, On wakes the TV without going to the home screen.

One script is added and `horus_living_remote_power` is replaced, on top of the 0.3.91 TV buttons, which must go back second. No restart, no dashboard file, no command at install.

Not proven here: that the TV shows the Apple TV's input when it wakes. An Apple TV that wakes from sleep switches the input over HDMI if that is enabled; for one that is already awake no source confirms it. Tests use Home Assistant's real integrations with a simulated TV and Apple TV.
