"""HORUS nursery sleep-transition controller (STABILIZATION Workstream B, review round 2).

Pure asyncio, no Home Assistant imports: Home Assistant is reached only through the
adapter (state reads, service calls, clock, persistence, publication), so every path is
unit-testable with a fake house. All entry points run on the event loop.

Contract
  * Authority: every on/off change of the effective sleep helper is one transition with a
    monotonically increasing generation, whichever interface caused it.
  * Ownership: only the current generation may publish the current-transition sensor or
    write the authoritative persisted record. A superseded transition is moved to a
    bounded history and never touches the current record again. Every snapshot carries
    (generation, seq) so a delayed or reordered write can be detected and dropped.
  * Serialization: one lock per device. A new transition cancels the previous transition
    task *and* any cooling still in flight before it issues its own commands, so the
    latest valid intent is always the last command sent.
  * Awake: media_stop the Hatch (the only stop ha_hatch supports) and turn the AC off.
    Asleep: start the Hatch. The AC is never turned on except by approve_cooling for the
    current asleep transition, executed under the approving person's own HA user context
    (Home Assistant enforces that user's entity permissions on the climate call).
  * Manual override: a command from a signed-in person that targets the Hatch or AC by
    any selector (entity, device or area, resolved by the adapter) after a transition
    starts stops HORUS retries for that device, and makes a later cooling approval for
    that transition stale. It is never undone.
  * Verification is of *reported state*: the expected state must hold SETTLE_S inside the
    window; reaching it at the deadline is not enough. Each step records whether a state
    change was observed or the state was already as intended (weaker evidence). Physical
    verification is a separate, owner-performed check.
  * Unknown helper states never cause a transition; startup restores are ignored; a
    transition cut off by a restart is reported as interrupted, never replayed.
"""
import asyncio
import logging

from . import reconcile

_LOG = logging.getLogger(__name__)
from .transition import Transition, resolve_targets  # noqa: F401  (re-exported)

HELPER = "input_boolean.horus_heru_sleeping"
HATCH = "media_player.herus_room_hatch_media_player"
AC = "climate.herus_room_herus_ac"
NANIT = "sensor.horus_nanit_sleep_status"
DEVICES = {"hatch": (HATCH, "media_player"), "ac": (AC, "climate")}

COOL_TARGET_F = 65
HATCH_DEFAULT_SOUNDS = ("WhiteNoise", "White Noise")
VERIFY_S = 10.0          # bounded wait for the reported state
SETTLE_S = 1.5           # the reported state must hold this long inside the window
ATTEMPTS = 2             # one command plus one bounded retry
POLL_S = 0.25
APPROVAL_WINDOW_S = 300.0
RECENT_S = 60.0          # an earlier HORUS command may still be in flight to the cloud
HISTORY_MAX = 20
UNSET = (None, "unknown", "unavailable")
FAILED = ("not_confirmed", "unavailable", "unsupported", "no_sound_available")

# MediaPlayerEntityFeature bits (Home Assistant core). ha_hatch exposes 89092 =
# PLAY 16384 | STOP 4096 | SELECT_SOUND_MODE 65536 | VOLUME_SET 4 | VOLUME_STEP 1024 | SELECT_SOURCE 2048.
F_VOLUME_SET, F_STOP, F_PLAY, F_SELECT_SOUND_MODE = 4, 4096, 16384, 65536


