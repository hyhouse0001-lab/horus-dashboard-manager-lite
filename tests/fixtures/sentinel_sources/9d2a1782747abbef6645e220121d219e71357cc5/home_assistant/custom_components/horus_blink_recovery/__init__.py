"""Native error detection and repair; playback confirmation stays in the existing kiosk diagnostics.

1.4.0 (Project SENTINEL Standby, owner contract Dec 3 2026) makes Standby the
default Blink dashboard mode (Off / Standby / On; continuous On is retained in
code but disabled), and publishes one shared, deduplicated record of active
Blink motion (motion.py, sensor.horus_blink_motion) with a bounded inactivity
expiry, so every client promotes and releases the same camera at the same time.

1.5.0 (PROJECT VERITAS) adds a persistent, independently reconciled background-activity
ledger (veritas.py, veritas_sources.py, veritas_runtime.py; actions in horus_background).
It only observes: it never wakes, polls or streams a camera and never delays promotion.

1.3.0 (Project SENTINEL) adds an explicit per-camera health state machine
(health.py): battery/offline-aware suspension, per-camera circuit breakers,
a global automatic-reload budget, verified-playback-only incident closure,
stream-session release for suspended cameras, deduplicated notifications,
aggregated logging and structured, redacted recovery records.

1.1.0 adds the battery-replacement recovery path (battery.py). Stream and
battery recovery share ONE lock, ONE cooldown/suppression window, ONE
persisted interrupted-reload checkpoint and ONE recovery ledger.
"""
import asyncio
import json
import logging
import math
import threading
import time

from homeassistant.const import EVENT_HOMEASSISTANT_STARTED, EVENT_HOMEASSISTANT_STOP
from homeassistant.helpers import entity_registry, config_validation as cv
from homeassistant.helpers.storage import Store
from .policy import CAMERAS, COOLDOWN, PREFIX, Policy, matching_camera
from .battery import (BATTERY_COOLDOWN, BATCH_WINDOW, BatteryPolicy, battery_value, online_value)
from .discovery import pair_cameras
from . import health as sentinel
from . import motion as standby

DOMAIN = "horus_blink_recovery"
CONFIG_SCHEMA = cv.empty_config_schema(DOMAIN)
SERVICE_TIMEOUT = 30
SHUTDOWN_WAIT = 15
BOOT_SETTLE = 60
VERSION = "1.5.3"
DASHBOARD_MODE_SENSOR = "sensor.horus_blink_dashboard_live_mode"
HEALTH_SENSOR = "sensor.horus_blink_camera_health"
MOTION_SENSOR = "sensor.horus_blink_motion"
MOTION_EVENT = "horus_blink_motion_observed"
# Owner contract Dec 3 2026: continuous On stays implemented but is disabled for now.
# Re-enabling it is a one-line, reviewable change here (the dashboard reads the attribute).
CONTINUOUS_AVAILABLE = False
API_LOGGERS = ("custom_components.blink_live", "homeassistant.components.blink", "blinkpy")
NOTIFY_PREFIX = "horus_blink_health_"
RELEASE_TIMEOUT = 10
TARGETED_VERIFY = 45      # s for recreated players to show advancing frames before escalating
TARGETED_RESET = 600      # s after which a camera's targeted attempt belongs to a new incident
REPORTER_FRESH = 30       # s: a playback reporter must have reported this recently to verify a reload
PLAYBACK_SENSOR = "sensor.horus_kiosk_camera_playback"          # legacy recovery checkpoint (unchanged)
PLAYBACK_HEALTH_SENSOR = "sensor.horus_kiosk_playback_health"    # STABILIZATION A2 observability
PLAYBACK_REPORT_TTL = 12
PLAYBACK_HEALTH_TTL = 150          # 2.5 x the kiosk's 60 s health heartbeat
PLAYBACK_HEALTH_STATES = ("live", "starting", "stalled", "sleeping", "offline", "throttled", "held", "not_requested", "unknown", "unverified")
PLAYBACK_HEALTH_MAX_AGE_S = 30     # an observation older than this on arrival is rejected
PLAYBACK_HEALTH_MAX_ENTRIES = 32   # bound on cameras per report (managed + ignored)
PLAYBACK_HEALTH_CLOCK_SKEW_S = 300 # beyond this the report is rejected (no receipt-time fallback)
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
SENTINEL_LOG = logging.getLogger("horus.sentinel")


class ApiListener(logging.Handler):
    """Vendor/integration warnings become coarse evidence; raw text is never stored."""
    def __init__(self, hass, watcher):
        super().__init__(logging.WARNING)
        self.hass, self.watcher = hass, watcher
    def emit(self, record):
        try:
            if record.levelno < logging.WARNING:
                return
            kind = sentinel.classify_error(record.getMessage())
            if kind in ("api_throttled", "network", "live_view_523", "unclosed_connection"):
                self.hass.loop.call_soon_threadsafe(self.watcher.api_evidence, kind)
        except Exception:
            return


