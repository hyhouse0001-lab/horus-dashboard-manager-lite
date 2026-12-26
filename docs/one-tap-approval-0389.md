# DBM 0.3.89: Preview and Approve

**What was wrong.** Approve asked Home Assistant about every earlier release before it began, about 25 seconds, with nothing on the screen. Each extra tap waited in line and repeated that, and blocked Preview. An update that was already applied then answered "Dashboard changed since sync".

**Now**

- Approve asks only what can refuse a dashboard proposal: an open Instant AC journal. The other checks never had a rule for `/apply`, `/rollback` or `/sync`. Steps of other releases keep every check.
- One approval runs at a time. Another tap is answered at once with "Still working", and that page opens the result by itself. Nothing is queued.
- An applied proposal answers "Already applied. Nothing to do." It is offered again after a restore, or when its files are no longer installed. An interrupted update still asks for recovery. No proposal answers "No update is waiting."
- If an approval fails, Preview shows why, even when the result page was lost.
- If the dashboard really changed, the page says so and has the Sync button.
- Buttons say "Working…" after the first tap. This is one nonce-locked script; without it the server rules above still hold.

Unchanged: approval by the owner, exact proposal and asset hashes, live base check, backup, verification, automatic rollback, restore and all size limits. No dashboard file, component, script or Home Assistant restart.
