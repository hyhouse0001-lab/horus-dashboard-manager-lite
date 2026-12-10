"""PROJECT VERITAS independent source adapters (stage 1).

Each adapter returns a SourceResult dict:
    {"status": "ok" | "unavailable" | "error" | "rate_limited" | "deferred" | "not_configured",
     "detail": str, "events": [{"source_id", "camera_key", "camera_name", "at", "detail"}],
     "covered_until": epoch | None}

Independence: none of these reads a Home Assistant motion entity or event.
* Blink:   Blink's own cloud clip history (GET /api/v1/accounts/{id}/media/changed), via the
           Blink object Home Assistant's Blink integration already authenticates
           (config_entry.runtime_data.api). Metadata only: it never wakes, polls or streams a
           camera. HA's Blink coordinator already calls this endpoint every 5 minutes; VERITAS
           adds at most MAX_PAGES calls per hourly run and backs off after throttling.
* Heru:    the Nanit cloud event list held by the HACS Nanit cloud coordinator (Nanit's
           record, already fetched); VERITAS makes no Nanit request.
* Reolink: the camera's own recording index (reolink_aio Host.request_vod_files) on the
           wired local camera. Only present when the camera records to storage.
Pure functions here take already-obtained objects so they are testable without HA.
"""
import asyncio
import math
import time
from datetime import datetime, timezone

MAX_PAGES = 3
OVERLAP_S = 600.0          # re-read 10 min before the last watermark (late clips)
MAX_LOOKBACK_S = 26 * 3600.0
RATE_LIMIT_BACKOFF_S = 2 * 3600.0
MOTION_SOURCES = {"pir", "cv_motion", "cam2sm_motion", "motion", None, ""}
NOT_MOTION = {"liveview", "snapshot", "thumbnail", "live"}

# Blink device names -> HORUS camera keys (same names the receiver maps).
BLINK_NAMES = {
    "front door bell": "doorbell", "back door": "back", "side of house": "side", "driveway 1": "drivel",
    "driveway 2": "driver", "cellar doors": "cellar", "back of house": "backhouse", "front of house": "fronthouse",
}


def result(status, detail, events=(), covered_until=None):
    return {"status": status, "detail": detail, "events": list(events), "covered_until": covered_until}


def _epoch(value):
    if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value):
        return float(value) / (1000.0 if value > 1e12 else 1.0)
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)   # Blink reports UTC
    return parsed.timestamp()


# ------------------------------------------------------------------------------ Blink
def parse_blink_media(payload):
    """Returns (events, problem). problem is None, 'rate_limited' or an error string."""
    if isinstance(payload, dict) and not isinstance(payload.get("media"), list):
        code = payload.get("code") or payload.get("status") or payload.get("status_code")
        message = str(payload.get("message") or payload.get("error") or "")
        if str(code) == "429" or "too many" in message.lower() or "rate" in message.lower():
            return [], "rate_limited"
        return [], "unexpected response (no media list)" + (f": {message[:80]}" if message else "")
    if not isinstance(payload, dict):
        return [], "no response from Blink cloud"
    events = []
    for item in payload["media"]:
        if not isinstance(item, dict) or item.get("deleted") is True:
            continue
        source = str(item.get("source") or "").strip().casefold()
        if source in NOT_MOTION:
            continue          # live views (including HORUS's own Standby sessions) are not motion
        at = _epoch(item.get("created_at"))
        name = item.get("device_name")
        if at is None or not isinstance(name, str):
            continue
        key = BLINK_NAMES.get(name.strip().casefold())
        ident = item.get("id")
        sid = str(ident) if ident is not None else f"{name.strip().casefold()}@{int(at)}"
        events.append({"source_id": sid, "camera_key": key or "unmapped:" + name.strip()[:30], "camera_name": name.strip()[:60],
                       "at": at, "detail": source or "unspecified"})
    return events, None