class Controller:
    def __init__(self, adapter, options=None):
        self.a = adapter
        o = options or {}
        self.hatch_enabled = o.get("hatch_enabled", True)
        self.hatch_sound = o.get("hatch_sound")           # None: keep the device's current sound
        self.hatch_volume = o.get("hatch_volume")         # None: keep the device's current volume
        self.generation = 0
        self.current = None
        self.last = None
        self.history = []                                 # superseded / finished, newest last
        self.task = None
        self.cooling = None                               # (transition, task) for one in-flight approval
        self.started = False                              # set once Home Assistant has fully started
        self.our_contexts = {}                            # context id -> None, insertion-ordered (oldest first)
        self.last_cmd = {}                                # entity -> time HORUS last commanded it
        self.effects = []                                 # (entity, states a HORUS command can produce, at)
        self.locks = {d: asyncio.Lock() for d in DEVICES}

    # ------------------------------------------------------------------ events (event loop only)
    def on_helper(self, old, new, user_id=None, context_id=None, parent_id=None):
        """One state_changed event of the sleep helper. Returns the new Transition or None."""
        if not self.started or old in UNSET or new not in ("on", "off") or old == new:
            return None
        if context_id in self.our_contexts:
            return None
        self.generation = max(self.generation, int((self.last or {}).get("generation") or 0)) + 1
        t = Transition(self.generation, "asleep" if new == "on" else "awake",
                       "manual" if user_id else "automatic", user_id, self.a.now(), context_id)
        previous = self.current
        self.current = t                              # ownership moves before anything else runs
        if previous is not None:
            if previous.outcome == "in_progress":
                previous.superseded = True
                previous.outcome = "superseded"
                previous.finished = self.a.now()
            self._archive(previous)
        old_task, old_cooling = self.task, self.cooling
        for task in (old_task, old_cooling[1] if old_cooling else None):
            if task is not None and not task.done():
                task.cancel()
        self.cooling = None
        self._publish(t)
        self.task = self.a.create_task(self._run(t, [x for x in (old_task, old_cooling and old_cooling[1]) if x]))
        return t

    def on_service_call(self, domain, service, entity_ids, context_id, user_id=None, at=None):
        """A command from a signed-in person (not HORUS, not an automation) to a managed device
        after the current transition started is a deliberate manual override for that device."""
        t = self.current
        if context_id in self.our_contexts or t is None or not user_id:
            return
        ids = set(entity_ids or ())
        for device, (entity, dom) in DEVICES.items():
            if (entity in ids or "all" in ids) and reconcile.attributed(domain, service, dom):
                t.overrides[device] = (self.a.now() if at is None else at, service)
                s = t.steps.get(device)
                if s and s["outcome"] in ("pending", "in_progress", "awaiting_approval"):
                    s["outcome"] = "manual_override"
                    s["override"] = service
                self._publish(t)

    def on_device_state(self, entity, old, new, context_id=None, user_id=None, old_target=None, new_target=None):
        """A state change of a managed device with no HORUS context. Attributed person commands are
        already overrides; anything else is reconciled (reconcile.classify): a change away from
        HORUS's intent that no recent HORUS command explains is newer external intent.

        For the AC, a setpoint change with the mode unchanged (Frigidaire app, thermostat buttons)
        is a caregiver decision too: old_target/new_target are reconcile.setpoint() values."""
        t = self.current
        device = {HATCH: "hatch", AC: "ac"}.get(entity)
        setpoint_only = (device == "ac" and old == new and old not in UNSET and old_target is not None
                         and new_target is not None and old_target != new_target)
        if t is None or device is None or (old == new and not setpoint_only) or old in UNSET \
                or context_id in self.our_contexts:
            return None
        if device in t.overrides:
            return "attributed"
        s = t.steps.get(device)
        if s is None:
            return None
        now = self.a.now()
        live = s["outcome"] in ("pending", "in_progress", "awaiting_approval")
        if not live and not (s["outcome"] == "verified" and now - (t.finished or now) <= RECENT_S):
            return None
        if setpoint_only:
            verdict = reconcile.classify_setpoint(s, new_target, entity, self.effects, now, RECENT_S, COOL_TARGET_F)
            if verdict in ("ack", "horus_echo"):
                reconcile.observe(self.effects, entity, reconcile.setpoint_token(new_target))
        else:
            verdict = reconcile.classify(device, s, new, entity, self.effects, now, RECENT_S)
            if verdict in ("ack", "horus_echo"):
                reconcile.observe(self.effects, entity, new)
        key = (new, new_target) if device == "ac" else new
        if verdict == "external" and s["outcome"] in ("pending", "in_progress"):
            # A step HORUS is still driving: only a change that persists (checked in _verify) stops it.
            if t.candidates.get(device, (None,))[0] != key:   # the poller and the listener see the same change:
                t.candidates[device] = (key, now)              # keep its first-seen time, never restart the clock
            return "candidate"
        t.candidates.pop(device, None)
        if verdict == "external":
            self._external(t, device, s, new, now, target=new_target if setpoint_only else None)
        elif verdict == "horus_echo" and s["outcome"] == "verified":
            # An older, superseded HORUS command landed after this step verified (out-of-order cloud
            # delivery). Never left as a false success; never "corrected" automatically either, since a
            # person using the vendor app at the same moment would look identical.
            s.update(outcome="not_confirmed", reverted={"state": new, "at": now, "cause": "late_horus_command"})
            if t.outcome not in ("in_progress", "superseded", "interrupted"):
                t.outcome = self._summarize(t)
            self._publish(t)
        return verdict

    def _external(self, t, device, s, state, now, target=None):
        t.external[device] = (now, state)
        extra = {"external_setpoint": list(target)} if target is not None else {}
        if s["outcome"] in ("pending", "in_progress", "awaiting_approval"):
            s.update(outcome="external_change", external_state=state, **extra)
        else:
            s["changed_after"] = {"state": state, "at": now, **extra}
        self._publish(t)

    def interrupted(self, saved):
        """Startup: the persisted current record; if it was in progress a restart cut it off."""
        if isinstance(saved, dict) and saved.get("outcome") == "in_progress":
            saved = {**saved, "outcome": "interrupted", "finished_at": self.a.now(), "seq": int(saved.get("seq") or 0) + 1}
            saved["steps"] = {k: {**s, "outcome": "interrupted" if s.get("outcome") in ("pending", "in_progress") else s.get("outcome")}
                              for k, s in (saved.get("steps") or {}).items()}
        if isinstance(saved, dict):
            # An approval prompt cannot outlive the transition it belonged to (approval now answers stale_transition).
            saved["steps"] = {k: {**s, "outcome": "expired"} if s.get("outcome") == "awaiting_approval" else s
                              for k, s in (saved.get("steps") or {}).items()}
        self.last = saved if isinstance(saved, dict) else None
        if self.last:
            self.generation = int(self.last.get("generation") or 0)
            self.a.publish(self.last)
            self.a.save(self.last)
        return self.last

    # ------------------------------------------------------------------ ownership
    def _publish(self, t):
        """Only the current generation may touch the current sensor and authoritative record."""
        if t is not self.current:
            return False
        t.seq += 1
        snap = t.snapshot()
        self.a.publish(snap)
        self.a.save(snap)
        return True

    def _archive(self, t):
        self.history.append(t.snapshot())
        del self.history[:-HISTORY_MAX]
        self.a.record_history(self.history[-1])

    def _alive(self, t, device=None, since=None):
        if self.current is not t or t.superseded:
            return False
        if device is None:
            return True
        ov = t.overrides.get(device) or t.external.get(device)
        return ov is None or (since is not None and ov[0] < since)

    def _state(self, entity):
        s = self.a.state(entity)
        return (None, {}) if s is None else s

    def _recent(self, entity, t):
        at = self.last_cmd.get(entity)
        return at is not None and at < t.started + 1e-6 and self.a.now() - at < RECENT_S

    async def _call(self, domain, service, data, user_id=None):
        ctx = self.a.new_context(user_id)
        self.our_contexts[ctx] = None
        if len(self.our_contexts) > 400:                  # drop the oldest only; the newest (in flight) always stay
            for old in list(self.our_contexts)[:200]:
                del self.our_contexts[old]
        self.last_cmd[data.get("entity_id")] = self.a.now()
        self.effects = [e for e in self.effects if self.a.now() - e[2] <= RECENT_S][-50:]
        self.effects.append([data.get("entity_id"), reconcile.produced_states(domain, service, data), self.a.now(), False])
        try:
            await self.a.call(domain, service, data, ctx)
            return True
        except asyncio.CancelledError:
            raise
        except Exception as exc:                      # recorded, never raised past the controller
            return type(exc).__name__

    async def _verify(self, t, device, entity, ok, since):
        """True only if ok() held continuously for SETTLE_S inside the window. Reaching the
        expected state at (or after) the deadline is not verification."""
        deadline = self.a.now() + VERIFY_S
        held_since = None
        prev, prev_attrs = self._state(entity)
        prev_target = reconcile.setpoint(prev_attrs) if device == "ac" else None
        while True:
            if not self._alive(t, device, since):
                return None
            state, attrs = self._state(entity)
            now = self.a.now()
            target = reconcile.setpoint(attrs) if device == "ac" else None
            if state != prev or target != prev_target:
                self.on_device_state(entity, prev, state, old_target=prev_target, new_target=target)
            prev, prev_target = state, target
            key = (state, target) if device == "ac" else state
            cand = t.candidates.get(device)
            if cand is not None and cand[0] != key:
                t.candidates.pop(device, None)       # a bounce, not intent
                cand = None
            if cand is not None and now - cand[1] >= SETTLE_S:
                t.candidates.pop(device, None)
                self._external(t, device, t.steps[device], state, now,
                               target=target if device == "ac" and state == prev else None)
                return None                          # newer external intent: never reversed
            if ok(state, attrs):
                held_since = now if held_since is None else held_since
                intended = reconcile.INTENDED.get((device, t.steps[device].get("intended"))) or ()
                if now - held_since >= SETTLE_S:
                    if not reconcile.conflicting(self.effects, entity, intended, now, RECENT_S):
                        return True
                    t.steps[device]["waiting_for"] = "older_horus_command"   # out-of-order delivery possible
            else:
                held_since = None
            if now >= deadline and cand is None:     # a pending candidate is resolved before any retry
                return False
            if now >= deadline + 2 * SETTLE_S:      # hard cap: a device flapping faster than SETTLE_S
                return False                         # never holds the lock or the transition open
            await self.a.sleep(POLL_S)

    async def _command(self, t, device, intended, plan, ok, user_id=None, since=None):
        """Serialized per device. plan(state, attrs) -> [(domain, service, data)] or a reason."""
        entity = DEVICES[device][0]
        s = t.step(device, intended, "in_progress", **({"approved_by": user_id} if user_id else {}))
        self._publish(t)
        async with self.locks[device]:
            for attempt in range(ATTEMPTS):
                if not self._alive(t, device, since):
                    break
                state, attrs = self._state(entity)
                if state in UNSET:
                    s.update(outcome="unavailable", observed=state)
                    break
                calls = plan(state, attrs)
                if isinstance(calls, str):
                    s.update(outcome=calls, observed=state)
                    break
                before = state
                s["attempts"] = attempt + 1
                failure = None
                for domain, service, data in calls:
                    if not self._alive(t, device, since):
                        break
                    res = await self._call(domain, service, {"entity_id": entity, **data}, user_id)
                    if res is not True:
                        failure = res
                        break
                if failure:
                    s["error"] = failure
                    continue
                verified = await self._verify(t, device, entity, ok, since)
                s["observed"] = self._state(entity)[0]
                if verified:
                    s.pop("waiting_for", None)
                    s.update(outcome="verified", verified_by="reported_state",
                             evidence="unchanged_reported_state" if (not calls or ok(before, attrs)) else "state_change_observed")
                    break
        if s["outcome"] == "in_progress":
            s["outcome"] = ("superseded" if t.superseded or self.current is not t else
                            "manual_override" if device in t.overrides else
                            "external_change" if device in t.external else "not_confirmed")
        self._publish(t)
        return s["outcome"]

    # ------------------------------------------------------------------ transitions
    async def _hatch_stop(self, t):
        def plan(state, attrs):
            if not (attrs.get("supported_features", 0) & F_STOP):
                return "unsupported"
            return [("media_player", "media_stop", {})]       # always: idle can be stale after a play
        return await self._command(t, "hatch", "stopped", plan, lambda st, a: st in ("idle", "off", "standby"))

    async def _hatch_start(self, t):
        def plan(state, attrs):
            features = attrs.get("supported_features", 0)
            if state == "playing" and not self._recent(HATCH, t):
                return []
            if not features & F_PLAY:
                return "unsupported"
            modes = attrs.get("sound_mode_list") or []
            current = attrs.get("sound_mode")
            want = self.hatch_sound if self.hatch_sound in modes else current if current in modes else \
                next((m for m in HATCH_DEFAULT_SOUNDS if m in modes), None)
            if want is None:
                return "no_sound_available"
            calls = []
            if self.hatch_volume is not None and features & F_VOLUME_SET:
                calls.append(("media_player", "volume_set", {"volume_level": float(self.hatch_volume)}))
            if want != current and features & F_SELECT_SOUND_MODE:
                calls.append(("media_player", "select_sound_mode", {"sound_mode": want}))
            calls.append(("media_player", "media_play", {}))
            return calls
        return await self._command(t, "hatch", "playing", plan, lambda st, a: st == "playing")

    async def _ac_off(self, t):
        def plan(state, attrs):
            return [] if state == "off" and not self._recent(AC, t) else [("climate", "set_hvac_mode", {"hvac_mode": "off"})]
        return await self._command(t, "ac", "off", plan, lambda st, a: st == "off")

    async def _run(self, t, predecessors=()):
        try:
            # Let cancelled predecessors release their device locks before commanding anything.
            if predecessors:
                await asyncio.gather(*predecessors, return_exceptions=True)
            if t.direction == "awake":
                jobs = [self._ac_off(t)]
                if self.hatch_enabled:
                    jobs.append(self._hatch_stop(t))
                else:
                    t.step("hatch", "stopped", "disabled")
                results = await asyncio.gather(*jobs, return_exceptions=True)   # one failure never orphans the other
                if any(isinstance(r, Exception) for r in results):
                    raise next(r for r in results if isinstance(r, Exception))
            else:
                t.step("ac", "unchanged_until_approved", "awaiting_approval")
                if self.hatch_enabled:
                    await self._hatch_start(t)
                else:
                    t.step("hatch", "playing", "disabled")
        except Exception:                               # an internal error is reported, never left in_progress
            _LOG.exception("HORUS nursery transition %s failed internally", t.id)
            for step in t.steps.values():
                if step["outcome"] in ("pending", "in_progress"):
                    step.update(outcome="not_confirmed", error="internal_error")
        except asyncio.CancelledError:
            if self.current is t and not t.superseded:
                t.outcome = "interrupted"
                t.finished = self.a.now()
                self._publish(t)
            raise
        if self.current is t and t.outcome == "in_progress":
            t.outcome = self._summarize(t)
            t.finished = self.a.now()
            self._publish(t)
            self.last = t.snapshot()

    @staticmethod
    def _summarize(t):
        outcomes = [s["outcome"] for s in t.steps.values()]
        if any(o in FAILED for o in outcomes):
            return "failed" if not any(o == "verified" for o in outcomes) else "partial"
        if any(o == "manual_override" for o in outcomes):
            return "overridden"
        if any(o == "external_change" for o in outcomes):
            return "external_change"
        if any(o in ("pending", "in_progress") for o in outcomes):
            return "in_progress"                       # e.g. approved cooling still verifying; re-summarized when done
        if any(o == "awaiting_approval" for o in outcomes):
            return "awaiting_approval"                 # never "verified" while the AC decision is open
        return "verified"

    # ------------------------------------------------------------------ cooling approval
    async def approve_cooling(self, transition_id, user_id=None, target_f=None):
        """A caregiver confirmed cooling for this exact asleep transition. The caller has
        already checked the person's control permission for the AC; the climate commands run
        under that person's own context so Home Assistant enforces it again."""
        if not user_id:
            return {"status": "unauthorized"}          # defence in depth: never an anonymous/system approval
        if target_f is not None and target_f != COOL_TARGET_F:
            return {"status": "target_mismatch"}       # the person confirmed a different setpoint: nothing sent
        t = self.current
        if t is None or t.id != transition_id:
            return {"status": "stale_transition"}
        if t.direction != "asleep" or self._state(HELPER)[0] != "on":
            return {"status": "not_asleep"}
        if self.a.now() - t.started > APPROVAL_WINDOW_S:
            return {"status": "approval_expired"}
        if "ac" in t.overrides:
            return {"status": "manual_override"}      # a person already decided; never overwritten
        if "ac" in t.external:
            return {"status": "external_change"}      # the AC changed outside HORUS: a newer decision wins
        if self.cooling is not None and self.cooling[0] is t and not self.cooling[1].done():
            return {"status": "in_progress"}
        step = t.steps.get("ac")
        if step and step["outcome"] not in ("awaiting_approval", "not_confirmed"):
            return {"status": "already_" + step["outcome"]}
        state, attrs = self._state(AC)
        # Climate state attributes are in HA's configured unit system and normally carry no unit.
        unit = attrs.get("temperature_unit") or getattr(self.a, "temperature_unit", lambda: None)()
        lo, hi = attrs.get("min_temp"), attrs.get("max_temp")
        if (state in UNSET or "cool" not in (attrs.get("hvac_modes") or []) or (unit != "°F")
                or not isinstance(lo, (int, float)) or not isinstance(hi, (int, float)) or not lo <= COOL_TARGET_F <= hi):
            t.step("ac", "cool_65", "unavailable", approved_by=user_id)
            self._publish(t)
            return {"status": "unavailable"}

        def plan(state, attrs):
            calls = []
            if state != "cool":
                calls.append(("climate", "set_hvac_mode", {"hvac_mode": "cool"}))
            if attrs.get("temperature") != COOL_TARGET_F:
                calls.append(("climate", "set_temperature", {"temperature": COOL_TARGET_F}))
            return calls
        approved_at = self.a.now()
        task = self.a.create_task(self._command(t, "ac", "cool_65", plan,
                                                lambda st, a: st == "cool" and a.get("temperature") == COOL_TARGET_F,
                                                user_id=user_id, since=approved_at))
        self.cooling = (t, task)
        try:
            # Shielded: if Home Assistant cancels the service call, the device sequence still
            # completes and publishes its verified outcome. Only a newer transition cancels it.
            outcome = await asyncio.shield(task)
        except asyncio.CancelledError:
            if task.cancelled() and self.current is not t:
                return {"status": "superseded"}       # e.g. Heru woke: the newer transition owns the AC
            raise
        finally:
            # A cancelled service call leaves the shielded task running: keep it tracked (so a newer
            # transition can still cancel it) until it actually finishes.
            if task.done() and self.cooling is not None and self.cooling[1] is task:
                self.cooling = None
            elif not task.done():
                task.add_done_callback(lambda _t: setattr(self, "cooling", None)
                                       if self.cooling is not None and self.cooling[1] is _t else None)
        if self.current is t and t.outcome not in ("in_progress", "superseded"):
            t.outcome = self._summarize(t)
            self._publish(t)
        return {"status": outcome}
