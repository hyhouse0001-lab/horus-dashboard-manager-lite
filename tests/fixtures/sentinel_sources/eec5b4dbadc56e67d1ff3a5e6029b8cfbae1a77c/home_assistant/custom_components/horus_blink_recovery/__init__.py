"""Native error detection and repair; playback confirmation stays in the existing kiosk diagnostics.

1.1.0 adds the battery-replacement recovery path (battery.py). Stream and
battery recovery share ONE lock, ONE cooldown/suppression window, ONE
persisted interrupted-reload checkpoint and ONE recovery ledger.
"""
import asyncio
import logging
import math
import time

from homeassistant.const import EVENT_HOMEASSISTANT_STARTED, EVENT_HOMEASSISTANT_STOP
from homeassistant.helpers import entity_registry, config_validation as cv
from homeassistant.helpers.storage import Store
from .policy import CAMERAS, COOLDOWN, PREFIX, Policy, matching_camera
from .battery import (BATTERY_COOLDOWN, BATCH_WINDOW, BatteryPolicy, battery_value, online_value)
from .discovery import pair_cameras

DOMAIN = "horus_blink_recovery"
CONFIG_SCHEMA = cv.empty_config_schema(DOMAIN)
SERVICE_TIMEOUT = 30
SHUTDOWN_WAIT = 15
BOOT_SETTLE = 60
VERSION = "1.2.6"
DASHBOARD_MODE_SENSOR = "sensor.horus_blink_dashboard_live_mode"
PLAYBACK_SENSOR = "sensor.horus_kiosk_camera_playback"
PLAYBACK_REPORT_TTL = 12
PLAYBACK_SETTLE = 10
PLAYBACK_BLINK = ("camera.front_of_house_front_door_bell_live", "camera.back_of_house_back_door_live",
                  "camera.side_of_the_house_side_of_house_2", "camera.driveway_driveway_1_live",
                  "camera.driveway_driveway_2_live", "camera.cellar_doors_cellar_doors_live",
                  "camera.back_of_house_back_of_house", "camera.front_of_house_front_of_house_live")
PLAYBACK_CAMERAS = frozenset((*PLAYBACK_BLINK, "camera.front_of_house_front_door_fluent"))
MODES = ("off", "shadow", "active")
DEFAULT_MODES = {"stream": "active", "battery": "shadow"}
RECONCILE_INTERVAL = 300
POST_CHECK_DELAY = 120
MAX_LEDGER = 25
MAX_ERRORS = 10
TRANSITIONS = ("low", "offline", "returned", "cleared", "back_low", "regressed_offline", "regressed_low",
               "offline_shared_outage", "battery_ok_offline")


def _callback(func):
    """Equivalent of homeassistant.core.callback: run in the event loop, never an executor."""
    func._hass_callback = True
    return func


def _helpers():
    """Lazy HA helper import (kept out of module import so the existing fakes still load)."""
    from homeassistant.helpers import device_registry, event
    return device_registry, event
_LOG = logging.getLogger(__name__)
STREAM_LOG = logging.getLogger(PREFIX.rstrip("."))

class Listener(logging.Handler):
    def __init__(self, hass, watcher):
        super().__init__(logging.WARNING)
        self.hass, self.watcher = hass, watcher
    def emit(self, record):
        try:
            if record.levelno < logging.WARNING or not isinstance(record.name, str) or not record.name.startswith(PREFIX):
                return
            camera = matching_camera(record.name, record.getMessage())
            if camera:
                self.hass.loop.call_soon_threadsafe(self.watcher.enqueue, camera, time.monotonic())
        except Exception:
            # Never propagate a monitor failure into an HA stream-worker thread.
            # Do not recursively log or call handleError (which can itself fail).
            return