class DuplicateFilter(logging.Filter):
    """For a camera SENTINEL has suspended (dead battery / confirmed offline),
    collapse repeated identical stream-worker errors: the first per window passes,
    later duplicates are counted and summarised. Non-suspended cameras are untouched."""
    def __init__(self, watcher, camera):
        super().__init__()
        self.watcher, self.camera = watcher, camera
    def filter(self, record):
        try:
            if record.levelno < logging.WARNING or not self.watcher.sentinel.suspended(self.camera):
                return True
            kind = sentinel.classify_error(record.getMessage())
            with self.watcher.log_lock:      # stream-worker threads vs the event loop
                emit, _ = self.watcher.aggregator.accept(self.camera, kind, time.time())
                if not emit:
                    self.watcher.suppressed_logs[self.camera] = self.watcher.suppressed_logs.get(self.camera, 0) + 1
            return emit
        except Exception:
            return True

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
        # 1.3.0: how live Blink tiles stream while Live Cameras is on. Stored apart
        # from on/off so 1.2.6 (rollback) and older dashboards read on/off unchanged.
        self.streaming_store = Store(hass, 1, DOMAIN + ".streaming")
        self.streaming = "battery"
        self.streaming_persisted = False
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
        self.playback_health_report = None
        self.playback_health_times = {"observation": None, "advancing": None, "all_verified": None}
        self.playback_health_timer = None
        self.dot_report_timer = None
        self.dot_report_at = None
        self.dot_last_all_bottom = None
        self.dot_last_all_total = None
        # ---- 1.3.0 SENTINEL ----
        self.sentinel = sentinel.Sentinel()
        self.sentinel_store = Store(hass, 1, DOMAIN + ".sentinel")
        self.sentinel_dirty = False
        self.aggregator = sentinel.Aggregator()
        self.suppressed_logs = {}
        self.api_handler = ApiListener(hass, self)
        self.filters = {}
        self.blocked = {}
        self.recovery_seq = 0
        self.log_lock = threading.Lock()
        self.last_report_wall = None
        # ---- 1.4.0 Standby motion ----
        self.motion = standby.MotionTracker()
        self.promotion_trial = standby.PromotionTrial()
        self.motion_task = None
        self.motion_deadline = None
        self.streaming_migrated = False
        # ---- 1.5.0 VERITAS ----
        self.veritas = None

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
        await self.restore_sentinel()
        await self.restore_dashboard_mode()
        self.publish_dot_report(None, "awaiting_report" if self.dashboard_live == "on" else "paused")
        self.suppress_until = self.next_reload
        STREAM_LOG.addHandler(self.handler)
        for name in API_LOGGERS:
            logging.getLogger(name).addHandler(self.api_handler)
        for camera in PLAYBACK_BLINK:
            self.filters[camera] = DuplicateFilter(self, camera)
            logging.getLogger(PREFIX + camera).addFilter(self.filters[camera])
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
        for camera in PLAYBACK_BLINK:
            self.sentinel_observe(camera)
        self.publish_health()
        try:
            self.unsubs.append(self.hass.bus.async_listen(MOTION_EVENT, self.on_motion))
        except Exception:
            self.error("Blink motion listener unavailable; Standby motion promotion inactive")
        self.publish_motion()
        try:
            from .veritas_runtime import Veritas
            self.veritas = Veritas(self.hass, self, self.hass.config.path(".storage", "horus_veritas.sqlite3"))
            await self.veritas.start()
        except Exception:
            # Isolated from SENTINEL's own error accounting: VERITAS never affects recovery.
            self.veritas = None
            _LOG.warning("HORUS_VERITAS background ledger unavailable; promotion unaffected", exc_info=True)

    # ------------------------------------------------------------------
    # 1.1.0 persistence of extended state (independently validated sections)
    # ------------------------------------------------------------------
    def publish_dashboard_mode(self):
        self.hass.states.async_set(DASHBOARD_MODE_SENSOR, self.dashboard_live, {
            "friendly_name": "HORUS Blink Dashboard Live Cameras",
            "scope": "dashboard_blink_only",
            "persisted": self.dashboard_mode_persisted,
            "reload_in_progress": self.reload_in_progress,
            "streaming": self.streaming,
            "streaming_persisted": self.streaming_persisted,
            # Owner-facing three-way control: off | standby | on (continuous).
            "selected": "off" if self.dashboard_live != "on" else "standby" if self.streaming == "battery" else "on",
            "continuous_available": CONTINUOUS_AVAILABLE,
            "streaming_migrated": self.streaming_migrated,
        })
        self.publish_motion()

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
        # Battery-conscious streaming is the recommended default (owner-approved
        # Dec 1 2026), including on upgrade; continuous remains selectable.
        try:
            data = await self.streaming_store.async_load()
            if data is None:
                self.streaming = "battery"
                await self.streaming_store.async_save({"mode": "battery", "chosen_by_owner": False})
            elif isinstance(data, dict) and data.get("mode") in ("battery", "continuous"):
                self.streaming = data["mode"]
            else:
                raise ValueError("Invalid streaming mode")
            self.streaming_persisted = True
            if self.streaming == "continuous" and not CONTINUOUS_AVAILABLE:
                # Continuous On is disabled by the owner contract: a stored continuous
                # choice becomes Standby (recorded) rather than a greyed-out mode.
                await self.streaming_store.async_save({"mode": "battery", "chosen_by_owner": False,
                                                       "migrated_from": "continuous"})
                self.streaming, self.streaming_migrated = "battery", True
                self.slog(None, "standby_contract", "migrate_streaming", "continuous_to_standby")
        except Exception:
            self.streaming, self.streaming_persisted = "battery", False
            self.error("streaming mode unavailable; battery-conscious streaming used")
        self.publish_dashboard_mode()

    async def manual_refresh(self):
        """One explicit refresh of the uniquely mapped Blink Live View entry only."""
        async with self.lock:
            if self.stopping or self.reload_in_progress or self.startup_pending:
                return {"status": "busy"}
            now = time.monotonic()
            if now < getattr(self, "_manual_refresh_after", 0):
                return {"status": "cooldown"}
            if time.time() < self.sentinel.throttled_until:
                # Reloading during vendor throttling extends the outage; refuse explicitly.
                return {"status": "api_throttled"}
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
            self.sentinel.reload_started([c for c in PLAYBACK_BLINK if not self.sentinel.suspended(c)], time.time(), "manual", automatic=False)
            self.mark_sentinel()
            self.slog(camera, "owner_manual_refresh", "shared_reload", "started", verification="pending_advancing_frames")
            self.record("manual","shared_reload",list(PLAYBACK_BLINK),"started")
            self.reload_task = self.hass.async_create_task(
                self.run_shared_reload(camera,None,entry_id,marker,"manual",list(PLAYBACK_BLINK),time.time()))
            done, _ = await asyncio.wait({self.reload_task},timeout=SERVICE_TIMEOUT)
            if not done:
                return {"status":"in_progress"}
            entry = self.hass.config_entries.async_get_entry(entry_id)
            return {"status":"entry_loaded_playback_unverified" if entry and entry.domain=="blink_live" and entry.state.value=="loaded" and self.persisted_marker is None else "unverified"}

    async def set_dashboard_live(self, mode):
        """off | standby (= battery) | on (live, keeping the current style) | battery | continuous."""
        if mode == "standby":
            mode = "battery"
        if mode not in ("on", "off", "battery", "continuous"):
            raise ValueError("mode must be off, standby, on, battery or continuous")
        if mode == "continuous" and not CONTINUOUS_AVAILABLE:
            raise ValueError("continuous live is disabled; use standby or off")
        if mode in ("battery", "continuous"):
            streaming = mode
            async with self.dashboard_mode_lock:
                if self.stopping:
                    raise ValueError("watchdog stopping")
                if streaming != self.streaming or not self.streaming_persisted:
                    await self.streaming_store.async_save({"mode": streaming, "chosen_by_owner": True})
                    self.streaming, self.streaming_persisted = streaming, True
                    self.slog(None, "owner_streaming_mode", "set_streaming", streaming)
            mode = "on"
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
                # Off releases every automatic Blink episode on all clients at once.
                cleared = self.motion.clear_all("mode_off", time.time())
                test_cleared = self.promotion_trial.finish(time.time(), "mode_off")
                if cleared or test_cleared:
                    self.publish_motion()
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
            self.motion_revalidate()
            if mode == "on":
                self.playback_stage = "initial"
                self.publish_dot_report(None, "awaiting_report")
                self.schedule_battery_eval(30)
            return {"mode": mode, "streaming": self.streaming, "persisted": True, "reload_in_progress": self.reload_in_progress}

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
    # 1.3.0 Project SENTINEL: health classification and recovery gates
    # ------------------------------------------------------------------
    async def restore_sentinel(self):
        try:
            data = await self.sentinel_store.async_load()
            if data is not None:
                self.sentinel = sentinel.Sentinel.from_dict(data, time.time())
        except Exception:
            # Fresh health state never resumes suspended playback by itself: the
            # next observation re-derives suspension from live evidence.
            self.sentinel = sentinel.Sentinel()
            self.error("sentinel health state invalid; re-deriving from live evidence")

    async def save_sentinel(self):
        self.sentinel_dirty = False
        async with asyncio.timeout(SERVICE_TIMEOUT):
            await self.sentinel_store.async_save(self.sentinel.to_dict())

    def mark_sentinel(self):
        if not self.sentinel_dirty:
            self.sentinel_dirty = True
            async def later():
                await asyncio.sleep(2)
                try:
                    await self.save_sentinel()
                except Exception:
                    self.error("unable to persist sentinel health state")
            self.spawn(later())

    def slog(self, device, trigger, decision, result, *, classification=None, attempt=0, cooldown="none",
             verification="not_applicable", evidence=None, correlation=None, level=logging.INFO):
        """One structured, redacted recovery record per decision."""
        now = time.time()
        self.recovery_seq += 1
        item = sentinel.record(device, trigger, evidence or {},
                               classification or (self.sentinel.cam(device).state if device else None),
                               decision, attempt, cooldown, result, verification,
                               correlation or sentinel.correlation_id(device, trigger, now, self.recovery_seq), now)
        try:
            SENTINEL_LOG.log(level, "HORUS_SENTINEL %s", json.dumps(item, sort_keys=True, default=str))
        except Exception:
            pass
        return item

    @staticmethod
    def _stamp(state):
        for key in ("last_reported", "last_updated"):
            value = getattr(state, key, None)
            if value is not None and hasattr(value, "timestamp"):
                try:
                    return value.timestamp()
                except (TypeError, ValueError, OverflowError):
                    pass
        return None

    def health_evidence(self, camera):
        live = self.hass.states.get(camera)
        info = self.pairs.get(camera) or {}
        base = self.hass.states.get(info.get("base") or CAMERAS.get(camera, ""))
        sensor_id = info.get("battery_sensor")
        sensor_state = self.hass.states.get(sensor_id) if sensor_id else None
        online = online_value(live.state, live.attributes) if live is not None else None
        battery = battery_value(
            base.attributes.get("battery") if base is not None and base.state not in ("unknown", "unavailable") else None,
            sensor_state.state if sensor_state is not None and sensor_state.state not in ("unknown", "unavailable") else None)
        pct = None
        if base is not None:
            # blinkpy exposes a raw signal-strength battery level, not a
            # percentage (e.g. the working Tulip doorbell reports 2 + "ok").
            # Only explicitly unit-labelled percentages may trigger CRITICAL.
            unit = base.attributes.get("battery_level_unit") or base.attributes.get("battery_level_unit_of_measurement")
            pct = sentinel.battery_pct(base.attributes.get("battery_level"), "%") if unit == "%" else None
        if sensor_state is not None and sensor_state.attributes.get("unit_of_measurement") == "%":
            pct = sentinel.battery_pct(sensor_state.state, "%")
        stamps = [t for t in (self._stamp(live) if live is not None else None,
                              self._stamp(base) if base is not None else None) if t is not None]
        available = not (live is None or live.state == "unavailable" or base is None or base.state == "unavailable")
        return sentinel.Evidence(online=online, battery=battery, battery_pct=pct,
                                 reported_at=max(stamps) if stamps else None, available=available)

    def others_online(self, camera):
        for other in PLAYBACK_BLINK:
            if other == camera:
                continue
            state = self.hass.states.get(other)
            if state is not None and online_value(state.state, state.attributes) is True:
                return True
        return False

    def sentinel_observe(self, camera, now=None):
        if camera not in PLAYBACK_BLINK or self.stopping:
            return None
        now = time.time() if now is None else now
        try:
            ev = self.health_evidence(camera)
            change = self.sentinel.observe(camera, ev, now, self.others_online(camera),
                                           reload_in_progress=self.reload_in_progress,
                                           dashboard_live=self.dashboard_live == "on")
        except Exception:
            self.error("sentinel classification failed")
            return None
        item = self.sentinel.cam(camera)
        if change is not None:
            old, new = change
            self.mark_sentinel()
            level = logging.WARNING if new in sentinel.DEGRADED else logging.INFO
            self.slog(camera, "telemetry", "classify", new, classification=new, level=level,
                      evidence={"online": ev.online, "battery": ev.battery, "previous": old,
                                "reasons": ",".join(item.reasons)})
        if item.suspended_since is not None and item.sessions_released_at is None:
            item.sessions_released_at = now
            self.spawn(self.release_sessions(camera))
        if self.sentinel.needs_notification(camera):
            item.notified = True
            self.mark_sentinel()
            self.spawn(self.notify(camera, item.state))
        if item.dismiss:
            item.dismiss = False
            item.sessions_released_at = None
            self.mark_sentinel()
            self.spawn(self.dismiss(camera))
        elif item.suspended_since is None and item.sessions_released_at is not None:
            item.sessions_released_at = None
        return change

    def sentinel_allows(self, camera, now=None):
        now = time.time() if now is None else now
        allowed, reason = self.sentinel.may_trigger_recovery(camera, now)
        if not allowed and self.blocked.get(camera) != reason:
            self.blocked[camera] = reason
            self.slog(camera, "recovery_request", "blocked", reason, cooldown=reason)
        elif allowed:
            self.blocked.pop(camera, None)
        return allowed

    def api_evidence(self, kind):
        if self.stopping:
            return
        now = time.time()
        was = now < self.sentinel.throttled_until
        self.sentinel.api_error(kind, now)
        if kind == "api_throttled" and not was:
            self.mark_sentinel()
            self.slog(None, "vendor_api", "suspend_cloud_recovery", "api_throttled",
                      classification=sentinel.THROTTLED, cooldown="%ds" % sentinel.THROTTLE_HOLD_S,
                      level=logging.WARNING)

    def expire_verification(self, now=None):
        now = time.time() if now is None else now
        if not self.reporter_active(now):
            # Nobody can observe frames: never score an unobservable window against a camera.
            if self.sentinel.cancel_verification(now):
                self.mark_sentinel()
            return
        for camera in self.sentinel.expire_reload_windows(now):
            b = self.sentinel.cam(camera).breaker
            self.mark_sentinel()
            self.slog(camera, "post_reload_window", "open_circuit",
                      "locked" if b.state(now) == "locked" else "open",
                      attempt=b.failures, cooldown="until %.0f" % b.open_until,
                      verification="no_advancing_frames", level=logging.WARNING)
            self.sentinel_observe(camera, now)

    def _camera_entity(self, camera):
        data = getattr(self.hass, "data", None)
        component = data.get("camera") if isinstance(data, dict) else None
        getter = getattr(component, "get_entity", None)
        return getter(camera) if callable(getter) else None

    async def release_sessions(self, camera, trigger="suspension"):
        """Stop one camera's HA stream worker (suspension, or targeted recovery)."""
        result = "no_active_session"
        try:
            entity = self._camera_entity(camera)
            stream = getattr(entity, "stream", None) if entity is not None else None
            stop = getattr(stream, "stop", None)
            if callable(stop):
                async with asyncio.timeout(RELEASE_TIMEOUT):
                    await stop()
                result = "stream_worker_stopped"
            elif entity is None:
                result = "entity_unresolved"
        except Exception as exc:
            result = "release_failed:" + type(exc).__name__
        self.slog(camera, trigger, "release_sessions", result,
                  level=logging.WARNING if result.startswith("release_failed") else logging.INFO)
        return result

    def _notify_id(self, camera):
        return NOTIFY_PREFIX + camera.split(".", 1)[-1]

    async def notify(self, camera, state):
        text = {sentinel.DEPLETED: "appears to have a depleted battery (low battery was reported, then the camera stayed offline)",
                sentinel.OFFLINE: "has been offline for more than 10 minutes",
                sentinel.CRITICAL: "reports a critically low battery",
                sentinel.MANUAL: "did not recover after repeated attempts"}.get(state, "needs attention")
        try:
            await self.hass.services.async_call("persistent_notification", "create", {
                "notification_id": self._notify_id(camera),
                "title": "HORUS camera needs attention" if state == sentinel.MANUAL else "HORUS camera paused to save battery",
                "message": ("%s %s. Live playback and automatic recovery for this camera are paused; "
                            "other cameras are unaffected. Normal operation resumes automatically when the camera "
                            "reports online again (for example after a battery change).") % (camera, text)},
                blocking=True)
            self.slog(camera, "suspension", "notify_once", "notified")
        except Exception:
            self.error("unable to publish camera health notification")

    async def dismiss(self, camera):
        try:
            await self.hass.services.async_call("persistent_notification", "dismiss",
                                                {"notification_id": self._notify_id(camera)}, blocking=True)
        except Exception:
            pass
        self.slog(camera, "fresh_telemetry", "resume_normal_operation", "restored")

    async def reset_camera_health(self, cameras=None):
        now = time.time()
        cameras = [c for c in (cameras or PLAYBACK_BLINK) if c in PLAYBACK_BLINK]
        for camera in cameras:
            self.sentinel.reset(camera, now)
            self.sentinel_observe(camera, now)
            self.slog(camera, "owner_reset", "reset_breaker", "closed")
        self.mark_sentinel()
        self.publish_health()
        return {"reset": cameras}

    def suppressed_snapshot(self):
        with self.log_lock:
            return dict(self.suppressed_logs)

    def reporter_active(self, now=None):
        """A continuous-mode kiosk is currently sending verified nine-feed reports."""
        now = time.time() if now is None else now
        return (self.streaming == "continuous" and self.dashboard_live == "on"
                and self.last_report_wall is not None and now - self.last_report_wall < REPORTER_FRESH)

    # ------------------------------------------------------------------
    # 1.4.0 Standby: shared Blink motion episodes (observation only)
    # ------------------------------------------------------------------
    def motion_eligible(self, camera):
        """None when an automatic Standby promotion is allowed, else a reason."""
        if self.dashboard_live != "on":
            return "mode_off"
        if self.sentinel.suspended(camera):
            return "health_hold"
        live = self.hass.states.get(camera)
        if live is None or live.state in ("unavailable", "unknown"):
            return "unavailable"
        if (getattr(live, "attributes", None) or {}).get("online") is False:
            return "offline"
        return None

    def start_promotion_test(self, key):
        """Administrator/system service only. No real motion bus event is fired."""
        from datetime import datetime, timezone
        if self.stopping or self.veritas is None or self.veritas.ledger is None:
            raise ValueError("Background ledger not ready")
        if self.dashboard_live != "on" or self.streaming != "battery":
            raise ValueError("Test requires Blink Standby mode")
        now = time.time()
        front = self.hass.states.get("binary_sensor.front_of_house_front_door_motion")
        heru = self.hass.states.get("sensor.horus_nanit_motion_event")
        nursery = self.hass.states.get("binary_sensor.herus_room_herus_nanit_motion")
        attrs = getattr(heru, "attributes", {}) or {}
        latest = standby._epoch(attrs.get("published_at")) or standby._epoch(attrs.get("received_at"))
        real_active = bool(self.motion.active or getattr(front, "state", None) == "on" or
                           getattr(nursery, "state", None) == "on" or
                           (latest is not None and -5 <= now - latest <= 30))
        e = self.promotion_trial.begin(key, now, self.motion_eligible, real_active)
        stamp = datetime.fromtimestamp(now, timezone.utc).isoformat()
        self.veritas.ingest_blink({"key": key, "event_id": e["event_id"], "source": "blink_live_events",
                                   "received_at": stamp, "occurred_at": stamp, "synthetic": True},
                                  "accepted", "manual_promotion_test", now)
        self.publish_motion()
        return self.promotion_trial.status()

    def cancel_promotion_test(self, reason="cancelled"):
        if self.promotion_trial.finish(time.time(), reason):
            self.publish_motion()
        return self.promotion_trial.status()

    def confirm_promotion_test(self, event_id):
        if self.promotion_trial.confirm(event_id, time.time()):
            self.publish_motion()

    @_callback
    def on_motion(self, event):
        if self.stopping:
            return
        now = time.time()
        before = set(self.motion.active)
        outcome = self.motion.observe(getattr(event, "data", None), now, self.motion_eligible)
        key = (getattr(event, "data", None) or {}).get("key")
        changed = set(self.motion.active) != before or outcome == "extended"
        if outcome in ("accepted", "extended") and self.promotion_trial.finish(now, "preempted_real_blink"):
            changed = True
        if outcome == "accepted":
            self.slog(standby.KEYS.get(key), "blink_motion", "standby_promotion", outcome, evidence={"key": key})
        elif outcome != "extended" and self.motion.counts[outcome] in (1, 10, 100, 1000, 10000):
            # Aggregated (ineligible while Off, duplicates, stale, quiet period): one line at
            # 1, 10, 100... occurrences, never one per event.
            self.slog(None, "blink_motion", "ignored", outcome, evidence={"count": self.motion.counts[outcome]})
            changed = True
        if changed:
            # Ignored notifications that change nothing do not rewrite the shared sensor.
            self.publish_motion()
        if self.veritas is not None:
            # VERITAS stages 2-3 (receipt and HORUS decision with its exact reason); queued to the
            # ledger worker after the decision, so promotion is never delayed.
            data = getattr(event, "data", None)
            reason = None
            if outcome == "ineligible":
                reason = self.motion_eligible(standby.KEYS.get(key)) if key in standby.KEYS else "unknown_camera"
            elif outcome not in ("accepted", "extended"):
                reason = outcome
            fired = getattr(getattr(event, "time_fired", None), "timestamp", None)
            try:
                self.veritas.ingest_blink(data, outcome, reason, fired() if callable(fired) else None)
            except Exception:
                pass

    def motion_expire(self, now=None):
        now = time.time() if now is None else now
        cleared = self.motion.expire(now)
        for key in cleared:
            self.slog(standby.KEYS.get(key), "blink_motion", "standby_release", "cleared_inactivity")
        test_cleared = self.promotion_trial.expire(now)
        if cleared or test_cleared:
            self.publish_motion()
        return cleared

    def motion_revalidate(self, now=None):
        now = time.time() if now is None else now
        cleared = self.motion.revalidate(now, self.motion_eligible)
        for key in cleared:
            self.slog(standby.KEYS.get(key), "blink_motion", "standby_release", "lost_eligibility")
        trial = self.promotion_trial.active
        test_cleared = bool(trial and self.motion_eligible(trial["entity"]) and
                            self.promotion_trial.finish(now, "lost_eligibility"))
        if cleared or test_cleared:
            self.publish_motion()
        return cleared

    def schedule_motion_expiry(self):
        deadlines = [d for d in (self.motion.next_deadline(), self.promotion_trial.deadline()) if d is not None]
        deadline = min(deadlines) if deadlines else None
        if deadline == self.motion_deadline:
            return
        if self.motion_task is not None and not self.motion_task.done():
            self.motion_task.cancel()
        self.motion_task, self.motion_deadline = None, deadline
        if deadline is None or self.stopping:
            return
        async def later():
            await asyncio.sleep(max(0.0, deadline - time.time()) + 0.05)
            self.motion_deadline = None
            self.motion_expire()
        try:
            self.motion_task = self.spawn(later())
        except Exception:
            self.error("motion expiry timer unavailable; 5-minute reconcile clears episodes")

    def publish_motion(self):
        setter = getattr(self.hass.states, "async_set", None)
        if callable(setter):
            now = time.time()
            snap = self.motion.snapshot(now)
            trial = self.promotion_trial.active
            if trial and not snap["cameras"] and not self.motion_eligible(trial["entity"]):
                snap["cameras"][trial["key"]] = dict(trial)
            snap["promotion_test"] = self.promotion_trial.status()
            setter(MOTION_SENSOR, "active" if snap["cameras"] else "idle", {
                "friendly_name": "HORUS Blink Motion", "icon": "mdi:motion-sensor",
                "source": DOMAIN, "component_version": VERSION,
                "mode": "off" if self.dashboard_live != "on" else "standby" if self.streaming == "battery" else "on",
                "updated_at": round(now, 3), **snap})
        self.schedule_motion_expiry()

    def publish_health(self):
        setter = getattr(self.hass.states, "async_set", None)
        if not callable(setter):
            return
        now = time.time()
        cams = {c: self.sentinel.attributes(c, now) for c in PLAYBACK_BLINK}
        suspended = sorted(c for c, a in cams.items() if a["suspend_playback"])
        degraded = sorted(c for c, a in cams.items() if a["state"] in sentinel.DEGRADED)
        state = "attention" if suspended else "degraded" if degraded else "ok"
        setter(HEALTH_SENSOR, state, {
            "friendly_name": "HORUS Blink Camera Health", "icon": "mdi:shield-check",
            "component_version": VERSION, "cameras": cams, "suspended": suspended, "degraded": degraded,
            "reload_budget": self.sentinel.budget(now),
            "api_throttled_until": self.sentinel.throttled_until if self.sentinel.throttled_until > now else None,
            "network_hold_until": self.sentinel.network_until if self.sentinel.network_until > now else None,
            "api_error_counts": dict(self.sentinel.api_errors),
            "suppressed_duplicate_logs": self.suppressed_snapshot(),
            "reload_in_progress": self.reload_in_progress, "updated_at": round(now, 3)})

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
        # Passive availability check: re-read HA state only; never wakes a camera.
        self.expire_verification()
        for camera in PLAYBACK_BLINK:
            self.sentinel_observe(camera)
        self.publish_health()
        self.motion_expire()
        self.motion_revalidate()
        self.spawn(self.battery_evaluate())

    def rediscover(self):
        try:
            device_registry, event = _helpers()
            ents = entity_registry.async_get(self.hass).entities.values()
            snap = [{"entity_id": e.entity_id, "domain": e.entity_id.split(".", 1)[0], "platform": e.platform,
                     "device_id": e.device_id,
                     "device_class": e.device_class or getattr(e, "original_device_class", None)} for e in ents]
            # Public per-device lookup only. Iterating DeviceRegistry.devices as a
            # mapping is deprecated since HA 2026.9 and removed in 2027.9.
            dreg = device_registry.async_get(self.hass)
            devices = {}
            for device_id in {e["device_id"] for e in snap if e["device_id"]}:
                device = dreg.async_get(device_id)
                if device is not None:
                    devices[device_id] = {"identifiers": list(device.identifiers)}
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
            if self.sentinel_observe(camera) is not None:
                self.publish_health()
            if self.motion.active:
                self.motion_revalidate()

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

    def playback_health_attrs(self, now):
        rep = self.playback_health_report
        ts = self.playback_health_times
        base = {"health_last_observation_at": ts["observation"], "health_last_advancing_frame_at": ts["advancing"],
                "health_last_all_verified_at": ts["all_verified"]}
        if rep is None:
            return {"health_status": "awaiting_report", "health_fresh": False, "health_report_at": None, "health_age_s": None, **base}
        age = max(0.0, now - rep["at"])
        fresh = age <= PLAYBACK_HEALTH_TTL
        return {"health_status": rep["status"] if fresh else "stale", "health_fresh": fresh,
                "health_report_at": rep["at"], "health_observed_at": rep["observed_at"], "health_age_s": round(age, 1),
                "health_mode": rep["mode"], "health_visible": rep["visible"], "health_client": rep["client"],
                "expected": rep["expected"], "verified_live": rep["verified_live"] if fresh else None,
                "camera_health": rep["cameras"], "ignored_cameras": rep["ignored_cameras"],
                **{k: v for k, v in rep["by"].items() if k != "live"}, **base}

    async def playback_health_client(self, user_id, client):
        """Only an approved VERITAS client of kind kiosk, belonging to the calling (active) user,
        reporting from the page session that is currently sending its VERITAS telemetry, may write
        kiosk playback health. Returns (verdict, client_id). Read-only: never creates rows."""
        cid = client.get("id") if isinstance(client, dict) else None
        session = client.get("session") if isinstance(client, dict) else None
        if not user_id or not isinstance(cid, str) or not cid.startswith("kiosk-"):
            return "unauthorized", None
        v = self.veritas
        if v is None or v.ledger is None:
            return "ledger_unavailable", None
        status = await v.run(lambda: v.ledger.client_status(cid, user_id))
        if status != "authorized":
            return "unauthorized", cid
        if not await v.run(lambda: v.ledger.client_session_live(cid, session)):
            return "unauthorized", cid          # another page/tab of the same account cannot speak for the kiosk
        return "authorized", cid

    def playback_health(self, data, now=None):
        """STABILIZATION A2 (review R2): record one kiosk observation of the *complete* managed
        camera set. Observability only: never requests recovery and never touches recovery
        bookkeeping (dot_last_* / SENTINEL); it keeps its own timestamps.

        A camera counts toward verified_live only if the client reports it live *and* both a
        first frame and advancing frames on a visible dashboard; anything else claiming live
        is recorded as 'unverified'. Cameras the client omitted are recorded as 'unknown'."""
        now = time.time() if now is None else now
        if not isinstance(data, dict) or data.get("version") != 1:
            raise ValueError("Unsupported playback health report")
        cams = data.get("cameras")
        if not isinstance(cams, dict) or not cams or len(cams) > PLAYBACK_HEALTH_MAX_ENTRIES:
            raise ValueError("Invalid fixed surveillance camera set")
        # Cameras outside the managed set (e.g. a nursery tile) are ignored and counted, never
        # stored and never a reason to drop the whole report (review R2).
        ignored = [c for c in cams if c not in PLAYBACK_CAMERAS]
        cams = {c: o for c, o in cams.items() if c in PLAYBACK_CAMERAS}
        if not cams:
            raise ValueError("No managed camera in report")
        observed = data.get("observed_at")
        observed = observed / 1000.0 if isinstance(observed, (int, float)) and observed > 1e12 else observed
        if not isinstance(observed, (int, float)) or isinstance(observed, bool) or not math.isfinite(observed):
            raise ValueError("Observation time required")     # NaN/inf would defeat every comparison below
        # Review R2: a skewed clock is rejected, not trusted at receipt time, so an old or replayed
        # payload can never bypass the 30 s freshness rule. (Kiosk clocks are NTP-synced.)
        if abs(now - observed) > PLAYBACK_HEALTH_CLOCK_SKEW_S:
            raise ValueError("Observation clock skew")
        if now - observed > PLAYBACK_HEALTH_MAX_AGE_S:
            raise ValueError("Stale observation")
        visible = data.get("visible") is True
        clean = {}
        for entity in sorted(PLAYBACK_CAMERAS):
            obs = cams.get(entity)
            if obs is None:
                clean[entity] = {"state": "unknown", "first_frame": False, "advancing": False, "reason": "not_reported"}
                continue
            if not isinstance(obs, dict) or obs.get("state") not in PLAYBACK_HEALTH_STATES or obs.get("state") == "unverified":
                raise ValueError("Invalid camera observation")
            first, adv = obs.get("first_frame") is True, obs.get("advancing") is True
            reason = obs.get("reason")
            reason = str(reason)[:40] if isinstance(reason, str) else None
            state = obs["state"]
            if state == "live" and not (first and adv and visible):
                state, reason = "unverified", ("dashboard_hidden" if not visible else
                                               "no_first_frame" if not first else "frames_not_advancing")
            clean[entity] = {"state": state, "first_frame": first, "advancing": adv and state == "live", "reason": reason}
        by = {s: sorted(e for e, c in clean.items() if c["state"] == s) for s in PLAYBACK_HEALTH_STATES}
        live, expected = len(by["live"]), len(PLAYBACK_CAMERAS)
        if not visible:
            status = "client_hidden"
        elif live == expected:
            status = "all_live"
        elif live:
            status = "partial"
        elif len(by["unknown"]) == expected:
            status = "unknown"
        elif all(c["state"] in ("sleeping", "not_requested") for c in clean.values()):
            status = "idle"
        else:
            status = "none_live"
        ts = self.playback_health_times
        ts["observation"] = now
        if live:
            ts["advancing"] = now
        if status == "all_live":
            ts["all_verified"] = now
        mode = data.get("mode")
        client = data.get("client") if isinstance(data.get("client"), str) else None
        self.playback_health_report = {"at": now, "observed_at": observed, "cameras": clean, "by": by, "status": status,
                                       "ignored_cameras": len(ignored),
                                       "expected": expected, "verified_live": live, "client": client,
                                       "mode": mode if mode in ("on", "battery", "off") else None, "visible": visible}
        if self.playback_health_timer is not None:
            self.playback_health_timer.cancel()
        self.playback_health_timer = self.hass.loop.call_later(PLAYBACK_HEALTH_TTL + 1, self.publish_playback_health)
        self.publish_playback_health(now)
        return {"status": "recorded", "health_status": status, "verified_live": live, "expected": expected,
                "ignored_cameras": len(ignored)}

    def publish_playback_health(self, now=None):
        """Own sensor (review R2): the legacy recovery sensor PLAYBACK_SENSOR is untouched, so
        its state and attributes keep their 1.5.2 meaning for recovery and any consumer."""
        setter = getattr(self.hass.states, "async_set", None)
        if not callable(setter):
            return
        attrs = {"friendly_name": "HORUS Kiosk Playback Health", "icon": "mdi:monitor-eye",
                 **self.playback_health_attrs(time.time() if now is None else now)}
        setter(PLAYBACK_HEALTH_SENSOR, attrs["health_status"], attrs)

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
            wall = time.time()
            if self.streaming != "continuous":
                # Battery-conscious streaming: idle tiles are stills by design, so a nine-feed
                # report proves nothing and must never drive recovery or verification.
                self.playback_since = self.playback_last = None
                self.expire_verification(wall)
                return {"status": "battery_conscious"}
            self.last_report_wall = wall
            # SENTINEL: fresh advancing frames are the only proof of recovery.
            changed = False
            for camera in PLAYBACK_BLINK:
                if camera not in raw_failed:
                    changed |= self.sentinel.verified_playback(camera, wall)
                elif not self.sentinel.suspended(camera):
                    changed |= self.sentinel.playback_missing(camera, wall)
            if changed:
                self.mark_sentinel()
            self.expire_verification(wall)
            for camera in PLAYBACK_BLINK:
                self.sentinel_observe(camera, wall)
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
            self.publish_health()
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
            # SENTINEL: a suspended, throttled, cooling-down or circuit-broken camera can
            # never initiate the shared reload that interrupts every other Blink feed,
            # and the global automatic-reload budget is enforced here.
            failed = [c for c in failed if self.sentinel_allows(c, wall)]
            if not failed:
                return {"status": "sentinel_hold"}
            # SENTINEL targeted recovery first: release only the failing cameras' HA
            # stream workers and let clients recreate only those players. Healthy
            # feeds are untouched. Escalate to the shared integration reload only
            # when verified advancing frames still do not arrive.
            # Targeted attempts are tracked per camera: a second camera failing later
            # still gets its own targeted attempt before any shared reload.
            fresh = [c for c in failed if self.sentinel.cam(c).targeted_at is None
                     or wall - self.sentinel.cam(c).targeted_at > TARGETED_RESET]
            if fresh:
                self.sentinel.targeted_started(fresh, wall)
                self.mark_sentinel()
                for c in fresh:
                    self.spawn(self.release_sessions(c, "targeted_recovery"))
                self.slog(fresh[0], "playback_report", "targeted_restart", "started",
                          attempt=self.sentinel.cam(fresh[0]).targeted_count,
                          verification="pending_advancing_frames", evidence={"failed": ",".join(fresh)})
                self.record("playback", "targeted_restart", fresh, "started")
                self.playback_since = self.playback_last = None
                return {"status": "refresh_blink_players"}
            if any(wall - self.sentinel.cam(c).targeted_at < TARGETED_VERIFY for c in failed):
                return {"status": "verifying_targeted"}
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
            self.sentinel.reload_started(failed, time.time(), "playback", verifiable=self.reporter_active())
            self.mark_sentinel()
            self.slog(camera, "playback_report", "shared_reload", "started", attempt=self.sentinel.cam(camera).breaker.failures + 1,
                      verification="pending_advancing_frames", evidence={"failed": ",".join(failed)}, level=logging.WARNING)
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
                if not self.sentinel.budget(time.time())["allowed"] or time.time() < self.sentinel.throttled_until:
                    _LOG.info("Battery reload deferred by SENTINEL reload budget or vendor throttle")
                    await self.save_checkpoint(None)
                    return
                self.sentinel.reload_started(valid, time.time(), "battery", verifiable=self.reporter_active())
                self.mark_sentinel()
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
            "sentinel": {
                "cameras": {c: self.sentinel.attributes(c, now) for c in PLAYBACK_BLINK},
                "reload_budget": self.sentinel.budget(now),
                "api_throttled": now < self.sentinel.throttled_until,
                "api_error_counts": dict(self.sentinel.api_errors),
                "suppressed_duplicate_logs": dict(self.suppressed_logs),
                "recent_decisions": self.sentinel.history[-10:],
            },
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
        if self.veritas is not None:
            try:
                await self.veritas.stop()
            except Exception:
                pass
        if self.dot_report_timer is not None:
            self.dot_report_timer.cancel()
            self.dot_report_timer = None
        if self.playback_health_timer is not None:     # never publishes after shutdown
            self.playback_health_timer.cancel()
            self.playback_health_timer = None
        STREAM_LOG.removeHandler(self.handler)
        for name in API_LOGGERS:
            logging.getLogger(name).removeHandler(self.api_handler)
        for camera, item in self.filters.items():
            logging.getLogger(PREFIX + camera).removeFilter(item)
        self.filters = {}
        if self.sentinel_dirty:
            try:
                await self.save_sentinel()
            except Exception:
                pass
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
        self.sentinel.stream_error(camera, "stream_worker_error", time.time())
        self.mark_sentinel()
        if not self.eligible_entry(camera):
            # A reload/offline transition is not verified recovery.
            return
        self.sentinel_observe(camera)
        if not self.sentinel_allows(camera):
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
                if not entry or not self.sentinel_allows(camera):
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
                self.sentinel.reload_started([camera], time.time(), "stream", verifiable=self.reporter_active())
                self.mark_sentinel()
                self.slog(camera, "stream_worker_errors", "shared_reload", "started", verification="pending_advancing_frames",
                          level=logging.WARNING)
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
                self.slog(camera, source, "shared_reload_returned",
                          "entry_loaded_playback_unverified" if loaded else "entry_not_loaded",
                          verification="pending_advancing_frames" if loaded else "not_possible",
                          level=logging.INFO if loaded else logging.WARNING)
                self.publish_health()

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

    async def playback_health(call):
        # Bound to an *enrolled kiosk* VERITAS client of the calling user (review R2): a signed-in
        # user alone cannot overwrite the canonical kiosk state. Observation only.
        from homeassistant.exceptions import HomeAssistantError, Unauthorized
        uid = call.context.user_id
        user = await hass.auth.async_get_user(uid) if uid else None
        active = user is not None and getattr(user, "is_active", True) is not False
        verdict, cid = await watcher.playback_health_client(uid if active else None, call.data.get("client"))
        if verdict == "ledger_unavailable":
            raise HomeAssistantError("HORUS VERITAS ledger is not running")
        if verdict != "authorized":
            raise Unauthorized()
        try:
            return watcher.playback_health({**dict(call.data), "client": cid})
        except ValueError as exc:
            raise HomeAssistantError(str(exc)) from exc

    async def reset_camera_health(call):
        user = await hass.auth.async_get_user(call.context.user_id) if call.context.user_id else None
        if user is None or not user.is_admin:
            raise ValueError("Administrator required")
        cameras = call.data.get("cameras")
        if cameras is not None and (not isinstance(cameras, list) or any(c not in PLAYBACK_BLINK for c in cameras)):
            raise ValueError("cameras must be a list of managed Blink Live View cameras")
        return await watcher.reset_camera_health(cameras)

    async def camera_health(call):
        return {"version": VERSION, **{k: v for k, v in watcher.diagnostics()["sentinel"].items()}}

    try:
        hass.services.async_register(DOMAIN, "set_mode", set_mode)
        hass.services.async_register(DOMAIN, "import_battery_ledger", import_ledger)
    except Exception:
        watcher.error("service registration failed")
    try:
        from homeassistant.core import SupportsResponse
        hass.services.async_register(DOMAIN, "playback_report", playback_report, supports_response=SupportsResponse.ONLY)
        hass.services.async_register(DOMAIN, "playback_health", playback_health, supports_response=SupportsResponse.OPTIONAL)
        hass.services.async_register(DOMAIN, "set_dashboard_live", set_dashboard_live, supports_response=SupportsResponse.ONLY)
        hass.services.async_register(DOMAIN, "manual_refresh", manual_refresh, supports_response=SupportsResponse.ONLY)
        hass.services.async_register(DOMAIN, "reset_camera_health", reset_camera_health, supports_response=SupportsResponse.ONLY)
        hass.services.async_register(DOMAIN, "camera_health", camera_health, supports_response=SupportsResponse.ONLY)
    except Exception:
        watcher.error("playback recovery service registration failed")
