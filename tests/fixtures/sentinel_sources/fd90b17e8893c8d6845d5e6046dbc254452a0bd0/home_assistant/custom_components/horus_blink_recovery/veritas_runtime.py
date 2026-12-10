"""PROJECT VERITAS runtime inside horus_blink_recovery (Home Assistant wiring).

All ledger work runs on ONE dedicated worker thread; the HA event loop only schedules
it (fire-and-forget for ingestion), so recording never delays motion promotion and
makes no stream requests. Sensors are small (recorder-safe); full data is served by
the read-only horus_background.* actions.
"""
import asyncio
import concurrent.futures
import hashlib
import logging
import time

from . import veritas as V
from . import veritas_sources as S

LOG = logging.getLogger(__name__)
ACTIVITY = "sensor.horus_background_activity"
RECONCILIATION = "sensor.horus_background_reconciliation"
DISPLAY_HEALTH = "sensor.horus_background_display_health"
NANIT_EVENT = "sensor.horus_nanit_motion_event"
REOLINK_MOTION = "binary_sensor.front_of_house_front_door_motion"
REOLINK_CAMERA = "camera.front_of_house_front_door_fluent"
BLINK_ALARM = "alarm_control_panel.blink_home"
MODE_SENSOR = "sensor.horus_blink_dashboard_live_mode"
RECONCILE_EVERY_S = 3600
# Leave enough time for display telemetry and source matching to arrive.
RECONCILE_SETTLE_S = max(V.MATCH_S, V.BLINK_DISPLAY_GRACE_S, V.DISPLAY_GRACE_S, V.RESTORE_GRACE_S) + 60
PUBLISH_EVERY_S = 300
MAX_REPORT_RECORDS = 40


def iso(t):
    from datetime import datetime, timezone
    return None if t is None else datetime.fromtimestamp(t, timezone.utc).isoformat()


