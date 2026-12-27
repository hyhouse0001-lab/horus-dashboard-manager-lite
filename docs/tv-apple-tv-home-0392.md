# DBM 0.3.92: living room On shows the Apple TV home screen

The owner asked for one press that wakes the TV and the Apple TV and shows the Apple TV home screen. Until now an Apple TV that was already awake got nothing, so what it had paused came back.

| When On is pressed | Apple TV |
|---|---|
| TV off | Woken together with the TV, then its home screen, also when something was paused |
| TV on, something playing | Nothing is sent |
| TV on, nothing playing | Home screen |

- The home screen is asked for by holding Back, which Apple documents as going to the Home Screen. The TV button can open the Apple TV app instead, depending on a setting, and a second press does something else.
- The wait for the Apple TV (`horus_living_atv_home`) runs beside the TV request, so an Apple TV that does not answer never delays or fails it. The key itself (`horus_living_atv_home_key`) is a script that nothing stops: a hold that is cut off would leave the key down.
- Off, Home and the app buttons drop a home request that is still waiting and let a key that is down go first. An app always wins over the home screen of On, whichever was pressed first; for 30 seconds after one was opened, On does not go home, even after an Off in between.
- On right after Off wakes the Apple TV again, also while Home Assistant still shows it awake. Within about 3 seconds of an Off that stopped something playing, it may come back without the home screen; press On again.

What counts as playing is what Home Assistant shows:
- Loading, seeking and stopped count as not playing.
- A TV that uses another input or its own app counts as "nothing playing". On then goes to the Apple TV home screen, which may switch the input.
- "TV off" is up to about 10 seconds old, and one failed poll also reads as off. If something plays and the TV is really on, On then goes to the home screen. An unknown or unavailable TV is not taken for off.
- The other way round, a TV just switched off with its own remote still reads as on. If the Apple TV still plays, On wakes the TV without going home.

Two scripts are added and two replaced (`horus_living_remote_power`, `horus_living_open`), on top of the 0.3.91 TV buttons, which must go back second. No restart, no dashboard file, no command at install.

Not proven here: that the TV shows the Apple TV's input when it wakes. An Apple TV that wakes from sleep switches the input over HDMI if that is enabled; for one that is already awake no source confirms it. Tests use Home Assistant's real integrations with a simulated TV and Apple TV.
