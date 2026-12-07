"""HORUS Nursery — backend-authoritative Heru sleep transitions (STABILIZATION Workstream B).

Home Assistant glue only; the decisions live in controller.py. Loaded by its own
configuration.yaml entry (`horus_nursery:`) so a fault here can never stop SENTINEL/VERITAS.

Publishes sensor.horus_nursery_transition (no recorder-heavy attributes; one write per
step change). Actions:
  horus_nursery.approve_cooling  {transition_id}  signed-in caregiver; cool 65 °F for this asleep transition
  horus_nursery.status                            read-only; current/last transition
"""
import logging

from .controller import AC, HATCH, HELPER, NANIT, Controller

DOMAIN = "horus_nursery"
VERSION = "1.0.0"
SENSOR = "sensor.horus_nursery_transition"
STORE_KEY = "horus_nursery.transition"
_LOG = logging.getLogger(__name__)


class HassAdapter:
    def __init__(self, hass, store):
        self.hass = hass
        self.store = store
        self._pending_save = None

    def state(self, entity):
        s = self.hass.states.get(entity)
        return None if s is None else (s.state, dict(s.attributes))

    def new_context(self):
        from homeassistant.core import Context
        ctx = Context()
        self._ctx = getattr(self, "_ctx", {})
        self._ctx[ctx.id] = ctx
        if len(self._ctx) > 200:
            for key in list(self._ctx)[:100]:
                self._ctx.pop(key, None)
        return ctx.id

    async def call(self, domain, service, data, context_id):
        ctx = self._ctx.get(context_id)
        await self.hass.services.async_call(domain, service, data, blocking=True, context=ctx)

    def now(self):
        import time
        return time.time()

    async def sleep(self, seconds):
        import asyncio
        await asyncio.sleep(seconds)

    def publish(self, snap):
        nanit = self.hass.states.get(NANIT)
        helper = self.hass.states.get(HELPER)
        attrs = {"friendly_name": "HORUS Nursery Transition", "icon": "mdi:baby-face-outline",
                 "component_version": VERSION, **{k: v for k, v in snap.items() if k != "outcome"},
                 "effective_sleep_state": helper.state if helper is not None else None,
                 "nanit_status": nanit.state if nanit is not None else None,
                 "nanit_live_state_verified": (nanit.attributes.get("live_state_verified") is True) if nanit is not None else False}
        self.hass.states.async_set(SENSOR, snap.get("outcome") or "idle", attrs)

    def save(self, snap):
        # Coalesced; HA's Store writes atomically.
        self.store.async_delay_save(lambda: snap, 1.0)


async def async_setup(hass, config):
    from homeassistant.const import EVENT_CALL_SERVICE, EVENT_HOMEASSISTANT_STARTED
    from homeassistant.core import CoreState, SupportsResponse
    from homeassistant.exceptions import Unauthorized
    from homeassistant.helpers.event import async_track_state_change_event
    from homeassistant.helpers.storage import Store

    options = config.get(DOMAIN) or {}
    store = Store(hass, 1, STORE_KEY)
    adapter = HassAdapter(hass, store)
    ctl = Controller(adapter, {"hatch_enabled": options.get("hatch_enabled", True),
                               "hatch_sound": options.get("hatch_sound"), "hatch_volume": options.get("hatch_volume")})
    hass.data[DOMAIN] = ctl

    try:
        ctl.interrupted(await store.async_load())
    except Exception:
        _LOG.warning("HORUS nursery: previous transition record unreadable; starting clean")
    if ctl.last is None:
        adapter.publish({"outcome": "idle", "transition_id": None, "direction": None, "steps": {}})

    def on_helper(event):
        old, new = event.data.get("old_state"), event.data.get("new_state")
        ctx = event.context
        t = ctl.on_helper(old.state if old else None, new.state if new else None,
                          user_id=ctx.user_id, context_id=ctx.id, parent_id=ctx.parent_id)
        if t is not None:
            _LOG.info("HORUS nursery transition %s %s (%s)", t.id, t.direction, t.source)

    def on_call(event):
        data = event.data or {}
        if data.get("domain") not in ("media_player", "climate"):
            return
        sd = data.get("service_data") or {}
        ids = sd.get("entity_id")
        if ids is None:
            return
        ctl.on_service_call(data.get("domain"), data.get("service"), ids if isinstance(ids, list) else [ids],
                            event.context.id, event.context.user_id)

    def started(_event=None):
        # Restored states at startup are never transitions: listen only once HA is running.
        ctl.started = True

    async_track_state_change_event(hass, [HELPER], on_helper)
    hass.bus.async_listen(EVENT_CALL_SERVICE, on_call)
    if hass.state == CoreState.running:
        started()
    else:
        hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STARTED, started)

    async def approve_cooling(call):
        uid = call.context.user_id
        if not uid or await hass.auth.async_get_user(uid) is None:
            raise Unauthorized()
        tid = call.data.get("transition_id")
        if not isinstance(tid, str) or not 8 <= len(tid) <= 40:
            return {"status": "invalid"}
        return await ctl.approve_cooling(tid, uid)

    async def status(call):
        cur = ctl.current.snapshot() if ctl.current is not None else ctl.last
        return {"version": VERSION, "transition": cur, "hatch": adapter.state(HATCH), "ac": adapter.state(AC)}

    hass.services.async_register(DOMAIN, "approve_cooling", approve_cooling, supports_response=SupportsResponse.ONLY)
    hass.services.async_register(DOMAIN, "status", status, supports_response=SupportsResponse.ONLY)
    return True
