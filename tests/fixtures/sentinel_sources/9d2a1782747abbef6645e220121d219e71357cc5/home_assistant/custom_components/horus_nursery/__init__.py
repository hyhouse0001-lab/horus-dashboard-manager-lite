"""HORUS Nursery — backend-authoritative Heru sleep transitions (STABILIZATION Workstream B).

Home Assistant glue only; decisions live in controller.py. Loaded by its own
configuration.yaml entry (`horus_nursery:`) so a fault here can never stop SENTINEL/VERITAS.

Event-loop contract (review round 2): every listener is decorated with @callback so Home
Assistant runs it on the event loop (an undecorated plain function is classified as an
executor job and would run in a worker thread). Tasks are created with
hass.async_create_task; state writes and Store saves happen only on the loop.

Publishes sensor.horus_nursery_transition (current generation only). Actions:
  horus_nursery.approve_cooling {transition_id}  person with control permission on the nursery AC
  horus_nursery.status                           read-only; current transition + recent history
"""
import logging
import time

from homeassistant.core import Context, CoreState, SupportsResponse, callback

from . import reconcile
from .controller import AC, COOL_TARGET_F, HATCH, HELPER, NANIT, Controller, resolve_targets

DOMAIN = "horus_nursery"
VERSION = "1.0.1"
SENSOR = "sensor.horus_nursery_transition"
STORE_KEY = "horus_nursery.transition"
HISTORY_KEY = "horus_nursery.history"
_LOG = logging.getLogger(__name__)


def newer(a, b):
    """True if snapshot a is at least as new as b (generation, then sequence)."""
    key = lambda s: (int((s or {}).get("generation") or 0), int((s or {}).get("seq") or 0))
    return key(a) >= key(b)


class HassAdapter:
    """Everything here is called on the event loop."""

    def __init__(self, hass, store, history_store):
        self.hass = hass
        self.store = store
        self.history_store = history_store
        self._ctx = {}
        self._latest = None
        self._history = []

    def state(self, entity):
        s = self.hass.states.get(entity)
        return None if s is None else (s.state, dict(s.attributes))

    def new_context(self, user_id=None):
        ctx = Context(user_id=user_id)
        self._ctx[ctx.id] = ctx
        if len(self._ctx) > 400:
            for key in list(self._ctx)[:200]:
                self._ctx.pop(key, None)
        return ctx.id

    async def call(self, domain, service, data, context_id):
        # blocking=True: entity services with a user context enforce that user's permissions.
        # A lost context must never degrade to a system call (review R2): refuse instead.
        ctx = self._ctx.pop(context_id, None)
        if ctx is None:
            raise RuntimeError("HORUS nursery command context unavailable; command not sent")
        await self.hass.services.async_call(domain, service, data, blocking=True, context=ctx)

    def create_task(self, coro):
        return self.hass.async_create_task(coro)

    def now(self):
        return time.time()

    def temperature_unit(self):
        return self.hass.config.units.temperature_unit

    async def sleep(self, seconds):
        import asyncio
        await asyncio.sleep(seconds)

    def publish(self, snap):
        nanit = self.hass.states.get(NANIT)
        helper = self.hass.states.get(HELPER)
        attrs = {"friendly_name": "HORUS Nursery Transition", "icon": "mdi:baby-face-outline",
                 "component_version": VERSION, "cool_target_f": COOL_TARGET_F,
                 **{k: v for k, v in snap.items() if k != "outcome"},
                 "effective_sleep_state": helper.state if helper is not None else None,
                 "nanit_status": nanit.state if nanit is not None else None,
                 "nanit_live_state_verified": (nanit.attributes.get("live_state_verified") is True) if nanit is not None else False}
        self.hass.states.async_set(SENSOR, snap.get("outcome") or "idle", attrs)

    def save(self, snap):
        # Never let an older (generation, seq) replace a newer one; the delayed writer always
        # serialises the newest snapshot held at write time.
        if self._latest is None or newer(snap, self._latest):
            self._latest = snap
        self.store.async_delay_save(lambda: self._latest, 1.0)

    def record_history(self, snap):
        self._history = (self._history + [snap])[-20:]
        self.history_store.async_delay_save(lambda: {"transitions": list(self._history)}, 5.0)