async def fetch_blink(blink, request_videos, since, now=None, throttled_until=None, max_pages=MAX_PAGES):
    """blink: the authenticated blinkpy Blink object; request_videos: blinkpy.api.request_videos."""
    now = time.time() if now is None else now
    if blink is None or request_videos is None:
        return result("unavailable", "Home Assistant Blink integration not loaded or not authenticated")
    if throttled_until and throttled_until > now:
        return result("deferred", f"Blink API throttled by provider; next attempt after {int(throttled_until - now)} s")
    since = max(float(since or 0), now - MAX_LOOKBACK_S)
    events = []
    for page in range(1, max_pages + 1):
        try:
            payload = await asyncio.wait_for(request_videos(blink, time=since, page=page), timeout=30)
        except asyncio.TimeoutError:
            return result("error", f"Blink media history timed out on page {page}", events)
        except Exception as exc:   # blinkpy raises its own exception types
            text = f"{type(exc).__name__}: {str(exc)[:80]}"
            if "429" in text or "too many" in text.lower():
                return result("rate_limited", text, events)
            return result("error", text, events)
        page_events, problem = parse_blink_media(payload)
        if problem == "rate_limited":
            return result("rate_limited", "Blink cloud answered 429 / too many requests", events)
        if problem:
            # An empty media list is a normal "no clips" answer; anything else is an error.
            if not events and page == 1:
                return result("error", problem)
            return result("partial", problem, events)
        events.extend(page_events)
        if len(payload.get("media") or ()) == 0:
            break
    else:
        return result("partial", f"{len(events)} clips; page limit {max_pages} reached (older clips may be missing)",
                      events)
    if any(e["camera_key"].startswith("unmapped:") for e in events):
        return result("partial", "Blink history contains unmapped cameras", events)
    return result("ok", f"{len(events)} motion clips since {datetime.fromtimestamp(since, timezone.utc).isoformat()}",
                  events, covered_until=now)


# ------------------------------------------------------------------------------ Nanit (Heru)
def parse_nanit_events(events, start, end):
    out = []
    for e in events if isinstance(events, (list, tuple)) else ():
        kind = str(getattr(e, "event_type", "") or (e.get("event_type") if isinstance(e, dict) else "")).upper()
        ts = getattr(e, "timestamp", None) if not isinstance(e, dict) else e.get("timestamp")
        at = _epoch(ts)
        if kind != "MOTION" or at is None or not start - 600 <= at <= end:
            continue
        ident = getattr(e, "id", None) if not isinstance(e, dict) else e.get("id")
        out.append({"source_id": str(ident) if ident is not None else f"nanit@{at:.3f}", "camera_key": "heru",
                    "camera_name": "Heru (Nanit)", "at": at, "detail": "nanit_cloud_motion"})
    return out


def fetch_nanit(coordinator, start, end):
    if coordinator is None:
        return result("unavailable", "Nanit cloud coordinator not found (HACS Nanit integration not loaded)")
    if not getattr(coordinator, "last_update_success", False):
        return result("error", "Nanit cloud coordinator last update failed")
    data = getattr(coordinator, "data", None)
    if not isinstance(data, (list, tuple)):
        return result("error", "Nanit cloud coordinator has no event list")
    events = parse_nanit_events(data, start, end)
    oldest = min((t for e in data if (t := _epoch(e.get("timestamp") if isinstance(e, dict) else getattr(e, "timestamp", None))) is not None), default=None)
    detail = f"{len(events)} Nanit cloud motion events"
    if oldest is None:
        return result("partial", "Nanit coordinator history has no verifiable start", events)
    if oldest > start:
        # The coordinator keeps only the latest events; older parts of the window are not covered.
        return result("partial", detail + f"; coordinator history begins {int(oldest - start)} s after the window start", events,
                      covered_until=end)
    return result("ok", detail, events, covered_until=end)



NANIT_DISCOVERY_DETAIL = {
    "not_loaded": "Nanit cloud coordinator not found (HACS Nanit integration not loaded)",
    "no_cloud_coordinator": "Nanit integration is loaded but exposes no cloud event coordinator VERITAS recognises"
                            " (installed layout changed?)",
    "lookup_error": "Nanit config entry lookup failed",
}


