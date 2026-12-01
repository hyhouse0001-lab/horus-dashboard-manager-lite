# HORUS engineering standard — integration compatibility and redundancy

Status: **permanent**, owner-directed (2026-11-30). Applies to every change in
`hyhouse0001-lab/horus-home-os` and `hyhouse0001-lab/horus-dashboard-manager-lite`:
dashboard code, DBM, add-ons, custom integrations, packages, automations and scripts.

## The rule

| Situation | Decision | What to do |
|---|---|---|
| Native functionality works reliably | **KEEP** | Leave it alone. Consume its state/events. |
| Native functionality lacks something HORUS needs | **COMPLEMENT** | Build only the missing capability, on top of the native owner. |
| Two components do the same job | **CONSOLIDATE** | Pick one authoritative owner; keep every required behaviour. |
| Components interfere (compete for a device, session, slot, lock or resource) | **CORRECT** | Fix the architecture, not the symptom. |
| Code is demonstrably obsolete or unreachable | **RETIRE** | Remove only after dependency analysis and regression tests. |
| Redundancy gives real fault tolerance or an independent fallback | **KEEP** | Document why it is intentional. |

No code is added "for improvement's sake". If the existing implementation is sufficient, the correct change is none.

## Required before any new mechanism is implemented

Every PR that adds or changes a poller, watchdog, recovery path, stream/player, subscription, timer, automation,
integration reload, cache/preload or device command must include an **Integration & Redundancy Assessment** in its
description:

1. **Owner.** Which component is the authoritative owner of this function today (native integration, HA core,
   add-on, DBM, frontend)? Cite the source file/entity.
2. **Overlap search.** List every other component that already performs, schedules, caches, recovers or commands the
   same thing (search both repositories, installed integrations, automations and the dashboard). State the result.
3. **Decision.** KEEP / COMPLEMENT / CONSOLIDATE / CORRECT / RETIRE, with the evidence.
4. **Contention check.** Could this compete with a native integration for a single-owner resource (camera push
   target, stream slot, account session, lock command, config-entry reload, kiosk refresh)? If yes, name the owner and
   the arbitration rule.
5. **Budget.** Steady-state requests per day, background CPU/process spawns, network traffic and battery/cloud impact;
   the idle (healthy-system) cost must be justified.
6. **History.** Why did the existing mechanism get introduced (commit/handback/incident)? Do not resurrect retired
   behaviour or remove a deliberate fallback.
7. **Lifecycle.** What turns it off, cleans it up and rolls it back? Settings written to Home Assistant (preferences,
   options, automations) must have a matching removal path when the design is superseded.
8. **Evidence class.** Mark each claim as *source-confirmed*, *live-confirmed*, *simulated* or *hypothesis*.

Reviewers (ChatGPT, owner) reject changes that skip the assessment.

## Ownership principles

- One authoritative owner per device state, stream, recovery action and scheduled job.
- HORUS consumes native state and events instead of polling a second time.
- HORUS recovery is targeted and tiered *after* native recovery, sharing its cooldowns and ledgers; it never
  competes with it.
- Frontends never write Home Assistant configuration or preferences as a side effect of being displayed.
- Never stop, reset or take over a session HORUS did not start.
- Preserve the Golden Milestone, protected snapshots, approval gates and every rollback path.
