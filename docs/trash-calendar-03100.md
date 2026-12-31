# DBM 0.3.100: the trash line follows the city's calendar

Installs one `input_text` helper and one dashboard file, `horus-security-kiosk.js` (`experience.2-remote.17`), pinned to one commit with size and SHA-256. A settings file from the same commit names the calendar, zone, days and phones; it is kept in `/data` and is not in this repository.

- `trash_calendar.py` reads the calendar's public JSON feed every 30 minutes (10 after a failure), only while this release is installed. Titles and dates decide. A description counts only if it names its own event's date. A notice for our zone that is not understood is logged once. It writes the result to the helper; the dashboard does the wording.
- One alert per phone and canceled trash day: noon to 10 PM the day before, or 6 AM to 3 PM if the news is about today. Who was told is kept in `/data`, so a restart does not repeat it. A phone that was not reached is tried again every five minutes; after an answer that came too late, three times at most, since the phone may have it.
- The calendar must answer before anything is changed. An outage later changes nothing; the dashboard says so itself after 24 hours.
- Offered only on top of 0.3.98, unchanged, and only if the helper name is free. Helper first, file last; going back the other way round. A failure at any step puts everything back, and an interrupted step has its own button. Later edits are never overwritten or deleted.
- No component, automation, configuration line or restart. The wall tablet reloads once.