def fetch_nanit_all(coordinators, discovery, start, end):
    """Every discovered Nanit cloud coordinator (one per camera; a shared coordinator is
    discovered once, by identity).

    Event ids are Nanit's own message ids, exactly as 1.5.3 records them: rollback-safe, no
    camera or baby identifier is persisted, and the ledger's (source, source_id) key never
    re-keys an event. A single camera returns the fetch_nanit result unchanged. With several
    cameras, events are merged in time order; if two cameras report the same id the first is
    kept and the result is 'partial' with the collision count, never silently. Status is 'ok'
    only if every camera is 'ok' ('error' if none succeeded, 'unavailable' if all are), so one
    healthy camera can never mask another."""
    if discovery != "found" or not coordinators:
        return result("unavailable", NANIT_DISCOVERY_DETAIL.get(discovery, NANIT_DISCOVERY_DETAIL["not_loaded"]))
    results = []
    for c in coordinators:
        try:
            results.append(fetch_nanit(c, start, end))
        except Exception as exc:      # one camera's fault never hides the others
            results.append(result("error", "Nanit coordinator read failed (%s)" % type(exc).__name__))
    if len(results) == 1:
        return results[0]
    seen, events, collisions = set(), [], 0
    for r in results:
        for e in r["events"]:
            if e["source_id"] in seen:
                collisions += 1
                continue
            seen.add(e["source_id"])
            events.append(e)
    events.sort(key=lambda e: e["at"])
    statuses = [r["status"] for r in results]
    if all(st == "ok" for st in statuses) and not collisions:
        status = "ok"
    elif all(st == "unavailable" for st in statuses):
        status = "unavailable"
    elif all(st in ("error", "unavailable") for st in statuses):
        status = "error"
    else:
        status = "partial"
    detail = "%d Nanit cameras: " % len(results) + "; ".join("%d %s (%s)" % (i + 1, r["status"], r["detail"]) for i, r in enumerate(results))
    if collisions:
        detail += "; %d event id(s) reported by more than one camera" % collisions
    return result(status, detail, events, covered_until=end if status == "ok" else None)

# ------------------------------------------------------------------------------ Reolink
def parse_reolink_vod(vod_files, local_tz):
    out = []
    for f in vod_files or ():
        start = getattr(f, "start_time", None)
        if not isinstance(start, datetime):
            continue
        if start.tzinfo is None:
            start = start.replace(tzinfo=local_tz)   # camera-local wall clock
        triggers = getattr(f, "triggers", None)
        names = sorted(str(t.name).lower() for t in triggers) if triggers is not None and hasattr(triggers, "__iter__") else []
        # Only trigger-tagged recordings are motion; continuous/untagged recordings are not.
        if not any(n in ("motion", "person", "vehicle", "pet", "animal", "md", "ai", "people", "dog_cat") for n in names):
            continue
        name = getattr(f, "file_name", None) or f"vod@{start.timestamp():.0f}"
        out.append({"source_id": str(name)[:80], "camera_key": "front", "camera_name": "Reolink front",
                    "at": start.timestamp(), "detail": ",".join(names)})
    return out


async def fetch_reolink(host_api, channel, start, end, local_tz):
    if host_api is None or channel is None:
        return result("unavailable", "Reolink integration or front camera channel not found")
    try:
        s = datetime.fromtimestamp(start, local_tz).replace(tzinfo=None)
        e = datetime.fromtimestamp(end, local_tz).replace(tzinfo=None)
        statuses, files = await asyncio.wait_for(host_api.request_vod_files(channel, s, e, stream="sub"), timeout=30)
    except asyncio.TimeoutError:
        return result("error", "Reolink recording search timed out")
    except Exception as exc:
        return result("unavailable", f"Reolink recording search not available ({type(exc).__name__}: {str(exc)[:60]})")
    if not statuses and not files:
        return result("unavailable", "camera reports no recordings (no SD card/NVR recording); Reolink source history unavailable")
    events = parse_reolink_vod(files, local_tz)
    if files and not events and all(getattr(f, "triggers", None) is None for f in files):
        return result("unavailable", "recordings carry no motion triggers (firmware/recording mode); cannot reconcile Reolink motion")
    return result("ok", f"{len(events)} motion-triggered recordings of {len(files or ())} in window", events, covered_until=end)