class Watcher:
    def __init__(self, hass):
        self.hass = hass
        self.policy = Policy()
        self.store = Store(hass, 1, DOMAIN + ".cooldown")
        self.dashboard_mode_store = Store(hass, 1, DOMAIN + ".dashboard_live")
        self.dashboard_live = "on"
        self.dashboard_mode_lock = asyncio.Lock()
        self.dashboard_mode_persisted = False
        self.next_reload = 0.0
        self.reload_in_progress = False
        self.reload_task = None
        self.startup_marker = None
        self.startup_pending = False
        self.suppress_until = 0.0
        self.reload_origin = None
        self.started = False
        self.tasks = set()
        self.pending = set()
        self.lock = asyncio.Lock()
        self.stopping = False
        self.handler = Listener(hass, self)
        # ---- 1.1.0: shared coordination state ----
        self.modes = dict(DEFAULT_MODES)
        self.battery = BatteryPolicy()
        self.pairs = {}
        self.pair_problems = {}
        self.entity_camera = {}
        self.last_reload_wall = 0.0
        self.last_battery_reload = None
        self.persisted_marker = None
        self.ledger = []
        self.errors = []
        self.last_evaluation = None
        self.battery_boot_until = 0.0
        self.outage_until = 0.0
        self.battery_eval_at = None
        self.unsubs = []
        self.state_unsub = None
        self.playback_since = self.playback_last = None
        self.playback_attempted = self.playback_refresh_pending = False
        self.playback_stage = "initial"
        # Retain only the old persisted budget for a compatible downgrade; no navigation code.
        self.kiosk_refresh_running = False
        self.kiosk_refreshes = []
        self.playback_mapping_gap = ()
        self.dot_report_timer = None
        self.dot_report_at = None
        self.dot_last_all_bottom = None
        self.dot_last_all_total = None

    async def start(self):
        if self.started:
            return
        self.started = True
        # Restore at most one cooldown interval; use monotonic time thereafter.
        try:
            data = await self.store.async_load()
            if data is not None:
                saved = float(data["last_reload"])
                if not 0 <= saved < float("inf"):
                    raise ValueError("Invalid cooldown state")
                remaining = max(0.0, min(COOLDOWN, COOLDOWN - (time.time() - saved)))
                self.next_reload = time.monotonic() + remaining
                self.last_reload_wall = saved
                marker = data.get("interrupted_reload")
                if marker is not None:
                    if not self.valid_marker(marker):
                        raise ValueError("Invalid interrupted-reload marker")
                    self.startup_marker = marker
                    self.startup_pending = True
                    self.persisted_marker = marker
        except (KeyError, TypeError, ValueError, OSError):
            self.next_reload = time.monotonic() + COOLDOWN
            data = None
            self.last_reload_wall = time.time()
            self.last_battery_reload = time.time()
            self.error("stream state invalid; conservative shared and battery cooldown applied")
            _LOG.warning("Invalid cooldown storage; using one conservative cooldown interval")
        self.restore_extended(data)
        await self.restore_dashboard_mode()
        self.publish_dot_report(None, "awaiting_report" if self.dashboard_live == "on" else "paused")
        self.suppress_until = self.next_reload
        STREAM_LOG.addHandler(self.handler)
        self.hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, self.stop)
        if self.startup_pending:
            if self.hass.is_running:
                self.schedule_startup_check()
            else:
                self.hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STARTED, self.on_started)
        _LOG.warning("Native Blink recovery monitoring enabled; no browser required for error detection")
        missing = [camera for camera, base in CAMERAS.items() if not self.hass.states.get(camera) or not self.hass.states.get(base)]
        if missing:
            _LOG.warning("Camera mapping not yet available for %s; recovery skipped until entities exist", ", ".join(missing))
        self.start_battery()

    # ------------------------------------------------------------------
    # 1.1.0 persistence of extended state (independently validated sections)
    # ------------------------------------------------------------------
    def publish_dashboard_mode(self):
        self.hass.states.async_set(DASHBOARD_MODE_SENSOR, self.dashboard_live, {
            "friendly_name": "HORUS Blink Dashboard Live Cameras",
            "scope": "dashboard_blink_only",
            "persisted": self.dashboard_mode_persisted,
            "reload_in_progress": self.reload_in_progress,
        })

    async def restore_dashboard_mode(self):
        # A new installation retains live mode; corrupt storage never silently resumes it.
        try:
            data = await self.dashboard_mode_store.async_load()
            if data is None:
                self.dashboard_live = "on"
                await self.dashboard_mode_store.async_save({"mode": "on"})
            elif isinstance(data, dict) and data.get("mode") in ("on", "off"):
                self.dashboard_live = data["mode"]
            else:
                raise ValueError("Invalid dashboard mode")
            self.dashboard_mode_persisted = True
        except Exception:
            self.dashboard_live = "off"
            self.dashboard_mode_persisted = False
            self.error("dashboard mode unavailable; paused conservatively")
        self.publish_dashboard_mode()

    async def manual_refresh(self):
        """One explicit refresh of the uniquely mapped Blink Live View entry only."""
        async with self.lock:
            if self.stopping or self.reload_in_progress or self.startup_pending:
                return {"status": "busy"}
            now = time.monotonic()
            if now < getattr(self, "_manual_refresh_after", 0):
                return {"status": "cooldown"}
            entries = [self.blink_entry(c) for c in PLAYBACK_BLINK]
            if any(e is None or e.domain != "blink_live" for e in entries):
                return {"status": "mapping_unverified"}
            ids = {e.entry_id for e in entries}
            if len(ids) != 1 or any(e.state.value != "loaded" for e in entries):
                return {"status": "mapping_unverified"}
            entry_id = next(iter(ids))
            camera = PLAYBACK_BLINK[0]
            marker = {"camera":camera,"entry_id":entry_id,"boot_retry":True}
            await self.save_checkpoint(marker)
            self._manual_refresh_after = time.monotonic() + 60
            self.reload_in_progress = True
            self.reload_origin = camera
            self.policy.incidents.clear()
            self.playback_since = self.playback_last = None
            self.playback_attempted = self.playback_refresh_pending = False
            self.publish_dashboard_mode()
            self.record("manual","shared_reload",list(PLAYBACK_BLINK),"started")
            self.reload_task = self.hass.async_create_task(
                self.run_shared_reload(camera,None,entry_id,marker,"manual",list(PLAYBACK_BLINK),time.time()))
            done, _ = await asyncio.wait({self.reload_task},timeout=SERVICE_TIMEOUT)
            if not done:
                return {"status":"in_progress"}
            entry = self.hass.config_entries.async_get_entry(entry_id)
            return {"status":"entry_loaded_playback_unverified" if entry and entry.domain=="blink_live" and entry.state.value=="loaded" and self.persisted_marker is None else "unverified"}

    async def set_dashboard_live(self, mode):
        if mode not in ("on", "off"):
            raise ValueError("mode must be on or off")
        async with self.dashboard_mode_lock:
            if self.stopping:
                raise ValueError("watchdog stopping")
            # Pause gates all new actions immediately; existing shared reloads are not cancelled.
            # Live may resume only after the new value is durably recorded.
            if mode == "off":
                self.dashboard_live = "off"
                self.dashboard_mode_persisted = False
                self.policy.incidents.clear()
                self.playback_since = self.playback_last = None
                self.playback_attempted = self.playback_refresh_pending = False
                self.playback_stage = "paused"
                self.publish_dot_report(None, "paused")
                self.publish_dashboard_mode()
            try:
                await self.dashboard_mode_store.async_save({"mode": mode})
            except Exception:
                self.dashboard_live = "off"
                self.dashboard_mode_persisted = False
                self.publish_dashboard_mode()
                self.error("dashboard live mode write failed; paused conservatively")
                raise
            self.dashboard_live = mode
            self.dashboard_mode_persisted = True
            self.publish_dashboard_mode()
            if mode == "on":
                self.playback_stage = "initial"
                self.publish_dot_report(None, "awaiting_report")
                self.schedule_battery_eval(30)
            return {"mode": mode, "persisted": True, "reload_in_progress": self.reload_in_progress}

    def restore_extended(self, data):
        now = time.time()
        if not isinstance(data, dict):
            return
        try:
            modes = data.get("modes", {})
            if not isinstance(modes, dict) or any(k not in DEFAULT_MODES or v not in MODES for k, v in modes.items()):
                raise ValueError("modes")
            self.modes.update(modes)
        except ValueError:
            self.error("mode state invalid; defaults restored (stream active, battery shadow)")
        try:
            raw = data.get("last_battery_reload")
            if raw is not None:
                if not isinstance(raw, (int, float)) or isinstance(raw, bool) or not math.isfinite(raw) or raw < 0:
                    raise ValueError("battery cooldown")
                # A future timestamp is clamped to now: at most one full cooldown.
                self.last_battery_reload = min(float(raw), now)
            if "battery" in data:
                self.battery = BatteryPolicy.from_dict(data["battery"], now)
        except (ValueError, TypeError):
            self.battery = BatteryPolicy()
            self.last_battery_reload = now
            self.error("battery state invalid; incidents discarded, conservative six-hour battery cooldown applied")
            _LOG.warning("Invalid battery recovery state; incidents discarded and battery cooldown restarted")
        stamps = data.get("kiosk_refreshes", [])
        if isinstance(stamps, list) and all(type(t) in (int, float) and 0 <= t <= now for t in stamps):
            self.kiosk_refreshes = [t for t in stamps if now - t < 3600]
        else:
            self.kiosk_refreshes = [now] * 3
            self.error("invalid kiosk refresh budget; conservative hourly hold")
        ledger = data.get("ledger", [])
        if isinstance(ledger, list):
            self.ledger = [x for x in ledger if isinstance(x, dict) and isinstance(x.get("source"), str)][-MAX_LEDGER:]
        else:
            self.error("ledger invalid; history discarded")

    def snapshot(self):
        data = {"last_reload": self.last_reload_wall or 0.0,
                "modes": dict(self.modes),
                "last_battery_reload": self.last_battery_reload,
                "battery": self.battery.to_dict(),
                "ledger": self.ledger[-MAX_LEDGER:],
                "kiosk_refreshes": list(self.kiosk_refreshes)}
        if self.persisted_marker is not None:
            data["interrupted_reload"] = self.persisted_marker
        return data

    async def save_state(self):
        """Persist without touching the cooldown timestamp or the reload marker."""
        try:
            async with asyncio.timeout(SERVICE_TIMEOUT):
                await self.store.async_save(self.snapshot())
        except Exception:
            self.error("unable to persist watchdog state")
            _LOG.warning("Unable to persist Blink watchdog state; in-memory state retained")

    def spawn(self, coro):
        task = self.hass.async_create_task(coro)
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)
        return task

    def error(self, text):
        self.errors.append({"at": round(time.time(), 3), "error": text})
        del self.errors[:-MAX_ERRORS]

    def record(self, source, action, cameras, outcome):
        self.ledger.append({"at": round(time.time(), 3), "source": source, "action": action,
                            "cameras": list(cameras), "outcome": outcome})
        del self.ledger[:-MAX_LEDGER]

    # ------------------------------------------------------------------
    # 1.1.0 battery-replacement recovery (shares lock, cooldown and ledger)
    # ------------------------------------------------------------------
    def start_battery(self):
        self.battery_boot_until = time.monotonic() + BOOT_SETTLE
        try:
            bus = self.hass.bus
            self.unsubs.append(bus.async_listen("call_service", self.on_call_service))
        except Exception:
            self.error("external reload detection unavailable")
        try:
            _, event = _helpers()
            self.unsubs.append(event.async_track_time_interval(self.hass, self.on_interval, _interval()))
        except Exception:
            self.error("battery monitoring helpers unavailable; battery recovery inactive")
            _LOG.warning("Battery recovery helpers unavailable; battery recovery inactive")
            return
        self.rediscover()

    async def on_interval(self, now=None):
        if self.stopping:
            return
        self.rediscover()
        for camera in tuple(self.pairs):
            self.observe(camera)
        self.spawn(self.battery_evaluate())

    def rediscover(self):
        try:
            device_registry, event = _helpers()
            ents = entity_registry.async_get(self.hass).entities.values()
            snap = [{"entity_id": e.entity_id, "domain": e.entity_id.split(".", 1)[0], "platform": e.platform,
                     "device_id": e.device_id,
                     "device_class": e.device_class or getattr(e, "original_device_class", None)} for e in ents]
            devices = {d.id: {"identifiers": list(d.identifiers)}
                       for d in device_registry.async_get(self.hass).devices.values()}
        except Exception:
            self.error("camera discovery failed")
            return
        pairs, problems = pair_cameras(snap, devices, CAMERAS)
        self.pair_problems = problems
        if pairs != self.pairs:
            for camera in set(self.pairs) - set(pairs):
                self.battery.forget_camera(camera)
            self.pairs = pairs
            self.entity_camera = {}
            for camera, info in pairs.items():
                for entity in (camera, info["base"], info["battery_sensor"]):
                    if entity:
                        self.entity_camera[entity] = camera
            if self.state_unsub is not None:
                self.state_unsub()
                self.state_unsub = None
            if self.entity_camera:
                self.state_unsub = event.async_track_state_change_event(
                    self.hass, list(self.entity_camera), self.on_state)
            for camera in pairs:
                self.observe(camera)

    @_callback
    def on_state(self, event):
        camera = self.entity_camera.get(event.data.get("entity_id"))
        if camera and not self.stopping:
            self.observe(camera)

    def evidence(self, camera):
        info = self.pairs.get(camera)
        if not info:
            return None, None
        live = self.hass.states.get(camera)
        base = self.hass.states.get(info["base"])
        sensor = self.hass.states.get(info["battery_sensor"]) if info["battery_sensor"] else None
        if live is None or base is None or base.state in ("unknown", "unavailable"):
            return None, None
        battery = battery_value(base.attributes.get("battery"),
                                sensor.state if sensor is not None and sensor.state not in ("unknown", "unavailable") else None)
        return battery, online_value(live.state, live.attributes)

    def low_battery(self, camera):
        """Do not let contradictory or missing reports erase explicit low evidence."""
        if camera not in CAMERAS:
            return False
        info = self.pairs.get(camera, {})
        base = self.hass.states.get(info.get("base", CAMERAS[camera]))
        sensor_id = info.get("battery_sensor")
        sensor = self.hass.states.get(sensor_id) if sensor_id else None
        return (battery_value(base.attributes.get("battery") if base is not None else None) == "low"
                or battery_value(sensor.state if sensor is not None else None) == "low")

    def camera_playback_status(self, camera, live):
        """Frame evidence is separate from availability; unknown is never offline."""
        if live is True:
            return "live"
        if camera not in PLAYBACK_BLINK:
            return "stream_unavailable" if live is False else "unknown"
        state = self.hass.states.get(camera)
        online = online_value(state.state, state.attributes) if state is not None else None
        if online is False:
            return "offline"
        if online is True and self.low_battery(camera):
            return "low_battery"
        if online is True and live is False:
            return "online_stream_unavailable"
        return "unknown"

    def blink_entry(self, camera):
        entity = entity_registry.async_get(self.hass).async_get(camera)
        entry = self.hass.config_entries.async_get_entry(entity.config_entry_id) if entity and entity.config_entry_id else None
        return entry if entry and entry.domain == "blink_live" and entry.disabled_by is None else None

    def suppressed(self):
        now = time.monotonic()
        return (self.dashboard_live != "on" or self.stopping or self.startup_pending or self.reload_in_progress or now < self.suppress_until
                or now < self.battery_boot_until or now < self.outage_until)

    def observe(self, camera):
        if self.modes["battery"] == "off" or camera not in self.pairs:
            return
        battery, online = self.evidence(camera)
        # Integration-wide unavailability (reload, Blink cloud, network) is a shared outage.
        lives = [self.hass.states.get(c) for c in self.pairs]
        if len(lives) > 1 and all(s is None or s.state == "unavailable" for s in lives):
            self.outage_until = time.monotonic() + COOLDOWN
        entry = self.blink_entry(camera)
        suppressed = self.suppressed() or entry is None or entry.state.value != "loaded"
        result = self.battery.observe(camera, battery, online, time.time(), suppressed)
        if result in TRANSITIONS:
            _LOG.warning("HORUS battery watchdog %s: %s", camera, result)
            self.spawn(self.save_state())
        if result == "returned":
            self.schedule_battery_eval(BATCH_WINDOW + 1)

    def schedule_battery_eval(self, delay):
        delay = max(1.0, min(float(delay), RECONCILE_INTERVAL))
        due = time.monotonic() + delay
        if self.battery_eval_at is not None and self.battery_eval_at <= due and self.battery_eval_at > time.monotonic():
            return
        self.battery_eval_at = due
        async def later():
            await asyncio.sleep(delay)
            await self.battery_evaluate()
        self.spawn(later())

    def shared_ready(self):
        now = time.monotonic()
        return not (self.dashboard_live != "on" or self.stopping or self.startup_pending or self.reload_in_progress
                    or now < self.next_reload or now < self.suppress_until
                    or now < self.battery_boot_until or now < self.outage_until)

    def playback_guard(self):
        """Only the fixed, visible wall kiosk may request playback recovery."""
        from urllib.parse import urlsplit, parse_qs
        def state(entity):
            value = self.hass.states.get(entity)
            return value.state if value is not None else None
        prefix = "entryway_fuller_family_kiosk_"
        if (self.dashboard_live != "on" or not self.hass.is_running or self.stopping
                or state("switch." + prefix + "screen") != "on"
                or state("switch." + prefix + "screensaver") != "off"
                or state("switch." + prefix + "maintenance_mode") != "off"
                or state("alarm_control_panel.home_alarm") not in
                ("disarmed", "armed_home", "armed_away", "armed_night", "armed_vacation", "armed_custom_bypass")
                or state("script.horus_doorbell_live_view") != "off"):
            return False
        # Mirror the existing kiosk recovery guard: do not disrupt a recent doorbell.
        doorbell = self.hass.states.get("script.horus_doorbell_live_view")
        last_triggered = doorbell.attributes.get("last_triggered") if doorbell else None
        if last_triggered is not None:
            try:
                from datetime import datetime
                stamp = last_triggered.timestamp() if hasattr(last_triggered, "timestamp") else datetime.fromisoformat(last_triggered).timestamp()
                if time.time() - stamp < 60:
                    return False
            except (TypeError, ValueError, OverflowError):
                return False
        url = urlsplit(state("sensor." + prefix + "current_page") or "")
        return (url.scheme == "http" and url.netloc == "192.168.1.208"
                and url.path == "/fuller-family-test/kiosk-security"
                and parse_qs(url.query).get("horus_kiosk") == ["1"])

    def publish_dot_report(self, failed, reason="reported"):
        """Report only the managed kiosk's unified dot observations; expire on silence."""
        if self.dot_report_timer is not None:
            self.dot_report_timer.cancel()
            self.dot_report_timer = None
        setter = getattr(self.hass.states, "async_set", None)
        if not callable(setter):
            return
        attrs = {"friendly_name": "HORUS Kiosk Camera Playback", "icon": "mdi:cctv",
                 "bottom_expected": len(PLAYBACK_BLINK), "total_expected": len(PLAYBACK_CAMERAS),
                 "source": "kiosk_white_dot_v3", "status": reason,
                 "last_report_at": self.dot_report_at,
                 "last_all_bottom_live_at": self.dot_last_all_bottom,
                 "last_all_total_live_at": self.dot_last_all_total}
        if failed is None:
            attrs.update({"bottom_live": None, "total_live": None, "camera_live": None,
                          "camera_status": {c: self.camera_playback_status(c, None) for c in sorted(PLAYBACK_CAMERAS)}})
            setter(PLAYBACK_SENSOR, "unavailable", attrs)
            return
        now = time.time()
        failed = set(failed)
        live = {c: c not in failed for c in sorted(PLAYBACK_CAMERAS)}
        bottom = sum(live[c] for c in PLAYBACK_BLINK)
        total = sum(live.values())
        self.dot_report_at = now
        if bottom == len(PLAYBACK_BLINK):
            self.dot_last_all_bottom = now
        if total == len(PLAYBACK_CAMERAS):
            self.dot_last_all_total = now
        attrs.update({"bottom_live": bottom, "total_live": total, "camera_live": live,
                      "camera_status": {c: self.camera_playback_status(c, playing) for c, playing in live.items()},
                      "last_report_at": now, "last_all_bottom_live_at": self.dot_last_all_bottom,
                      "last_all_total_live_at": self.dot_last_all_total})
        setter(PLAYBACK_SENSOR, str(total), attrs)
        self.dot_report_timer = self.hass.loop.call_later(PLAYBACK_REPORT_TTL, self.publish_dot_report, None, "stale")

    async def playback_report(self, failed, indicator_version=None):
        """Fresh complete kiosk observations, not entity availability, drive recovery.
        All paths use the existing lock, persisted checkpoint and shared worker.
        One attempt per incident until actual playback is verified again.
        """
        if (not isinstance(failed, list) or len(failed) > len(PLAYBACK_CAMERAS)
                or any(not isinstance(c, str) or c not in PLAYBACK_CAMERAS for c in failed)
                or len(set(failed)) != len(failed)):
            raise ValueError("Invalid fixed surveillance camera set")
        async with self.lock:
            now = time.monotonic()
            if self.dashboard_live != "on":
                self.playback_since = self.playback_last = None
                self.publish_dot_report(None, "paused")
                return {"status": "paused"}
            # Old dashboards cannot substantiate 9-feed counts. Do not act or accumulate time.
            if indicator_version != 3:
                self.playback_since = self.playback_last = None
                self.publish_dot_report(None, "indicator_upgrade_required")
                return {"status": "indicator_upgrade_required"}
            if not self.playback_guard() or self.modes["stream"] != "active":
                self.playback_since = self.playback_last = None
                if indicator_version == 3:
                    self.publish_dot_report(None, "protected")
                return {"status": "protected"}
            raw_failed = list(failed)
            # Live HA registry verification: all eight configured Blink entities currently
            # expose Boolean online and share one blink_live entry. Recheck every candidate.
            # Missing/ambiguous telemetry is not evidence of online playback.
            candidates = [c for c in raw_failed if c in PLAYBACK_BLINK
                          and (state := self.hass.states.get(c)) is not None
                          and state.state not in ("unknown", "unavailable", "off")
                          and state.attributes.get("online") is True
                          and not self.low_battery(c)]
            mapped = {c: self.blink_entry(c) for c in candidates}
            failed = [c for c in candidates if mapped[c] is not None
                      and mapped[c].domain == "blink_live" and mapped[c].state.value == "loaded"]
            gap = tuple(sorted(set(candidates) - set(failed)))
            entry_ids = {mapped[c].entry_id for c in failed}
            if len(entry_ids) > 1:
                gap = tuple(sorted(set(gap) | set(failed)))
                failed = []  # Refuse ambiguous multi-entry recovery; never select arbitrarily.
            if gap != self.playback_mapping_gap:
                self.playback_mapping_gap = gap
                if gap:
                    self.record("playback", "mapping_guard", gap, "unverified_entry")
                    _LOG.warning("HORUS Blink playback mapping unverified: %s", ", ".join(gap))
                    await self.save_state()
            reason = ("manual_review" if failed and self.playback_stage == "manual_review"
                      else "unverified_entry" if gap else "degraded" if raw_failed else "reported")
            self.publish_dot_report(raw_failed, reason)
            if self.reload_in_progress:
                return {"status": "recovering"}
            if self.playback_refresh_pending:
                self.playback_refresh_pending = False
                self.playback_stage = "verify_players"
                self.playback_last = self.playback_since = None
                return {"status": "refresh_blink_players"}
            if not failed:
                if self.playback_attempted:
                    self.record("playback", "degraded" if raw_failed else "verified",
                                raw_failed if raw_failed else sorted(PLAYBACK_CAMERAS),
                                "ineligible_fault_remains" if raw_failed else "all_eight_playing")
                    await self.save_state()
                self.playback_since = self.playback_last = None
                self.playback_attempted = False
                self.playback_stage = "initial"
                return {"status": "unverified_entry" if gap else "degraded" if raw_failed else "healthy"}
            if self.playback_last is None or now - self.playback_last > 6:
                self.playback_since = now
            self.playback_last = now
            if self.playback_attempted:
                if self.playback_since is None or now - self.playback_since < PLAYBACK_SETTLE:
                    return {"status": "verifying_playback"}
                if self.playback_stage != "manual_review":
                    self.playback_stage = "manual_review"
                    self.record("playback", "manual_review", failed, "blink_only_recovery_exhausted")
                    _LOG.warning("HORUS Blink playback recovery exhausted; protected local stream untouched: %s", ", ".join(failed))
                    await self.save_state()
                    # Fixed notification ID deduplicates alerts even across Core restarts.
                    try:
                        await self.hass.services.async_call("persistent_notification", "create", {
                            "notification_id": "horus_blink_playback_manual_review",
                            "title": "HORUS camera recovery needs attention",
                            "message": "Automatic Blink playback recovery was exhausted. Reolink was not restarted. Affected Blink feeds: " + ", ".join(failed)}, blocking=True)
                    except Exception:
                        self.error("unable to publish Blink manual-review notification")
                self.publish_dot_report(raw_failed, "manual_review")
                return {"status": "manual_review"}
            if self.playback_since is None:
                self.playback_since = now
            if now - self.playback_since < PLAYBACK_SETTLE:
                return {"status": "waiting"}
            if self.startup_pending or now < max(self.next_reload, self.suppress_until):
                return {"status": "cooldown"}
            # Only eligible Blink failures can request the fixed shared Blink reload.
            # A missing unrelated roster member must not prevent recovery of a known one.
            # Multiple eligible entries are refused above; only one verified entry may be reloaded.
            camera = failed[0]
            entry = mapped[camera]
            failed = [c for c in failed if mapped[c].entry_id == entry.entry_id]
            marker = {"camera": camera, "entry_id": entry.entry_id, "boot_retry": False}
            # Persist first; if persistence fails, do not call the reload.
            await self.save_checkpoint(marker)
            self.next_reload = time.monotonic() + COOLDOWN
            self.suppress_until = self.next_reload
            current = self.blink_entry(camera)
            if (not self.playback_guard() or self.modes["stream"] != "active"
                    or current is None or current.domain != "blink_live" or current.entry_id != entry.entry_id
                    or current.state.value != "loaded" or self.low_battery(camera)):
                await self.save_checkpoint(None)
                return {"status": "protected"}
            self.playback_attempted = True
            self.playback_stage = "reloading"
            self.reload_in_progress = True
            self.reload_origin = camera
            self.policy.incidents.clear()
            self.record("playback", "shared_reload", failed, "started")
            _LOG.warning("HORUS 10-second playback recovery: reloading shared Blink Live View for %s", ", ".join(failed))
            self.reload_task = self.hass.async_create_task(
                self.run_shared_reload(camera, None, entry.entry_id, marker, "playback", failed, time.time()))
            return {"status": "recovering"}

    async def battery_evaluate(self):
        try:
            async with self.lock:
                self.battery_eval_at = None
                self.last_evaluation = time.time()
                now = time.time()
                if self.battery.expire(now):
                    await self.save_state()
                if self.dashboard_live != "on" or self.modes["battery"] == "off" or self.stopping:
                    return
                action, cams, until = self.battery.decide(now, self.last_battery_reload, self.shared_ready())
                if action == "wait":
                    self.schedule_battery_eval((until - now + 1) if until else 30)
                    return
                if action != "reload":
                    return
                valid = [c for c in cams if self.evidence(c) == ("ok", True)]
                for camera in set(cams) - set(valid):
                    self.observe(camera)   # regress via the policy, never guess
                entries = {id(self.blink_entry(c)): self.blink_entry(c) for c in valid}
                entry = next(iter(entries.values())) if len(entries) == 1 else None
                if not valid or entry is None or entry.state.value != "loaded":
                    if valid:
                        self.error("battery recovery skipped: Blink Live View entry not uniquely loaded")
                    return
                if self.modes["battery"] == "shadow":
                    fresh = [c for c in valid if not self.battery.incidents[c].shadow_reported]
                    if fresh:
                        for camera in fresh:
                            self.battery.incidents[camera].shadow_reported = True
                        self.record("battery", "would_reload", fresh, "shadow_mode_no_action")
                        _LOG.warning("HORUS battery watchdog (shadow) would reload Blink Live View for %s", ", ".join(fresh))
                        await self.save_state()
                    return
                started = time.time()
                previous = self.last_battery_reload
                self.last_battery_reload = started
                marker = {"camera": valid[0], "entry_id": entry.entry_id, "boot_retry": False,
                          "kind": "battery", "cameras": list(valid)}
                try:
                    await self.save_checkpoint(marker)
                except Exception:
                    self.last_battery_reload = previous if previous is not None else started
                    self.error("battery reload skipped: checkpoint could not be persisted")
                    _LOG.warning("Battery reload skipped: checkpoint could not be persisted")
                    return
                current = self.blink_entry(valid[0])
                if self.stopping or not self.shared_ready() or current is None or current.entry_id != entry.entry_id or current.state.value != "loaded":
                    _LOG.warning("Battery reload skipped after persistence; conservative cooldown retained")
                    await self.save_checkpoint(None)
                    return
                self.reload_in_progress = True
                self.reload_origin = valid[0]
                self.next_reload = time.monotonic() + COOLDOWN
                self.suppress_until = self.next_reload
                self.policy.incidents.clear()   # stream incidents are collateral of the shared reload
                self.record("battery", "shared_reload", valid, "started")
                for camera in valid:
                    self.health(camera, "PERSISTENT")
                _LOG.warning("Battery recovery reloading Blink Live View once for %s; playback unverified", ", ".join(valid))
                self.reload_task = self.hass.async_create_task(
                    self.run_shared_reload(valid[0], None, entry.entry_id, marker, "battery", valid, started))
                done, _ = await asyncio.wait({self.reload_task}, timeout=SERVICE_TIMEOUT)
                if not done:
                    _LOG.warning("Battery-triggered Blink reload still running; all recovery inhibited until it finishes")
        except asyncio.CancelledError:
            raise
        except Exception:
            self.error("battery evaluation failed")
            _LOG.exception("Battery recovery evaluation failed; no action taken")

    def after_reload(self, source, cameras, started, loaded):
        """Shared post-reload bookkeeping; never raises into the reload worker."""
        try:
            outcome = "entry_loaded_playback_unverified" if loaded else "entry_not_loaded_manual_review"
            if source == "playback" and self.dashboard_live == "on":
                self.playback_refresh_pending = True
            if source == "battery":
                self.battery.mark_reloaded(cameras, time.time(), "battery_reload_" + outcome)
            covered = self.battery.covered_by_reload(started, source)
            self.record(source, "shared_reload", list(cameras) + covered, outcome)
            if loaded:
                self.spawn(self.post_check(list(cameras) + covered))
        except Exception:
            self.error("post-reload bookkeeping failed")

    async def post_check(self, cameras):
        await asyncio.sleep(POST_CHECK_DELAY)
        online = [c for c in cameras if self.hass.states.get(c) is not None
                  and online_value(self.hass.states.get(c).state, self.hass.states.get(c).attributes) is True]
        self.record("post_check", "camera_online_reported", online, "online_reported_playback_unverified")
        await self.save_state()

    @_callback
    def on_call_service(self, event):
        """Detect a Blink Live View reload performed by anyone else (e.g. ChatGPT)."""
        try:
            data = event.data
            if data.get("domain") != "homeassistant" or data.get("service") != "reload_config_entry" or self.reload_in_progress:
                return
            sd = data.get("service_data") or {}
            ids = set()
            for key in ("entry_id",):
                value = sd.get(key)
                ids.update([value] if isinstance(value, str) else value or [])
            reg = entity_registry.async_get(self.hass)
            entities = sd.get("entity_id")
            for entity_id in ([entities] if isinstance(entities, str) else entities or []):
                item = reg.async_get(entity_id)
                if item and item.config_entry_id:
                    ids.add(item.config_entry_id)
            blink = [i for i in ids if (e := self.hass.config_entries.async_get_entry(i)) is not None and e.domain == "blink_live"]
            if not blink:
                return
            self.external_reload(time.time(), "external")
        except Exception:
            self.error("external reload detection failed")

    def external_reload(self, at, source):
        mono = time.monotonic()
        self.next_reload = max(self.next_reload, mono + COOLDOWN)
        self.suppress_until = max(self.suppress_until, self.next_reload)
        self.last_reload_wall = max(self.last_reload_wall or 0.0, at)
        # Conservative: an outside reload also starts the six-hour battery cooldown.
        self.last_battery_reload = max(self.last_battery_reload or 0.0, at)
        self.policy.incidents.clear()
        covered = self.battery.covered_by_reload(at, source)
        self.record(source, "shared_reload_observed", covered, "cooldowns_applied")
        _LOG.warning("Blink Live View reload by another caller observed; shared and battery cooldowns applied")
        self.spawn(self.save_state())

    async def import_battery_ledger(self, last_reload_at):
        """Import the ChatGPT battery watchdog's last reload (epoch seconds)."""
        now = time.time()
        if (not isinstance(last_reload_at, (int, float)) or isinstance(last_reload_at, bool)
                or not math.isfinite(last_reload_at) or last_reload_at < 0 or last_reload_at > now + 300):
            raise ValueError("last_reload_at must be a past epoch timestamp")
        async with self.lock:
            self.last_battery_reload = max(self.last_battery_reload or 0.0, float(last_reload_at))
            if now - last_reload_at < COOLDOWN:
                self.external_reload(float(last_reload_at), "imported")
            else:
                self.record("imported", "battery_ledger", [], "battery_cooldown_reconciled")
            await self.save_state()

    async def set_mode(self, watchdog, mode):
        if watchdog not in DEFAULT_MODES or mode not in MODES:
            raise ValueError("watchdog must be stream|battery and mode off|shadow|active")
        async with self.lock:
            self.modes[watchdog] = mode
            if watchdog == "stream" and not self.reload_in_progress:
                self.playback_since = self.playback_last = None
                self.playback_attempted = self.playback_refresh_pending = False
                self.playback_stage = "initial"
            self.record(watchdog, "mode_changed", [], mode)
            await self.save_state()
        _LOG.warning("HORUS %s recovery mode set to %s", watchdog, mode)
        if watchdog == "battery" and mode != "off":
            for camera in tuple(self.pairs):
                self.observe(camera)
            self.schedule_battery_eval(1)

    def diagnostics(self):
        mono, now = time.monotonic(), time.time()
        battery_left = 0.0 if self.last_battery_reload is None else max(0.0, self.last_battery_reload + BATTERY_COOLDOWN - now)
        last = next((x for x in reversed(self.ledger) if x.get("action") in ("shared_reload", "shared_reload_observed", "would_reload")), None)
        return {
            "component_version": VERSION,
            "dashboard_live_mode": self.dashboard_live,
            "dashboard_mode_persisted": self.dashboard_mode_persisted,
            "modes": dict(self.modes),
            "last_successful_evaluation": self.last_evaluation,
            "reload_in_progress": self.reload_in_progress,
            "startup_reconciliation_pending": self.startup_pending,
            "shared_cooldown_remaining_s": round(max(0.0, self.next_reload - mono, self.suppress_until - mono), 1),
            "battery_cooldown_remaining_s": round(battery_left, 1),
            "playback_incident_attempted": self.playback_attempted,
            "playback_stage": self.playback_stage,
            "playback_kiosk_refresh_running": self.kiosk_refresh_running,
            "playback_player_refresh_pending": self.playback_refresh_pending,
            "stream_incidents": sorted(self.policy.incidents),
            "battery_incidents": {c: i.phase for c, i in sorted(self.battery.incidents.items())},
            "paired_cameras": len(self.pairs),
            "pairing_problems": dict(self.pair_problems),
            "last_recovery_action": last,
            "recent_outcomes": self.battery.closed[-5:],
            "persistent_errors": list(self.errors),
        }

    @staticmethod
    def valid_marker(marker):
        if not isinstance(marker, dict):
            return False
        camera = marker.get("camera")
        if marker.get("kind") == "battery":
            cams = marker.get("cameras")
            if (not isinstance(cams, list) or not cams or camera not in cams
                    or not all(isinstance(c, str) and c.startswith("camera.") for c in cams)):
                return False
        elif camera not in CAMERAS or "kind" in marker or "cameras" in marker:
            return False
        return (isinstance(camera, str)
                and isinstance(marker.get("entry_id"), str)
                and bool(marker["entry_id"])
                and type(marker.get("boot_retry")) is bool)

    async def on_started(self, event):
        self.schedule_startup_check()

    def schedule_startup_check(self):
        if self.stopping or not self.startup_pending:
            return
        task = self.hass.async_create_task(self.reconcile_startup())
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    async def reconcile_startup(self):
        """One bounded boot reconciliation; do not reload a healthy/disabled entry."""
        marker = self.startup_marker
        camera, entry_id = marker["camera"], marker["entry_id"]
        try:
            await asyncio.sleep(BOOT_SETTLE)
            async with self.lock:
                if self.stopping:
                    return
                entity = entity_registry.async_get(self.hass).async_get(camera)
                entry = self.hass.config_entries.async_get_entry(entry_id)
                if (not entity or entity.config_entry_id != entry_id or not entry
                        or entry.domain != "blink_live" or entry.disabled_by is not None):
                    self.health(camera, "PERSISTENT")
                    _LOG.warning("Interrupted Blink reload: entry identity or enabled status no longer matches; no automatic retry")
                    return
                state = entry.state.value
                if state == "loaded":
                    # HA has already restored the integration. Never reload it
                    # merely because a crash marker remains. The interrupted
                    # reload satisfies any battery incident it was started for.
                    if marker.get("kind") == "battery":
                        self.battery.covered_by_reload(time.time(), "interrupted")
                    await self.save_checkpoint(None)
                    self.startup_marker = None
                    _LOG.warning("Interrupted Blink reload reconciled: entry loaded; playback unverified")
                    return
                if self.dashboard_live != "on":
                    _LOG.info("Interrupted Blink reload: dashboard paused; no boot retry")
                    return
                if marker["boot_retry"] or state not in ("not_loaded", "setup_error"):
                    self.health(camera, "PERSISTENT")
                    _LOG.warning("Interrupted Blink reload: state=%s; retry already used or HA managing setup; no automatic retry", state)
                    return
                # Persist the one-shot retry flag before touching the integration.
                retry = {**marker, "boot_retry": True}
                await self.save_checkpoint(retry)
                self.startup_marker = retry
                current = self.hass.config_entries.async_get_entry(entry_id)
                if (self.dashboard_live != "on" or self.stopping or not current or current.domain != "blink_live"
                        or current.disabled_by is not None
                        or current.state.value not in ("not_loaded", "setup_error")):
                    _LOG.warning("Interrupted Blink reload: boot retry skipped after state recheck")
                    return
                self.policy.error(camera, time.monotonic())
                item = self.policy.incidents[camera]
                item.attempted = True
                self.reload_in_progress = True
                self.reload_origin = camera
                self.suppress_until = max(self.suppress_until, time.monotonic() + COOLDOWN)
                self.reload_task = self.hass.async_create_task(
                    self.run_shared_reload(camera, item, entry_id, retry, "boot", retry.get("cameras") or [camera], time.time()))
                done, _ = await asyncio.wait({self.reload_task}, timeout=SERVICE_TIMEOUT)
                if not done:
                    self.health(camera, "PERSISTENT")
                    _LOG.warning("Interrupted Blink boot retry still running; no additional retries")
        except asyncio.CancelledError:
            raise
        except Exception:
            self.health(camera, "PERSISTENT")
            _LOG.exception("Interrupted Blink reload reconciliation failed; no automatic retry")
        finally:
            self.startup_pending = False
            self.suppress_until = max(self.suppress_until, time.monotonic() + COOLDOWN)
            self.next_reload = max(self.next_reload, self.suppress_until)

    async def save_checkpoint(self, marker):
        self.last_reload_wall = time.time()
        previous, self.persisted_marker = self.persisted_marker, marker
        data = self.snapshot()
        try:
            async with asyncio.timeout(SERVICE_TIMEOUT):
                await self.store.async_save(data)
        except BaseException:
            # Never claim an unpersisted checkpoint in later state writes.
            self.persisted_marker = previous
            raise

    async def stop(self, event):
        self.stopping = True
        if self.dot_report_timer is not None:
            self.dot_report_timer.cancel()
            self.dot_report_timer = None
        STREAM_LOG.removeHandler(self.handler)
        for unsub in self.unsubs + ([self.state_unsub] if self.state_unsub else []):
            try:
                unsub()
            except Exception:
                pass
        self.unsubs, self.state_unsub = [], None
        # Cancel only orchestration/refresh tasks, never the shared reload worker.
        tasks = tuple(self.tasks)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        reload_task = self.reload_task
        if reload_task is not None and not reload_task.done():
            done, _ = await asyncio.wait({reload_task}, timeout=SHUTDOWN_WAIT)
            if not done:
                _LOG.warning("Blink reload still running at shutdown; watchdog will not cancel it; Home Assistant owns final shutdown")

    def health(self, camera, status):
        logging.getLogger("horus.blink_health." + camera).warning(
            "HORUS_BLINK_HEALTH %s %s %d", status, camera, int(time.time()*1000))

    def eligible_entry(self, camera):
        state = self.hass.states.get(camera)
        base = self.hass.states.get(CAMERAS[camera])
        if not state or state.state in ("unknown", "unavailable", "off") or state.attributes.get("online") is not True:
            return None
        if not base or base.state in ("unknown", "unavailable", "off") or self.low_battery(camera):
            return None
        entity = entity_registry.async_get(self.hass).async_get(camera)
        entry = self.hass.config_entries.async_get_entry(entity.config_entry_id) if entity and entity.config_entry_id else None
        return entry if entry and entry.domain == "blink_live" and entry.disabled_by is None and entry.state.value == "loaded" else None

    def enqueue(self, camera, observed_at=None):
        now = time.monotonic()
        if observed_at is None:
            observed_at = now
        if self.dashboard_live != "on" or self.stopping or camera not in CAMERAS or self.modes["stream"] == "off":
            return
        # Ignore fallout from shared reloads, including queued pre/during-reload
        # records delivered after the grace window. A new fault must be observed
        # after the full cooldown before any camera can start another incident.
        if self.startup_pending or self.reload_in_progress or now < self.suppress_until or observed_at < self.suppress_until:
            if camera == self.reload_origin and camera in self.policy.incidents:
                item = self.policy.incidents[camera]
                item.last = max(item.last, observed_at)
            return
        if camera in self.pending:
            return
        if not self.eligible_entry(camera):
            # A reload/offline transition is not verified recovery.
            return
        action = self.policy.error(camera, now)
        if action is None:
            item = self.policy.incidents[camera]
            now = time.monotonic()
            if item.attempted and now - item.last_report >= COOLDOWN:
                item.last_report = now
                self.health(camera, "PERSISTENT")
                _LOG.warning("Blink fault persists after recovery attempt for %s; manual review required", camera)
            return
        self.pending.add(camera)
        item = self.policy.incidents[camera]
        task = self.hass.async_create_task(self.act(camera, item, action))
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    async def act(self, camera, item, action):
        try:
            async with self.lock:
                if self.dashboard_live != "on" or self.stopping or self.startup_pending or self.reload_in_progress or time.monotonic() < self.suppress_until or self.policy.incidents.get(camera) is not item:
                    return
                entry = self.eligible_entry(camera)
                if not entry:
                    return
                if self.modes["stream"] == "shadow":
                    # Observe-only: record once per incident, never call a service.
                    if action == "refresh":
                        item.refreshed = time.monotonic()
                    else:
                        item.attempted = True
                    self.record("stream", "would_" + action, [camera], "shadow_mode_no_action")
                    return
                if action == "refresh":
                    try:
                        async with asyncio.timeout(SERVICE_TIMEOUT):
                            await self.hass.services.async_call("homeassistant", "update_entity", {"entity_id": camera}, blocking=True)
                    finally:
                        item.refreshed = time.monotonic()
                    return
                # At most one shared reload per incident; persist BEFORE calling the service.
                if item.attempted:
                    return
                if time.monotonic() < self.next_reload:
                    # Retry only on a later matching error after the cooldown; log once.
                    if not getattr(item, "cooldown_reported", False):
                        self.health(camera, "PERSISTENT")
                        item.cooldown_reported = True
                    return
                item.attempted = True
                item.last_report = time.monotonic()
                self.next_reload = item.last_report + COOLDOWN
                marker = {"camera": camera, "entry_id": entry.entry_id, "boot_retry": False}
                await self.save_checkpoint(marker)
                current = self.eligible_entry(camera)
                if self.dashboard_live != "on" or self.stopping or self.policy.incidents.get(camera) is not item or not current or current.entry_id != entry.entry_id:
                    _LOG.warning("Native Blink reload skipped for %s after persistence; conservative cooldown retained", camera)
                    await self.save_checkpoint(None)
                    return
                # Invalidate other queued camera incidents before the shared call.
                # Keep the origin's attempted flag; arbitrary log writes cannot reset it.
                self.reload_in_progress = True
                self.reload_origin = camera
                self.suppress_until = self.next_reload
                for other in tuple(self.policy.incidents):
                    if other != camera:
                        self.policy.incidents.pop(other, None)
                self.health(camera, "PERSISTENT")
                self.record("stream", "shared_reload", [camera], "started")
                _LOG.warning("Native recovery reloading Blink Live View for %s; all camera recovery suppressed during reload and cooldown", camera)
                # Keep a separate HA-owned worker. asyncio.wait does not cancel
                # pending tasks on timeout OR when its waiting caller is cancelled.
                self.reload_task = self.hass.async_create_task(
                    self.run_shared_reload(camera, item, entry.entry_id, marker, "stream", [camera], time.time()))
                done, _ = await asyncio.wait({self.reload_task}, timeout=SERVICE_TIMEOUT)
                if not done:
                    self.health(camera, "PERSISTENT")
                    _LOG.warning("Blink reload still running for %s; no further recovery until it finishes", camera)
        except asyncio.CancelledError:
            raise
        except TimeoutError:
            self.health(camera, "PERSISTENT")
            _LOG.warning("Native Blink recovery timed out for %s; no immediate retry", camera)
        except Exception:
            self.health(camera, "PERSISTENT")
            _LOG.exception("Native Blink recovery failed for %s", camera)
        finally:
            self.pending.discard(camera)

    async def run_shared_reload(self, camera, item, entry_id, marker, source="stream", cameras=None, started=None):
        # No watchdog-imposed cancellation/timeout around this disruptive service.
        # All recovery remains inhibited until the worker actually exits.
        if self.dashboard_live != "on" and source != "manual":
            # A queued worker has not touched the integration; clear its unused checkpoint.
            self.reload_in_progress = False
            self.playback_refresh_pending = False
            await self.save_checkpoint(None)
            self.publish_dashboard_mode()
            return
        loaded = False
        started = time.time() if started is None else started
        try:
            await self.hass.services.async_call("homeassistant", "reload_config_entry", {"entry_id": entry_id}, blocking=True)
            entry = self.hass.config_entries.async_get_entry(entry_id)
            state = entry.state.value if entry is not None else "missing"
            _LOG.warning("Native Blink reload returned for %s; entry=%s; playback unverified", camera, state)
            loaded = entry is not None and entry.domain == "blink_live" and state == "loaded"
            if not loaded:
                self.health(camera, "PERSISTENT")
                _LOG.warning("Blink entry not loaded after recovery; manual review required")
        except asyncio.CancelledError:
            self.health(camera, "PERSISTENT")
            _LOG.warning("Blink reload cancelled externally by Home Assistant; entry state unverified")
            raise
        except Exception:
            self.health(camera, "PERSISTENT")
            _LOG.exception("Native shared Blink reload failed for %s", camera)
        finally:
            self.next_reload = max(self.next_reload, time.monotonic() + COOLDOWN)
            self.suppress_until = self.next_reload
            if item is not None:
                item.last = max(item.last, self.suppress_until)
            self.after_reload(source, cameras or [camera], started, loaded)
            # Separate failure reporting: do not mask the original service error.
            try:
                await self.save_checkpoint(None if loaded else marker)
            except Exception:
                self.health(camera, "PERSISTENT")
                _LOG.exception("Unable to persist post-reload cooldown; pre-reload timestamp retained")
            finally:
                self.reload_in_progress = False
                self.publish_dashboard_mode()