def scene_members(hass, domain, service, service_data, ids):
    """Entities a scene call will change: scene.turn_on expands each scene's `entity_id`
    attribute; scene.apply / scene.create carry their entities inline."""
    if domain != "scene":
        return ids
    if service not in ("turn_on", "apply"):            # scene.create / delete / reload change no device
        return []
    members = set(((service_data or {}).get("entities") or {}).keys()) if service == "apply" else set()
    for sid in ids:
        st = hass.states.get(sid)
        if sid.startswith("scene.") and st is not None:
            members.update(m for m in (st.attributes.get("entity_id") or []) if isinstance(m, str))
    return sorted(members)


ATTRIBUTED_DOMAINS = ("media_player", "climate", "homeassistant", "scene")


def targets_of(hass, service_data):
    """Resolve entity/device/area selectors of a service call to entity ids (event loop)."""
    from homeassistant.helpers import device_registry as dr, entity_registry as er
    ent, dev = er.async_get(hass), dr.async_get(hass)

    def device_entities(device_id):
        return [e.entity_id for e in er.async_entries_for_device(ent, device_id, include_disabled_entities=True)]

    def area_entities(area_id):
        ids = {e.entity_id for e in er.async_entries_for_area(ent, area_id)}
        for d in dr.async_entries_for_area(dev, area_id):
            ids.update(e.entity_id for e in er.async_entries_for_device(ent, d.id) if e.area_id in (None, area_id))
        return ids
    return resolve_targets(service_data, device_entities, area_entities)


