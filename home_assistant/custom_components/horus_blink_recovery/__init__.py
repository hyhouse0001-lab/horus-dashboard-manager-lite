"""Native Blink-only recovery, independent of kiosk/browser availability."""
import asyncio
import logging
import time

from homeassistant.const import EVENT_HOMEASSISTANT_STOP
from homeassistant.helpers import entity_registry
from homeassistant.helpers.storage import Store
from .policy import CAMERAS, COOLDOWN, Policy, matching_camera

DOMAIN = "horus_blink_recovery"
_LOG = logging.getLogger(__name__)
STREAM_LOG = logging.getLogger("homeassistant.components.stream.stream")
PLAYBACK_LOG = logging.getLogger("horus.blink_watchdog")

class Listener(logging.Handler):
    def __init__(self, hass, watcher):
        super().__init__(logging.WARNING)
        self.hass, self.watcher = hass, watcher
    def emit(self, record):
        try:
            if record.name == "horus.blink_watchdog":
                parts = record.getMessage().split()
                if len(parts) >= 3 and parts[:2] == ["HORUS_BLINK_WATCHDOG", "PLAYBACK_RECOVERED"] and parts[2] in CAMERAS:
                    self.hass.loop.call_soon_threadsafe(self.watcher.verified, parts[2])
                return
            camera = matching_camera(record.name, record.getMessage())
            if camera:
                self.hass.loop.call_soon_threadsafe(self.watcher.enqueue, camera)
        except (RuntimeError, ValueError):
            return

class Watcher:
    def __init__(self, hass):
        self.hass = hass
        self.policy = Policy()
        self.store = Store(hass, 1, DOMAIN + ".cooldown")
        self.last_reload = 0.0
        self.tasks = set()
        self.pending = set()
        self.lock = asyncio.Lock()
        self.stopping = False
        self.handler = Listener(hass, self)

    async def start(self):
        data = await self.store.async_load()
        if data is not None:
            self.last_reload = float(data["last_reload"])
            if not 0 <= self.last_reload < float("inf"):
                raise ValueError("Invalid cooldown state")
        STREAM_LOG.addHandler(self.handler)
        PLAYBACK_LOG.addHandler(self.handler)
        self.hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, self.stop)
        _LOG.warning("Native Blink recovery monitoring enabled; no browser required")

    async def stop(self, event):
        self.stopping = True
        STREAM_LOG.removeHandler(self.handler)
        PLAYBACK_LOG.removeHandler(self.handler)
        for task in tuple(self.tasks):
            task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)

    def verified(self, camera):
        if camera in self.policy.incidents:
            self.policy.recovered(camera)
            self.health(camera, "RECOVERED")

    def health(self, camera, status):
        logging.getLogger("horus.blink_health." + camera).warning(
            "HORUS_BLINK_HEALTH %s %s %d", status, camera, int(time.time()*1000))

    def eligible_entry(self, camera):
        state = self.hass.states.get(camera)
        base = self.hass.states.get(CAMERAS[camera])
        if not state or state.state in ("unknown", "unavailable", "off") or state.attributes.get("online") is not True:
            return None
        if not base or base.state in ("unknown", "unavailable", "off") or str(base.attributes.get("battery", "")).lower() == "low":
            return None
        entity = entity_registry.async_get(self.hass).async_get(camera)
        entry = self.hass.config_entries.async_get_entry(entity.config_entry_id) if entity and entity.config_entry_id else None
        return entry if entry and entry.domain == "blink_live" and entry.state.value == "loaded" else None

    def enqueue(self, camera):
        if self.stopping or camera in self.pending:
            return
        if not self.eligible_entry(camera):
            # A reload/offline transition is not verified recovery.
            return
        action = self.policy.error(camera, time.monotonic())
        if action is None:
            return
        self.pending.add(camera)
        item = self.policy.incidents[camera]
        task = self.hass.async_create_task(self.act(camera, item, action))
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    async def act(self, camera, item, action):
        try:
            async with self.lock:
                if self.stopping or self.policy.incidents.get(camera) is not item:
                    return
                entry = self.eligible_entry(camera)
                if not entry:
                    return
                if action == "refresh":
                    try:
                        await self.hass.services.async_call("homeassistant", "update_entity", {"entity_id": camera}, blocking=True)
                    finally:
                        item.refreshed = time.monotonic()
                    return
                # At most one shared reload per incident; persist BEFORE calling the service.
                if item.attempted:
                    return
                now = time.time()
                if now - self.last_reload < COOLDOWN:
                    # Retry only on a later matching error after the cooldown; log once.
                    if not getattr(item, "cooldown_reported", False):
                        self.health(camera, "PERSISTENT")
                        item.cooldown_reported = True
                    return
                item.attempted = True
                self.last_reload = now
                await self.store.async_save({"last_reload": now})
                if self.stopping or self.policy.incidents.get(camera) is not item or not self.eligible_entry(camera):
                    return
                self.health(camera, "PERSISTENT")
                _LOG.warning("Native recovery reloading Blink Live View for %s; playback unverified", camera)
                current = self.eligible_entry(camera)
                if not current or current.entry_id != entry.entry_id:
                    return
                await self.hass.services.async_call("homeassistant", "reload_config_entry", {"entry_id": entry.entry_id}, blocking=True)
                _LOG.warning("Native Blink reload returned for %s; awaiting verified playback", camera)
        except asyncio.CancelledError:
            raise
        except Exception:
            self.health(camera, "PERSISTENT")
            _LOG.exception("Native Blink recovery failed for %s", camera)
        finally:
            self.pending.discard(camera)

async def async_setup(hass, config):
    watcher = Watcher(hass)
    await watcher.start()
    hass.data[DOMAIN] = watcher
    return True