def _interval():
    from datetime import timedelta
    return timedelta(seconds=RECONCILE_INTERVAL)


async def async_setup(hass, config):
    if DOMAIN in hass.data:
        return True
    watcher = Watcher(hass)
    await watcher.start()
    hass.data[DOMAIN] = watcher
    register_services(hass, watcher)
    return True


def register_services(hass, watcher):
    """Owner/ChatGPT controls; no restart needed. Inputs are validated manually."""
    async def set_mode(call):
        await watcher.set_mode(call.data.get("watchdog"), call.data.get("mode"))

    async def import_ledger(call):
        value = call.data.get("last_reload_at")
        if isinstance(value, str):
            from datetime import datetime
            try:
                value = datetime.fromisoformat(value).timestamp()
            except ValueError as exc:
                raise ValueError("last_reload_at must be ISO-8601 or epoch seconds") from exc
        await watcher.import_battery_ledger(value)

    async def set_dashboard_live(call):
        # Require an authenticated HA user; mode never calls physical camera controls.
        if not call.context.user_id or await hass.auth.async_get_user(call.context.user_id) is None:
            raise ValueError("Authenticated user required")
        return await watcher.set_dashboard_live(call.data.get("mode"))

    async def manual_refresh(call):
        user = await hass.auth.async_get_user(call.context.user_id) if call.context.user_id else None
        if user is None or not user.is_admin:
            raise ValueError("Administrator required")
        return await watcher.manual_refresh()

    async def playback_report(call):
        return await watcher.playback_report(call.data.get("failed"), call.data.get("indicator_version"))

    try:
        hass.services.async_register(DOMAIN, "set_mode", set_mode)
        hass.services.async_register(DOMAIN, "import_battery_ledger", import_ledger)
    except Exception:
        watcher.error("service registration failed")
    try:
        from homeassistant.core import SupportsResponse
        hass.services.async_register(DOMAIN, "playback_report", playback_report, supports_response=SupportsResponse.ONLY)
        hass.services.async_register(DOMAIN, "set_dashboard_live", set_dashboard_live, supports_response=SupportsResponse.ONLY)
        hass.services.async_register(DOMAIN, "manual_refresh", manual_refresh, supports_response=SupportsResponse.ONLY)
    except Exception:
        watcher.error("playback recovery service registration failed")
