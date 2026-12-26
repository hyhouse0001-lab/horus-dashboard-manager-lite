# DBM 0.3.90: a first screen anyone can use

The first screen had seven equal buttons with technical names, and a second page had about twenty more. Now it answers three questions: what is this, is it fine, and what do I press if it is not.

- **Status:** one sentence, and one gold button only when an update waits. "The dashboard is working" means Horus reached Home Assistant and read the dashboard, and no update is interrupted. It says nothing about single devices.
- **Something wrong?** Reload the wall tablet, go back to the last version, check the connection. Going back opens a page that says what it undoes and asks once.
- **Reload** is new. It is the reload that already follows every update (`refresh_kiosk_after_apply`), at most once in 20 seconds. It changes nothing in Home Assistant.
- **Technical tools:** updates, automatic checks (with their state and only the button that changes it), cameras, artwork. **Finished projects** keeps every older install and restore step, unchanged.
- The status is read in the background and kept for 10 seconds; the page never waits longer than about 3 seconds. The full check of older system releases (about 25 seconds) runs at start, after each action and again later, instead of when the page opens. Its answer counts only if Home Assistant was reachable before and after.

Unchanged: every POST route and its guard, the form token, backups, hash checks, verification, restore and limits. No dashboard file, component, script or Home Assistant restart.

| Before | Now |
|---|---|
| Preview proposed update | See what's new (when one waits) |
| Restore previous dashboard | The dashboard looks wrong |
| Test connection | Nothing is responding |
| Sync dashboard to GitHub | Save a copy (when needed, and in Technical tools) |
| Advanced setup & maintenance | See what it is (when one waits), or Technical tools > Updates > System updates |
| Operational controls | Technical tools |
