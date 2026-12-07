"""HORUS nursery sleep-transition controller (STABILIZATION Workstream B).

Pure asyncio, no Home Assistant imports: Home Assistant is reached only through the
adapter passed in (state reads, service calls, clock, persistence, publication), so every
path below is unit-testable with a fake house.

Contract
  * Authority: every on/off change of the effective sleep helper is one transition with
    its own id, whichever interface caused it (dashboard, HA app, Alexa, automation).
  * Awake: stop the Hatch (media_stop: the only stop the Hatch integration supports) and
    turn the nursery AC off, each verified against the device's reported state.
  * Asleep: start the Hatch with its current (or configured) sound. The AC is never turned
    on here: cooling runs only after an explicit caregiver approval for *this* transition
    (approve_cooling), preserving the established confirmation policy.
  * Edge-triggered only. Nothing is enforced continuously, so manual Hatch playback after
    an awake transition is always possible.
  * A newer transition supersedes an older one, and any non-HORUS command to the Hatch or
    AC after a transition starts is a manual override: retries for that device stop.
  * Unknown/unavailable helper or Nanit states never cause a transition. Startup restores
    are ignored; a transition interrupted by a restart is reported, never replayed.
"""
import asyncio
import uuid

HELPER = "input_boolean.horus_heru_sleeping"
HATCH = "media_player.herus_room_hatch_media_player"
AC = "climate.herus_room_herus_ac"
NANIT = "sensor.horus_nanit_sleep_status"

COOL_TARGET_F = 65
HATCH_DEFAULT_SOUNDS = ("WhiteNoise", "White Noise")
VERIFY_S = 10.0          # cloud devices: bounded wait for the reported state
SETTLE_S = 1.5           # the reported state must hold this long (no bounce)
ATTEMPTS = 2             # one command plus one bounded retry
POLL_S = 0.25
APPROVAL_WINDOW_S = 300.0
RECENT_S = 60.0          # an earlier HORUS command may still be in flight to the cloud
UNSET = (None, "unknown", "unavailable")

# MediaPlayerEntityFeature bits (Home Assistant core)
F_VOLUME_SET, F_STOP, F_PLAY, F_SELECT_SOUND_MODE = 4, 4096, 16384, 65536


class Transition:
    def __init__(self, direction, source, user_id, now, helper_context=None):
        self.id = uuid.uuid4().hex[:16]
        self.direction = direction            # "asleep" | "awake"
        self.source = source                  # "manual" | "automatic"
        self.user_id = user_id
        self.helper_context = helper_context
        self.started = now
        self.finished = None
        self.steps = {}
        self.overrides = set()
        self.superseded = False
        self.outcome = "in_progress"

    def step(self, device, intended, outcome="pending", **extra):
        self.steps[device] = {"intended": intended, "outcome": outcome, "attempts": 0, "observed": None, **extra}
        return self.steps[device]

    def snapshot(self):
        return {"transition_id": self.id, "direction": self.direction, "source": self.source, "user_id": self.user_id,
                "requested_at": self.started, "finished_at": self.finished, "outcome": self.outcome,
                "steps": {k: dict(v) for k, v in self.steps.items()}, "overrides": sorted(self.overrides)}


