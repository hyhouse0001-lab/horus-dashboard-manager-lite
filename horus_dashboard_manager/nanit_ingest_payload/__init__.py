"""Observe the existing Nanit cloud coordinator; no camera/API requests or credentials.

1.3.0: every Nanit cloud MOTION message is arbitrated against REFLEX (ingest.Arbiter) and gets a
recorded outcome; cloud motion REFLEX did not detect is published as a provenance-tagged fallback.
"""
from datetime import datetime, timezone, timedelta
import logging
import math
import time
from .timing import Ledger
from .ingest import Arbiter, MATCH_S, FRESH_S

DOMAIN = "horus_nanit_motion"
MOTION = "binary_sensor.herus_room_herus_nanit_motion"
SENSOR = "sensor.horus_nanit_motion_event"
LOG = logging.getLogger(__name__)

def iso(value):
    return datetime.fromtimestamp(value, timezone.utc).isoformat()

async def async_setup(hass, config):
    from homeassistant.core import callback, SupportsResponse
    from homeassistant.helpers.storage import Store
    from homeassistant.const import EVENT_HOMEASSISTANT_STOP
    from homeassistant.helpers import entity_registry as er
    from homeassistant.helpers.event import async_track_time_interval
    coordinator = None
    unsub = None
    seeded = False
    ready = False
    local_ready = False
    local_covered_until = 0.0
    last_published = 0.0
    last_test = -math.inf
    store = Store(hass, 1, DOMAIN + ".timing")
    try:
        ledger = Ledger(await store.async_load())
    except Exception:
        ledger = Ledger()
        LOG.warning("REFLEX timing storage unavailable; new ledger started")
    timing_sensor = "sensor.horus_reflex_motion_diagnostics"
    cloud_store = Store(hass, 1, DOMAIN + ".cloud")
    try:
        arbiter = Arbiter(await cloud_store.async_load())
    except Exception:
        arbiter = Arbiter()
        LOG.warning("HORUS_NANIT_MOTION cloud cursor storage unavailable; new cursor started")
    out_of_order = 0
    # Seed same-motion matching from REFLEX events that survived the restart in the timing ledger.
    for r in ledger.rows:
        if r.get("detector") == "reflex" and r.get("synthetic") is False:
            try:
                arbiter.note_local(datetime.fromisoformat(r["detected_at"]).timestamp(), r["id"], time.time())
            except (KeyError, TypeError, ValueError):
                pass

    @callback
    def save_ledger():
        latest_real, latest_test = ledger.latest(False), ledger.latest(True)
        hass.states.async_set(timing_sensor, "ready", {"friendly_name":"HORUS REFLEX timing diagnostics",
            "source":"reflex_timing_v1","latest_real":latest_real,"latest_test":latest_test,"retained_events":len(ledger.rows),
            "cloud_arbitration":{"counts":dict(arbiter.counts),"out_of_order_local":out_of_order,
                "match_window_s":MATCH_S,"fresh_s":FRESH_S,
                "recent":[{**d,"cloud_at":iso(d["cloud_at"]),"seen_at":iso(d["seen_at"])} for d in list(arbiter.decisions)[-10:]]}})
        store.async_delay_save(ledger.snapshot, 1)
        cloud_store.async_delay_save(arbiter.snapshot, 1)

    async def authorized(call, admin=False):
        user = await hass.auth.async_get_user(call.context.user_id) if call.context.user_id else None
        if user is None or admin and not user.is_admin:
            from homeassistant.exceptions import Unauthorized
            raise Unauthorized()

    @callback
    def publish(status, at=None, received=None, detector="cloud", synthetic=False, sample_at=None, decision_at=None, provenance=None):
        nonlocal last_published, out_of_order
        promotable=True
        if at is not None and not synthetic:
            if at<=last_published:
                if provenance is None:
                    # A local event older than the last published one: counted, never silent.
                    out_of_order+=1
                    LOG.warning("HORUS_NANIT_MOTION out-of-order %s event not republished", detector)
                    return None
                promotable=False      # a cloud fallback older than a newer local event: recorded, not promoted
            last_published=max(last_published,at)
        attrs={"friendly_name":"HORUS Nanit motion event","source":DOMAIN,"ready":status=="ready","detector":detector}
        if provenance is not None:
            attrs.update(provenance=provenance,promotable=promotable)
        row=None
        if received is not None and at is not None:
            row=ledger.begin(at=at,received=received,detector=detector,synthetic=synthetic,
                             sample_at=sample_at,decision_at=decision_at,received_mono=time.monotonic())
            attrs.update(received_at=iso(received),event_id=row["id"],synthetic=synthetic,detected_at=iso(at))
            # Stamp just before publication; actual publication delay measured immediately after async_set.
            attrs["published_at"]=iso(time.time())
        hass.states.async_set(SENSOR,iso(at) if at is not None else status,attrs)
        if row is not None:
            ledger.publish(row,time.time(),time.monotonic())
            save_ledger()
        return row

    @callback
    def update():
        nonlocal seeded, ready
        now=time.time()
        if coordinator is None or not coordinator.last_update_success or not isinstance(coordinator.data,list):
            if ready and not local_ready: publish("waiting")
            ready=False
            return
        old_ready=ready
        seeded=True
        ready=True
        decided=sum(arbiter.counts.values())
        published=False
        for at,d in arbiter.judge(coordinator.data,now,local_ready):
            row=publish("ready",at,now,detector="cloud",provenance={"kind":"cloud_fallback","reason":d["reason"],
                        "cloud_seen_at":iso(d["seen_at"]),"cloud_age_s":d["age_s"]})
            d["event_id"]=row["id"] if row else None
            published=published or row is not None
            LOG.info("HORUS_NANIT_MOTION cloud fallback published (%s)",d["reason"])
        if not published and not old_ready and not local_ready:
            # No event on startup or coordinator recovery; no stale replay.
            publish("ready")
        if sum(arbiter.counts.values())!=decided:
            save_ledger()

    @callback
    def rebind(_now=None):
        nonlocal coordinator, unsub, seeded, ready
        if ledger.expire():save_ledger()
        try:
            entity=er.async_get(hass).async_get(MOTION)
            entry=hass.config_entries.async_get_entry(entity.config_entry_id) if entity and entity.platform=="nanit" else None
            candidates=getattr(getattr(entry,"runtime_data",None),"cameras",{})
            matches=[v.cloud_coordinator for uid,v in candidates.items()
                     if entity.unique_id==str(uid)+"_cloud_motion" and v.cloud_coordinator is not None] if entity and entry and entry.domain=="nanit" else []
            target=matches[0] if len(matches)==1 else None
        except (AttributeError,TypeError,RuntimeError):
            target=None
        if target is coordinator:
            return
        if unsub:
            unsub()
            unsub=None
        coordinator=target
        seeded=False
        ready=False
        if not local_ready:publish("waiting")
        if coordinator is not None:
            unsub=coordinator.async_add_listener(update)
            update()
    publish("waiting")
    rebind()
    timer=async_track_time_interval(hass,rebind,timedelta(seconds=5))

    async def stop(_event):
        timer()
        if unsub: unsub()
        try:await cloud_store.async_save(arbiter.snapshot())
        except Exception:LOG.warning("HORUS_NANIT_MOTION cloud cursor shutdown save failed")
        try:await store.async_save(ledger.snapshot())
        except Exception:LOG.warning("REFLEX timing shutdown save failed")
    hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP,stop)

    @callback
    def local_health(healthy):
        nonlocal local_ready,local_covered_until
        previous=local_ready
        local_ready=healthy
        if healthy:
            local_covered_until=time.time()
            if not previous:publish("ready",detector="reflex")
        elif previous:
            publish("ready" if ready else "waiting")

    @callback
    def local_motion(at, sample_at=None):
        if local_ready:
            row=publish("ready",at,time.time(),detector="reflex",sample_at=sample_at,decision_at=at)
            if row is not None:
                arbiter.note_local(at,row["id"],time.time())

    async def test_motion(call):
        nonlocal last_test
        await authorized(call, admin=True)
        health=hass.states.get("sensor.horus_reflex_motion_health")
        if not local_ready or health is None or health.state!="local_ready":
            raise ValueError("REFLEX local detector is not ready")
        now_mono=time.monotonic()
        if now_mono-last_test < 5:
            raise ValueError("Test motion cooldown is five seconds")
        last_test=now_mono
        now=time.time()
        row=publish("ready",now,now,detector="reflex_test",synthetic=True,decision_at=now)
        return {"event_id":row["id"],"synthetic":True,"received_at":row["received_at"],"status":"published_not_display_verified"}

    async def clock_probe(call):
        await authorized(call)
        return {"server_epoch_ms":time.time()*1000}

    async def report_timing(call):
        await authorized(call)
        row=ledger.report(dict(call.data),time.time(),time.monotonic())
        save_ledger()
        return {"event_id":row["id"],"status":row["status"]}

    async def timing_history(call):
        await authorized(call, admin=True)
        return {"rows":ledger.snapshot()["rows"],"note":"Browser frame/clock estimates, not physical LCD scanout"}

    hass.services.async_register(DOMAIN,"test_motion",test_motion,supports_response=SupportsResponse.ONLY)
    hass.services.async_register(DOMAIN,"clock_probe",clock_probe,supports_response=SupportsResponse.ONLY)
    hass.services.async_register(DOMAIN,"report_timing",report_timing,supports_response=SupportsResponse.ONLY)
    hass.services.async_register(DOMAIN,"timing_history",timing_history,supports_response=SupportsResponse.ONLY)
    save_ledger()

    # Cloud observer remains operational if optional local decode cannot start.
    try:
        from . import reflex
        await reflex.setup(hass,local_motion,local_health)
    except Exception:
        LOG.warning("HORUS_REFLEX initialization unavailable; cloud fallback retained")
    return True