async def async_setup(hass, config):
    from homeassistant.auth.permissions.const import POLICY_CONTROL, POLICY_READ
    from homeassistant.const import EVENT_CALL_SERVICE, EVENT_HOMEASSISTANT_STARTED
    from homeassistant.exceptions import Unauthorized
    from homeassistant.helpers.event import async_track_state_change_event
    from homeassistant.helpers.storage import Store

    options = config.get(DOMAIN) or {}
    store, history = Store(hass, 1, STORE_KEY), Store(hass, 1, HISTORY_KEY)
    adapter = HassAdapter(hass, store, history)
    ctl = Controller(adapter, {"hatch_enabled": options.get("hatch_enabled", True),
                               "hatch_sound": options.get("hatch_sound"), "hatch_volume": options.get("hatch_volume")})
    hass.data[DOMAIN] = ctl

    try:
        saved_history = await history.async_load()
        adapter._history = list((saved_history or {}).get("transitions") or [])[-20:]
        ctl.history = list(adapter._history)
        ctl.interrupted(await store.async_load())
    except Exception:
        _LOG.warning("HORUS nursery: previous transition record unreadable; starting clean", exc_info=True)
    if ctl.last is None:
        adapter.publish({"outcome": "idle", "generation": 0, "seq": 0, "transition_id": None, "direction": None, "steps": {}})

    @callback
    def on_helper(event):
        old, new = event.data.get("old_state"), event.data.get("new_state")
        ctx = event.context
        t = ctl.on_helper(old.state if old else None, new.state if new else None,
                          user_id=ctx.user_id, context_id=ctx.id, parent_id=ctx.parent_id)
        if t is not None:
            _LOG.info("HORUS nursery transition %s gen %s %s (%s)", t.id, t.generation, t.direction, t.source)

    @callback
    def on_call(event):
        data = event.data or {}
        domain = data.get("domain")
        if domain not in ATTRIBUTED_DOMAINS or not event.context.user_id or ctl.current is None:
            return
        try:
            sd = data.get("service_data") or {}
            ids = scene_members(hass, domain, data.get("service"), sd, targets_of(hass, sd))
        except Exception:                                # never break the event bus
            _LOG.debug("HORUS nursery: could not resolve service targets", exc_info=True)
            return
        if ids:
            # EVENT_CALL_SERVICE fires before Home Assistant checks the caller's permissions, so only
            # targets this person may actually control count as their override (a refused call by a
            # read-only user must never change HORUS's safety behaviour).
            hass.async_create_task(attribute(domain, data.get("service"), ids, event.context, adapter.now()))

    async def attribute(domain, service, ids, ctx, at):
        user = await hass.auth.async_get_user(ctx.user_id)
        if user is None or not user.is_active:
            return
        # "all" reaches only the entities this person may control (HA skips the rest silently), so it is
        # expanded to the managed devices and checked like any explicit target.
        targets = (set(ids) - {"all"}) | ({HATCH, AC} if "all" in ids else set())
        allowed = {e for e in targets if user.is_admin or user.permissions.check_entity(e, POLICY_CONTROL)}
        if allowed:
            ctl.on_service_call(domain, service, allowed, ctx.id, ctx.user_id, at=at)

    @callback
    def on_device(event):
        # Unattributed changes (Hatch app, Hatch Alexa skill, buttons, vendor apps) are only
        # visible as state; the controller reconciles them and never issues a command here.
        old, new = event.data.get("old_state"), event.data.get("new_state")
        # Setpoint changes are attribute-only state_changed events: pass the setpoints too.
        ctl.on_device_state(event.data.get("entity_id"), old.state if old else None,
                            new.state if new else None, context_id=event.context.id,
                            user_id=event.context.user_id,
                            old_target=reconcile.setpoint(getattr(old, "attributes", None)) if old else None,
                            new_target=reconcile.setpoint(getattr(new, "attributes", None)) if new else None)

    @callback
    def started(_event=None):
        # Restored states at startup are never transitions: listen only once HA is running.
        ctl.started = True

    async_track_state_change_event(hass, [HELPER], on_helper)
    async_track_state_change_event(hass, [HATCH, AC], on_device)
    hass.bus.async_listen(EVENT_CALL_SERVICE, on_call)
    if hass.state == CoreState.running:
        started()
    else:
        hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STARTED, started)

    async def approve_cooling(call):
        uid = call.context.user_id
        user = await hass.auth.async_get_user(uid) if uid else None
        # Caregiver policy: exactly the people allowed to control the nursery AC in Home Assistant.
        if user is None or not user.is_active or not user.permissions.check_entity(AC, POLICY_CONTROL):
            raise Unauthorized(context=call.context, entity_id=AC, permission=POLICY_CONTROL)
        tid = call.data.get("transition_id")
        if not isinstance(tid, str) or not 8 <= len(tid) <= 40:
            return {"status": "invalid"}
        target = call.data.get("target_f")                 # required: the setpoint the person was shown
        if isinstance(target, bool) or not isinstance(target, (int, float)):
            return {"status": "invalid"}
        return await ctl.approve_cooling(tid, uid, target_f=target)

    async def status(call):
        # Same boundary as the entities it reports: a signed-in user needs read permission on both
        # nursery devices (automations and the supervisor, with no user, keep access).
        uid = call.context.user_id
        if uid:
            user = await hass.auth.async_get_user(uid)
            if user is None or not user.is_active or not all(
                    user.permissions.check_entity(e, POLICY_READ) for e in (HATCH, AC)):
                raise Unauthorized(context=call.context, permission=POLICY_READ)
        cur = ctl.current.snapshot() if ctl.current is not None else ctl.last
        return {"version": VERSION, "transition": cur, "history": ctl.history[-10:],
                "hatch": adapter.state(HATCH), "ac": adapter.state(AC)}

    hass.services.async_register(DOMAIN, "approve_cooling", approve_cooling, supports_response=SupportsResponse.ONLY)
    hass.services.async_register(DOMAIN, "status", status, supports_response=SupportsResponse.ONLY)
    return True