class Controller:
    def __init__(self, adapter, options=None):
        self.a = adapter
        o = options or {}
        self.hatch_enabled = o.get("hatch_enabled", True)
        self.hatch_sound = o.get("hatch_sound")           # None: keep the device's current sound
        self.hatch_volume = o.get("hatch_volume")         # None: keep the device's current volume
        self.current = None
        self.last = None
        self.task = None
        self.started = False                              # set once Home Assistant has fully started
        self.our_contexts = set()
        self.last_cmd = {}                                # entity -> time HORUS last commanded it

    # ------------------------------------------------------------------ events
    def on_helper(self, old, new, user_id=None, context_id=None, parent_id=None):
        """One state_changed event of the sleep helper. Returns the new Transition or None."""
        if not self.started or old in UNSET or new not in ("on", "off") or old == new:
            return None
        if context_id in self.our_contexts:
            return None
        t = Transition("asleep" if new == "on" else "awake", "manual" if user_id else "automatic", user_id,
                       self.a.now(), context_id)
        if self.current is not None and self.current.outcome == "in_progress":
            self.current.superseded = True
            self.current.outcome = "superseded"
            self.current.finished = self.a.now()
            self._publish(self.current)
        if self.task is not None and not self.task.done():
            self.task.cancel()
        self.current = t
        self._publish(t)
        self.task = asyncio.ensure_future(self._run(t))
        return t

    def on_service_call(self, domain, service, entity_ids, context_id, user_id=None):
        """Any service call on the bus. A command from a signed-in person (not HORUS, not an
        automation) to a managed device after a transition started is a deliberate manual
        override for that device: retries for it stop."""
        if context_id in self.our_contexts or self.current is None or not user_id:
            return
        ids = entity_ids if isinstance(entity_ids, (list, tuple, set)) else [entity_ids]
        for device, entity, dom in (("hatch", HATCH, "media_player"), ("ac", AC, "climate")):
            if entity in ids and domain == dom:
                self.current.overrides.add(device)
                s = self.current.steps.get(device)
                if s and s["outcome"] in ("pending", "in_progress"):
                    s["outcome"] = "manual_override"
                    s["override"] = service
                self._publish(self.current)

    def interrupted(self, saved):
        """Startup: a transition persisted as in progress was cut off by a restart."""
        if isinstance(saved, dict) and saved.get("outcome") == "in_progress":
            saved = {**saved, "outcome": "interrupted", "finished_at": self.a.now()}
            for s in saved.get("steps", {}).values():
                if s.get("outcome") in ("pending", "in_progress"):
                    s["outcome"] = "interrupted"
        self.last = saved if isinstance(saved, dict) else None
        if self.last:
            self.a.publish(self.last)
        return self.last

    # ------------------------------------------------------------------ helpers
    def _alive(self, t, device=None):
        return self.current is t and not t.superseded and (device is None or device not in t.overrides)

    def _state(self, entity):
        s = self.a.state(entity)
        return (None, {}) if s is None else s

    async def _call(self, domain, service, data):
        ctx = self.a.new_context()
        self.our_contexts.add(ctx)
        self.last_cmd[data.get("entity_id")] = self.a.now()
        if len(self.our_contexts) > 200:
            self.our_contexts = set(list(self.our_contexts)[-100:])
        try:
            await self.a.call(domain, service, data, ctx)
            return True
        except asyncio.CancelledError:
            raise
        except Exception as exc:                      # recorded, never raised past the controller
            return type(exc).__name__

    def _recent(self, entity, t):
        """HORUS commanded this device for an *earlier* transition recently: that command may
        still be in flight, so the current state cannot be trusted as final."""
        at = self.last_cmd.get(entity)
        return at is not None and at < t.started + 1e-6 and self.a.now() - at < RECENT_S

    async def _verify(self, t, device, entity, ok):
        """Bounded wait for the device's reported state to satisfy ok() and hold for SETTLE_S."""
        deadline = self.a.now() + VERIFY_S
        held_since = None
        while self.a.now() < deadline:
            if not self._alive(t, device):
                return None
            state, attrs = self._state(entity)
            if ok(state, attrs):
                held_since = held_since if held_since is not None else self.a.now()
                if self.a.now() - held_since >= SETTLE_S:
                    return True
            else:
                held_since = None
            await self.a.sleep(POLL_S)
        state, attrs = self._state(entity)
        return ok(state, attrs)

    def _publish(self, t):
        snap = t.snapshot()
        self.a.publish(snap)
        self.a.save(snap)

    async def _command(self, t, device, entity, intended, plan, ok):
        """plan(state, attrs) -> list of (domain, service, data) or a string reason to give up."""
        s = t.step(device, intended, "in_progress")
        self._publish(t)
        for attempt in range(ATTEMPTS):
            if not self._alive(t, device):
                break
            state, attrs = self._state(entity)
            if state in UNSET:
                s.update(outcome="unavailable", observed=state)
                break
            calls = plan(state, attrs)
            if isinstance(calls, str):
                s.update(outcome=calls, observed=state)
                break
            s["attempts"] = attempt + 1
            failure = None
            for domain, service, data in calls:
                if not self._alive(t, device):
                    break
                res = await self._call(domain, service, {"entity_id": entity, **data})
                if res is not True:
                    failure = res
                    break
            if failure:
                s["error"] = failure
                continue
            verified = await self._verify(t, device, entity, ok)
            s["observed"] = self._state(entity)[0]
            if verified:
                s["outcome"] = "verified"
                break
        if s["outcome"] == "in_progress":
            s["outcome"] = ("superseded" if t.superseded else "manual_override" if device in t.overrides
                            else "not_confirmed")
        self._publish(t)
        return s["outcome"]

    # ------------------------------------------------------------------ transitions
    async def _hatch_stop(self, t):
        def plan(state, attrs):
            if not (attrs.get("supported_features", 0) & F_STOP):
                return "unsupported"
            # Always send: idle can be stale telemetry right after a play command.
            return [("media_player", "media_stop", {})]
        return await self._command(t, "hatch", HATCH, "stopped", plan, lambda st, a: st in ("idle", "off", "standby"))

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
        return await self._command(t, "hatch", HATCH, "playing", plan, lambda st, a: st == "playing")

    async def _ac_off(self, t):
        def plan(state, attrs):
            return [] if state == "off" and not self._recent(AC, t) else [("climate", "set_hvac_mode", {"hvac_mode": "off"})]
        return await self._command(t, "ac", AC, "off", plan, lambda st, a: st == "off")

    async def _run(self, t):
        try:
            if t.direction == "awake":
                jobs = [self._ac_off(t)]
                if self.hatch_enabled:
                    jobs.append(self._hatch_stop(t))
                else:
                    t.step("hatch", "stopped", "disabled")
                await asyncio.gather(*jobs)
            else:
                t.step("ac", "unchanged_until_approved", "awaiting_approval")
                if self.hatch_enabled:
                    await self._hatch_start(t)
                else:
                    t.step("hatch", "playing", "disabled")
        except asyncio.CancelledError:
            if not t.superseded:
                t.outcome = "interrupted"
            raise
        finally:
            if self.current is t and t.outcome == "in_progress":
                t.outcome = self._summarize(t)
                t.finished = self.a.now()
                self.last = t.snapshot()
            self._publish(t)

    @staticmethod
    def _summarize(t):
        outcomes = [s["outcome"] for s in t.steps.values()]
        if any(o in ("not_confirmed", "unavailable", "unsupported", "no_sound_available") for o in outcomes):
            return "failed" if not any(o == "verified" for o in outcomes) else "partial"
        if any(o == "manual_override" for o in outcomes):
            return "overridden"
        return "verified"

    # ------------------------------------------------------------------ cooling approval
    async def approve_cooling(self, transition_id, user_id=None):
        """Caregiver confirmed cooling for this exact asleep transition."""
        t = self.current
        if t is None or t.id != transition_id:
            return {"status": "stale_transition"}
        if t.direction != "asleep" or self._state(HELPER)[0] != "on":
            return {"status": "not_asleep"}
        if self.a.now() - t.started > APPROVAL_WINDOW_S:
            return {"status": "approval_expired"}
        step = t.steps.get("ac")
        if step and step["outcome"] not in ("awaiting_approval", "not_confirmed"):
            return {"status": "already_" + step["outcome"]}
        state, attrs = self._state(AC)
        unit = attrs.get("temperature_unit")
        lo, hi = attrs.get("min_temp"), attrs.get("max_temp")
        if (state in UNSET or "cool" not in (attrs.get("hvac_modes") or []) or (unit not in (None, "°F"))
                or not isinstance(lo, (int, float)) or not isinstance(hi, (int, float)) or not lo <= COOL_TARGET_F <= hi):
            t.step("ac", "cool_65", "unavailable", approved_by=user_id)
            self._publish(t)
            return {"status": "unavailable"}
        t.overrides.discard("ac")

        def plan(state, attrs):
            calls = []
            if state != "cool":
                calls.append(("climate", "set_hvac_mode", {"hvac_mode": "cool"}))
            if attrs.get("temperature") != COOL_TARGET_F:
                calls.append(("climate", "set_temperature", {"temperature": COOL_TARGET_F}))
            return calls
        outcome = await self._command(t, "ac", AC, "cool_65", plan,
                                      lambda st, a: st == "cool" and a.get("temperature") == COOL_TARGET_F)
        t.steps["ac"]["approved_by"] = user_id
        if self.current is t and t.outcome not in ("in_progress", "superseded"):
            t.outcome = self._summarize(t)
        self._publish(t)
        return {"status": outcome}
