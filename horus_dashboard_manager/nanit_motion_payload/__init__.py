"""Observe the existing Nanit cloud coordinator; no camera/API requests or credentials."""
from datetime import datetime, timezone, timedelta
import logging
import math
import time

DOMAIN = "horus_nanit_motion"
MOTION = "binary_sensor.herus_room_herus_nanit_motion"
SENSOR = "sensor.horus_nanit_motion_event"
LOG = logging.getLogger(__name__)

def newest_motion(events, now):
    if not isinstance(events, (list, tuple)):
        return None
    stamps = []
    for e in events:
        ts = getattr(e, "timestamp", None)
        if (str(getattr(e, "event_type", "")).upper() == "MOTION"
                and type(ts) in (int,float) and math.isfinite(ts)
                and 0 < ts <= now + 5):
            stamps.append(float(ts))
    return max(stamps, default=None)

def advance(previous, events, now, seeded):
    latest = newest_motion(events, now)
    if not seeded:
        return latest, False
    if latest is None or previous is not None and latest <= previous:
        return previous, False
    return latest, 0 <= now-latest <= 90

def iso(value):
    return datetime.fromtimestamp(value, timezone.utc).isoformat()

async def async_setup(hass, config):
    from homeassistant.core import callback
    from homeassistant.const import EVENT_HOMEASSISTANT_STOP
    from homeassistant.helpers import entity_registry as er
    from homeassistant.helpers.event import async_track_time_interval
    coordinator = None
    unsub = None
    previous = None
    seeded = False
    ready = False

    @callback
    def publish(status, at=None, received=None):
        attrs={"friendly_name":"HORUS Nanit motion event","source":DOMAIN,"ready":status=="ready"}
        if received is not None:
            attrs["received_at"]=iso(received)
        hass.states.async_set(SENSOR,iso(at) if at is not None else status,attrs)

    @callback
    def update():
        nonlocal previous, seeded, ready
        now=time.time()
        if coordinator is None or not coordinator.last_update_success or not isinstance(coordinator.data,list):
            if ready: publish("waiting")
            ready=False
            return
        old_ready=ready
        previous, emit=advance(previous,coordinator.data,now,seeded)
        seeded=True
        ready=True
        if emit:
            publish("ready",previous,now)
            LOG.info("HORUS_NANIT_MOTION distinct report accepted")
        elif not old_ready:
            # No event on startup or coordinator recovery; no stale replay.
            publish("ready")

    @callback
    def rebind(_now=None):
        nonlocal coordinator, unsub, seeded, ready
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
        publish("waiting")
        if coordinator is not None:
            unsub=coordinator.async_add_listener(update)
            update()
    publish("waiting")
    rebind()
    timer=async_track_time_interval(hass,rebind,timedelta(seconds=5))

    @callback
    def stop(_event):
        timer()
        if unsub: unsub()
    hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP,stop)
    return True