class Veritas:
    def __init__(self, hass, watcher, path):
        self.hass, self.watcher, self.path = hass, watcher, path
        self.pool = concurrent.futures.ThreadPoolExecutor(max_workers=1, thread_name_prefix="horus_veritas")
        self.ledger = None
        self.unsubs = []
        self.last_result = None
        self.blink_backoff_until = 0.0
        self.write_errors = 0
        self.dropped_reports = 0
        self.reconciling = False
        self.publish_handle = None
        self.reolink_on_since = None

    # ------------------------------------------------------------------ plumbing
    async def run(self, fn, *args, **kwargs):
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(self.pool, lambda: fn(*args, **kwargs))

    def submit(self, fn, *args, **kwargs):
        """Fire-and-forget from a callback on the loop. Errors are counted, never raised."""
        if self.ledger is None:
            return
        def job():
            try:
                fn(*args, **kwargs)
            except Exception:
                self.write_errors += 1
                if self.write_errors in (1, 10, 100, 1000):
                    LOG.warning("HORUS_VERITAS ledger write failed (%s total)", self.write_errors, exc_info=True)
        try:
            self.pool.submit(job)
        except RuntimeError:
            pass
        self.schedule_publish()

    async def start(self):
        try:
            self.ledger = await self.run(V.Ledger, self.path)
            await self.run(self.ledger.purge)
        except Exception:
            LOG.exception("HORUS_VERITAS ledger unavailable; background activity is not recorded")
            self.ledger = None
            self.publish_unavailable("ledger_unavailable")
            return
        from homeassistant.helpers.event import async_track_state_change_event, async_track_time_interval
        from datetime import timedelta
        self.unsubs.append(async_track_state_change_event(self.hass, [NANIT_EVENT], self.on_nanit))
        self.unsubs.append(async_track_state_change_event(self.hass, [REOLINK_MOTION], self.on_reolink))
        self.unsubs.append(async_track_state_change_event(self.hass, [BLINK_ALARM, MODE_SENSOR], self.on_context))
        self.unsubs.append(async_track_time_interval(self.hass, self.on_hourly, timedelta(seconds=RECONCILE_EVERY_S)))
        for name in (BLINK_ALARM, MODE_SENSOR):
            state = self.hass.states.get(name)
            if state is not None:
                self.submit(self.ledger.record_context, name, state.state)
        await self.publish()

    async def stop(self):
        for u in self.unsubs:
            try:
                u()
            except Exception:
                pass
        self.unsubs = []
        if self.ledger is not None:
            ledger, self.ledger = self.ledger, None
            await asyncio.get_running_loop().run_in_executor(self.pool, ledger.close)
        self.pool.shutdown(wait=False)

    # ------------------------------------------------------------------ stage 2/3 ingestion
    def ingest_blink(self, data, outcome, reason, fired_at=None):
        """Called synchronously from Watcher.on_motion after the motion tracker decided."""
        if not isinstance(data, dict) or self.ledger is None:
            return
        event_id = data.get("event_id")
        if not isinstance(event_id, str) or len(event_id) != 64:
            self.submit(self.ledger.record_context, "blink_invalid_event", outcome)
            return
        key = data.get("key")
        from .motion import KEYS
        now = time.time()
        self.submit(self.ledger.record_event, event_id, source="blink", camera_key=key, entity=KEYS.get(key),
                    camera_name=key, source_at=(None if data.get("signal_kind") == "description_fallback" or data.get("timestamp_kind") == "provider_sent" else S._epoch(data.get("occurred_at"))),
                    ha_received_at=fired_at or now, notified_at=S._epoch(data.get("received_at")), horus_at=now,
                    horus_outcome="duplicate" if outcome == "duplicate" else outcome, horus_reason=reason,
                    synthetic=bool(data.get("synthetic")))

    def on_nanit(self, event):
        new = event.data.get("new_state")
        attrs = getattr(new, "attributes", {}) or {}
        event_id = attrs.get("event_id")
        if not isinstance(event_id, str) or not event_id:
            return
        cancel = getattr(self.watcher, "cancel_promotion_test", None)
        if callable(cancel):
            cancel("preempted_heru")
        detected = S._epoch(attrs.get("detected_at"))
        received = S._epoch(attrs.get("received_at"))
        published = S._epoch(attrs.get("published_at"))
        # HORUS stage for Heru: REFLEX published it; promotion eligibility is decided per client.
        self.submit(self.ledger.record_event, event_id, source="heru", camera_key="heru", entity=NANIT_EVENT,
                    camera_name="Heru (Nanit)", source_at=detected, ha_received_at=received or time.time(),
                    horus_at=published or time.time(), horus_outcome="accepted", horus_reason="reflex_published",
                    synthetic=attrs.get("synthetic") is True)

    def on_reolink(self, event):
        new, old = event.data.get("new_state"), event.data.get("old_state")
        if new is None or new.state != "on" or (old is not None and old.state == "on"):
            return
        cancel = getattr(self.watcher, "cancel_promotion_test", None)
        if callable(cancel):
            cancel("preempted_reolink")
        changed = new.last_changed.isoformat() if hasattr(new.last_changed, "isoformat") else str(new.last_changed)
        event_id = "reolink:" + changed
        self.submit(self.ledger.record_event, event_id, source="reolink", camera_key="front", entity=REOLINK_CAMERA,
                    camera_name="Reolink front", ha_received_at=time.time(), horus_at=time.time(), horus_outcome="accepted",
                    horus_reason="default_background_source")

    def on_context(self, event):
        new = event.data.get("new_state")
        if new is not None:
            self.submit(self.ledger.record_context, event.data.get("entity_id"), new.state)

    # ------------------------------------------------------------------ stage 4 client reports
    def report(self, data, user_present=True):
        """Validate one batched client report (heartbeat + display episodes)."""
        if self.ledger is None:
            raise ValueError("VERITAS ledger unavailable")
        client = data.get("client") if isinstance(data, dict) else None
        if not isinstance(client, dict) or not isinstance(client.get("id"), str) or not 4 <= len(client["id"]) <= 64:
            raise ValueError("client.id required")
        records = data.get("records") or []
        if not isinstance(records, list):
            raise ValueError("records must be a list")
        if len(records) > MAX_REPORT_RECORDS:
            self.dropped_reports += len(records) - MAX_REPORT_RECORDS
            records = records[:MAX_REPORT_RECORDS]
        synthetic = data.get("synthetic") is True
        def job():
            cid = self.ledger.record_client(client)
            kind = client.get("kind") if client.get("kind") in V.CLIENT_KINDS else "other"
            stored = 0
            for rec in records:
                if isinstance(rec, dict):
                    try:
                        self.ledger.record_display(cid, client.get("session"), kind, rec, synthetic=synthetic)
                        stored += 1
                    except ValueError:
                        self.dropped_reports += 1
            return stored
        return job

    # ------------------------------------------------------------------ sources
    def _blink_session(self):
        try:
            entries = [e for e in self.hass.config_entries.async_entries("blink") if getattr(e, "state", None) is not None]
        except Exception:
            entries = []
        for entry in entries:
            coordinator = getattr(entry, "runtime_data", None)
            api = getattr(coordinator, "api", None)
            if api is not None and getattr(api, "account_id", None):
                return api
        return None

    # Containers the HACS Nanit integration has used for per-camera/per-baby data. 1.14.x keeps
    # NanitData(cameras={uid: CameraData(cloud_coordinator=...)}) as entry.runtime_data; older
    # layouts used a dict or a `babies` map. Read-only: VERITAS never calls the coordinator.
    _NANIT_CONTAINERS = ("cameras", "babies")

    def _nanit_coordinators(self):
        """Return (coordinators, discovery). discovery is 'found', 'not_loaded' (no loaded Nanit
        entry), 'no_cloud_coordinator' (loaded, layout not recognised) or 'lookup_error'.
        Returned by value: overlapping fetch_sources runs never share discovery state."""
        try:
            entries = self.hass.config_entries.async_entries("nanit")
        except Exception as exc:
            LOG.debug("VERITAS Nanit entry lookup failed: %s", type(exc).__name__)
            return [], "lookup_error"
        found, loaded, layouts = [], False, set()
        for entry in entries:
            # Only a LOADED entry counts: a failed / setup-retry / unloaded entry can keep stale
            # runtime_data whose frozen coordinator still says last_update_success=True.
            state = getattr(entry, "state", None)
            if str(getattr(state, "value", state)) != "loaded":
                continue
            data = getattr(entry, "runtime_data", None)
            if data is None or type(data).__name__ == "UndefinedType":
                continue
            loaded = True
            layouts.add(type(data).__name__)
            pool = list(data.values()) if isinstance(data, dict) else [data]
            for item in pool:
                candidates = [item]
                for name in self._NANIT_CONTAINERS:
                    sub = getattr(item, name, None)
                    if isinstance(sub, dict):
                        candidates.extend(sub.values())
                for cand in candidates:
                    c = getattr(cand, "cloud_coordinator", None)
                    if c is not None and all(c is not f for f in found):
                        found.append(c)
        if found:
            return found, "found"
        if loaded:
            LOG.debug("VERITAS Nanit runtime_data layout not recognised: %s", sorted(layouts))
            return [], "no_cloud_coordinator"
        return [], "not_loaded"

    def _reolink_api(self):
        try:
            entries = self.hass.config_entries.async_entries("reolink")
        except Exception:
            return None, None
        for entry in entries:
            host = getattr(getattr(entry, "runtime_data", None), "host", None)
            api = getattr(host, "api", None)
            if api is None:
                continue
            if getattr(api, "is_nvr", False) and getattr(api, "num_channels", 1) != 1:
                continue   # multi-channel NVR: channel mapping would be a guess; reported unavailable
            return api, 0
        return None, None

    async def fetch_sources(self, start, end):
        now = time.time()
        watermark = float(await self.run(self.ledger.meta, "blink_watermark") or 0) or (start - S.OVERLAP_S)
        since = min(start, watermark) - S.OVERLAP_S
        throttled = max(self.blink_backoff_until, getattr(getattr(self.watcher, "sentinel", None), "throttled_until", 0) or 0)
        try:
            from blinkpy.api import request_videos
        except Exception:
            request_videos = None
        blink = await S.fetch_blink(self._blink_session(), request_videos, since, now, throttled)
        if blink["status"] == "rate_limited":
            self.blink_backoff_until = now + S.RATE_LIMIT_BACKOFF_S
        if blink["status"] == "ok" and start < now - S.MAX_LOOKBACK_S:
            blink = S.result("partial", "Requested window exceeds Blink history lookback", blink["events"])
        if blink["status"] == "ok":
            await self.run(self.ledger.meta, "blink_watermark", blink["covered_until"])
        coordinators, discovery = self._nanit_coordinators()
        heru = S.fetch_nanit_all(coordinators, discovery, start, end)
        api, channel = self._reolink_api()
        try:
            from homeassistant.util import dt as dt_util
            tz = dt_util.get_default_time_zone()
        except Exception:
            from datetime import timezone
            tz = timezone.utc
        reolink = await S.fetch_reolink(api, channel, start, end, tz)
        return {"blink": blink, "heru": heru, "reolink": reolink}

    async def reconcile(self, trigger="manual", start=None, end=None, sources=None):
        if self.ledger is None:
            raise ValueError("VERITAS ledger unavailable")
        if self.reconciling:
            raise ValueError("A reconciliation is already running")
        self.reconciling = True
        try:
            end = time.time() if end is None else float(end)
            start = end - RECONCILE_EVERY_S if start is None else float(start)
            if not 0 < end - start <= 31 * 86400:
                raise ValueError("window must be positive and at most 31 days")
            sources = sources if sources is not None else await self.fetch_sources(start, end)
            res = await self.run(V.reconcile, self.ledger, start, end, sources, None, trigger)
            await self.run(self.ledger.purge)
            self.last_result = res
            news = res["incident_transitions"]["new"]
            level = logging.WARNING if res["counts"]["findings"].get("red") else logging.INFO
            LOG.log(level, "HORUS_VERITAS reconciliation %s status=%s events=%s displayed=%s failed=%s red=%s amber=%s new_incidents=%s",
                    trigger, res["status"], res["counts"]["events"], res["counts"]["displayed"], res["counts"]["failed"],
                    res["counts"]["findings"].get("red"), res["counts"]["findings"].get("amber"), len(news))
            await self.publish()
            return res
        finally:
            self.reconciling = False

    async def on_hourly(self, _now=None):
        try:
            end = time.time() - RECONCILE_SETTLE_S
            # Consecutive settled windows cover the tail of the previous wall-clock hour.
            await self.reconcile("hourly", end - RECONCILE_EVERY_S, end)
        except Exception:
            LOG.warning("HORUS_VERITAS hourly reconciliation failed", exc_info=True)

    # ------------------------------------------------------------------ sensors
    def schedule_publish(self):
        if self.publish_handle is not None:
            return
        try:
            loop = self.hass.loop
        except AttributeError:
            return
        def fire():
            self.publish_handle = None
            self.hass.async_create_task(self.publish())
        self.publish_handle = loop.call_later(PUBLISH_EVERY_S, fire)

    def publish_unavailable(self, reason):
        for entity in (ACTIVITY, RECONCILIATION, DISPLAY_HEALTH):
            self.hass.states.async_set(entity, "unavailable", {"source": "horus_veritas", "reason": reason})

    async def publish(self):
        if self.ledger is None:
            return
        now = time.time()
        hour = await self.run(self.ledger.summary, now - 3600, now)
        day = await self.run(self.ledger.summary, now - 86400, now)
        run = await self.run(self.ledger.last_run)
        incidents = await self.run(self.ledger.incidents)
        clients = hour["clients"]
        self.hass.states.async_set(ACTIVITY, hour["promotions_confirmed"], {
            "friendly_name": "HORUS background activity", "icon": "mdi:television-play", "source": "horus_veritas",
            "unit_of_measurement": "promotions/h", "window": "1h",
            "last_hour": {k: hour[k] for k in ("ha_received", "promotions_confirmed", "failed", "frozen", "suppressed",
                                               "missing_from_ha", "no_display_report", "gallery_transitions", "default_restorations",
                                               "real_events", "synthetic_events")},
            "last_24h": {k: day[k] for k in ("ha_received", "promotions_confirmed", "failed", "suppressed", "missing_from_ha")},
            "source_events_last_hour": hour["source_events"], "display_latency_24h": day["latency"]["all"],
            "ledger_write_errors": self.write_errors, "dropped_reports": self.dropped_reports, "updated_at": iso(now)})
        status = run["status"] if run else "never_run"
        age = now - run["finished"] if run and run.get("finished") else None
        self.hass.states.async_set(RECONCILIATION, status, {
            "friendly_name": "HORUS background reconciliation", "icon": "mdi:scale-balance", "source": "horus_veritas",
            "last_run_at": iso(run["finished"]) if run else None, "freshness_s": round(age) if age is not None else None,
            "stale": age is None or age > 2 * RECONCILE_EVERY_S,
            "window_start": iso(run["window_start"]) if run else None, "window_end": iso(run["window_end"]) if run else None,
            "coverage": {k: v.get("status") for k, v in (run or {}).get("coverage", {}).items()},
            "coverage_detail": {k: v.get("detail") for k, v in (run or {}).get("coverage", {}).items()},
            "findings": (run or {}).get("counts", {}).get("findings"),
            "incidents_new": sum(1 for i in incidents if i["status"] == "new"),
            "incidents_ongoing": sum(1 for i in incidents if i["status"] == "ongoing"),
            "incidents_recovered_24h": sum(1 for i in incidents if i["status"] == "recovered" and i["last_seen"] > now - 86400),
            "actionable": [{"fingerprint": i["fingerprint"], "kind": i["kind"], "status": i["status"], "severity": i["severity"],
                            "camera_key": i["camera_key"], "client_id": i["client_id"], "since": iso(i["first_seen"]),
                            "occurrences": i["occurrences"], "detail": (i["detail"] or "")[:140]}
                           for i in incidents if i["status"] in ("new", "ongoing")][:10],
            "updated_at": iso(now)})
        kiosks = [c for c in clients if c["kind"] == "kiosk"]
        if not clients:
            health = "no_telemetry"
        elif any(c["telemetry"] == "fresh" for c in kiosks) and day["failed"] == 0:
            health = "ok"
        elif any(c["telemetry"] == "fresh" for c in kiosks):
            health = "degraded"
        else:
            health = "no_kiosk_telemetry"
        self.hass.states.async_set(DISPLAY_HEALTH, health, {
            "friendly_name": "HORUS background display health", "icon": "mdi:monitor-eye", "source": "horus_veritas",
            "clients": clients[:12], "failed_24h": day["failed"], "frozen_24h": day["frozen"],
            "latency_24h": day["latency"], "updated_at": iso(now)})

    # ------------------------------------------------------------------ queries (read-only)
    @staticmethod
    def window(data, default_s=3600):
        now = time.time()
        end = S._epoch(data.get("end")) if data.get("end") is not None else now
        start = S._epoch(data.get("start")) if data.get("start") is not None else None
        if start is None:
            hours = data.get("hours")
            span = float(hours) * 3600 if isinstance(hours, (int, float)) and 0 < hours <= 744 else default_s
            start = end - span
        if end is None or start is None or not 0 < end - start <= 31 * 86400:
            raise ValueError("start/end must be ISO-8601 or epoch seconds, at most 31 days apart (or hours 0-744)")
        return start, end

    async def get_history(self, data):
        start, end = self.window(data)
        res = await self.run(self.ledger.history, start, end, camera=data.get("camera"), client=data.get("client"),
                             source=data.get("source"), synthetic=data.get("synthetic"), offset=data.get("offset") or 0,
                             limit=data.get("limit") or 100, include_backgrounds=data.get("include_backgrounds", True))
        return {"schema": "horus_veritas_history_v1", **res}

    async def get_summary(self, data):
        start, end = self.window(data)
        return {"schema": "horus_veritas_summary_v1",
                **await self.run(self.ledger.summary, start, end, data.get("camera"), data.get("client"))}

    async def get_reconciliation(self, data):
        run_id = data.get("run_id")
        detail = await self.run(self.ledger.run_detail, int(run_id) if isinstance(run_id, int) else None)
        if detail is None:
            return {"schema": "horus_veritas_reconciliation_v1", "status": "never_run"}
        findings = detail.get("findings") or []
        sev = data.get("severity")
        if sev:
            findings = [f for f in findings if f["severity"] == sev]
        offset, limit = max(0, int(data.get("offset") or 0)), max(1, min(int(data.get("limit") or 100), V.PAGE_MAX))
        detail["findings_total"] = len(findings)
        detail["findings"] = findings[offset:offset + limit]
        detail["next_offset"] = offset + limit if offset + limit < len(findings) else None
        return {"schema": "horus_veritas_reconciliation_v1", **detail}
