"""Project SENTINEL: pure, deterministic Blink camera health classification.

No Home Assistant imports. Every decision here is a function of explicit
evidence and wall-clock seconds (``now``) so it is unit tested directly and its
state survives a Home Assistant restart.

Principles
----------
* A camera's health is classified from verified device evidence, never from a
  playback failure alone.
* Battery percentages are never invented. Blink reports ``ok``/``low``; a numeric
  percentage is used only when an integration actually reports one.
* ``unavailable`` alone never proves battery depletion. Suspected depletion
  requires explicit ``low`` evidence followed by sustained, explicit
  ``online == False`` while at least one other camera is online.
* An integration reload is never proof of recovery. Only verified advancing
  playback (kiosk white-dot report) closes a camera's recovery incident.
* A failing camera may suspend itself but can never trigger shared recovery
  while suspended, throttled, cooling down or with an open circuit.
"""
from dataclasses import asdict, dataclass, field
import hashlib
import math
import random
import re

# ---------------------------------------------------------------- states
HEALTHY = "healthy"
SLEEPING = "sleeping"
WAKING = "waking"
STARTING = "starting_stream"
VERIFIED = "verified_live"
LOW = "low_battery"
CRITICAL = "critical_battery"
DEPLETED = "suspected_battery_depletion"
OFFLINE = "confirmed_offline"
NETWORK = "network_unreachable"
THROTTLED = "api_throttled"
STREAM_FAIL = "stream_init_failure"
STALE = "stale_telemetry"
RECOVERING = "recovery_in_progress"
COOLDOWN = "recovery_cooldown"
MANUAL = "manual_intervention_required"
STATES = (HEALTHY, SLEEPING, WAKING, STARTING, VERIFIED, LOW, CRITICAL, DEPLETED, OFFLINE,
          NETWORK, THROTTLED, STREAM_FAIL, STALE, RECOVERING, COOLDOWN, MANUAL)

# Physical unavailability or exhausted recovery: stop starting dashboard
# players and release HA stream sessions for this camera.
SUSPEND_PLAYBACK = frozenset((CRITICAL, DEPLETED, OFFLINE, MANUAL))
# Only these states may originate an automatic shared recovery request.
RECOVERY_ELIGIBLE = frozenset((HEALTHY, SLEEPING, VERIFIED, STARTING, STREAM_FAIL))
# Degradations are logged at WARNING; everything else at INFO.
DEGRADED = frozenset((CRITICAL, DEPLETED, OFFLINE, NETWORK, THROTTLED, STREAM_FAIL, STALE, MANUAL, LOW))

# ---------------------------------------------------------------- policy
OFFLINE_CONFIRM_S = 600          # explicit online False sustained this long
LOW_MEMORY_S = 7 * 86400         # explicit low evidence remembered this long
# Freshness is learned per camera from the observed report cadence (HA
# last_reported advances on every integration write). No poll interval is assumed.
STALE_MULTIPLIER = 4             # stale after 4 missed observed intervals ...
STALE_FLOOR_S = 900              # ... but never sooner than 15 min
STALE_CAP_S = 6 * 3600           # and at most 6 h; also the limit while cadence is unknown
CADENCE_SAMPLES = 12
CADENCE_MIN_INTERVALS = 3
THROTTLE_HOLD_S = 900            # back off all cloud-triggered recovery after a throttle signal
NETWORK_HOLD_S = 600
WAKING_SETTLE_S = 120            # returned camera: trust telemetry before acting
VERIFIED_FRESH_S = 30
HEALTHY_FRESH_S = 900            # verified within 15 min => healthy, else sleeping
STREAM_WINDOW_S = 300
STREAM_FAIL_COUNT = 5
FLAP_WINDOW_S = 3600             # low battery + repeated individual drop-outs = suspected depletion
FLAP_COUNT = 3
POST_RELOAD_VERIFY_S = 180       # a reload is unverified until playback proves it
CRITICAL_PCT = 10
LOW_PCT = 20
BREAKER_BASE_S = 600
BREAKER_CAP_S = 6 * 3600
BREAKER_JITTER = 0.2
BREAKER_MAX_TRIPS = 4            # consecutive unverified recoveries => manual intervention
BREAKER_DECAY_S = 86400          # trips older than this (no new failure) are forgotten
MAX_COUNTER = 32                 # bound on restored/accumulated breaker counters
BUDGET_HOUR = 3                  # automatic shared reloads per rolling hour
BUDGET_DAY = 10                  # automatic shared reloads per rolling 24 h
MAX_HISTORY = 40
FUTURE_TOLERANCE_S = 300


def _finite(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def battery_pct(value, unit=None):
    """Only an explicitly reported percentage counts; never derived from ok/low."""
    if unit not in ("%", None) or value is None or isinstance(value, bool):
        return None
    try:
        pct = float(value)
    except (TypeError, ValueError):
        return None
    if unit is None and not isinstance(value, (int, float)):
        # A bare numeric string without a unit is ambiguous (e.g. volts).
        return None
    return pct if math.isfinite(pct) and 0 <= pct <= 100 else None


@dataclass
class Evidence:
    """Snapshot of what HA actually reports for one camera right now."""
    online: object = None            # True / False / None (unknown)
    battery: object = None           # "ok" / "low" / None
    battery_pct: object = None       # float only when reported in %
    reported_at: object = None       # epoch of last HA report (last_reported/last_updated)
    available: bool = True           # base and live entity not unavailable
    stream_starting: bool = False


@dataclass
class Breaker:
    failures: int = 0                # consecutive unverified recoveries
    open_until: float = 0.0
    trips: int = 0
    last_failure: object = None

    def state(self, now):
        if self.trips >= BREAKER_MAX_TRIPS:
            return "locked"
        if now < self.open_until:
            return "open"
        return "half_open" if self.failures else "closed"


@dataclass
class Camera:
    state: str = HEALTHY
    since: float = 0.0
    reasons: list = field(default_factory=list)
    low_seen_at: object = None
    offline_since: object = None
    returned_at: object = None
    suspended_since: object = None
    notified: bool = False
    last_verified: object = None
    reload_pending_since: object = None
    stream_errors: list = field(default_factory=list)
    last_error_kind: object = None
    sessions_released_at: object = None
    breaker: Breaker = field(default_factory=Breaker)
    episode: object = None
    dismiss: bool = False            # a delivered notification awaits dismissal
    failing_since: object = None     # first missing-frames/stream-error evidence since last verified playback
    offline_events: list = field(default_factory=list)   # individual (not shared-outage) drop-outs
    report_times: list = field(default_factory=list)     # distinct HA report stamps (cadence learning)
    targeted_at: object = None       # last targeted (single-camera) recovery
    targeted_count: int = 0          # consecutive targeted attempts without verified frames


def cadence(report_times):
    """Median observed interval between distinct reports, or None while learning."""
    gaps = sorted(b - a for a, b in zip(report_times, report_times[1:]) if b > a)
    if len(gaps) < CADENCE_MIN_INTERVALS:
        return None
    mid = len(gaps) // 2
    return gaps[mid] if len(gaps) % 2 else (gaps[mid - 1] + gaps[mid]) / 2


def stale_after(report_times):
    interval = cadence(report_times)
    if interval is None:
        return STALE_CAP_S
    return max(STALE_FLOOR_S, min(STALE_CAP_S, STALE_MULTIPLIER * interval))


def correlation_id(*parts):
    raw = "|".join(str(p) for p in parts)
    return hashlib.sha256(raw.encode()).hexdigest()[:16]


_SECRET = re.compile(r"(?i)\b(token|password|passwd|secret|authorization|bearer|api[_-]?key|access[_-]?code)"
                     r"(\s*[=:]\s*|\s+)([^\s,;&]+)")
_PIN = re.compile(r"(?i)\b(pin)(\s*[=:]\s*)([^\s,;&]+)")
_URLAUTH = re.compile(r"(?i)(https?://)[^/\s:@]+:[^/\s@]+@")
_QUERY = re.compile(r"(?i)([?&](?:token|authSig|auth|key|signature|sig)=)[^&\s]+")
_BEARER = re.compile(r"(?i)\b(bearer|basic)\s+[A-Za-z0-9._~+/=-]+")
_IP = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")


def redact(text, limit=240):
    """Remove credentials, signed URL parameters and private addresses."""
    text = str(text)[:2000]
    text = _URLAUTH.sub(r"\1[redacted]@", text)
    text = _BEARER.sub(r"\1 [redacted]", text)
    text = _QUERY.sub(r"\1[redacted]", text)
    text = _SECRET.sub(lambda m: m.group(1) + m.group(2) + "[redacted]", text)
    text = _PIN.sub(lambda m: m.group(1) + m.group(2) + "[redacted]", text)
    text = _IP.sub("[ip]", text)
    return text[:limit]


def classify_error(message):
    """Map a log line to a coarse error class; the raw text is never stored."""
    text = str(message).lower()
    if "523" in text:
        return "live_view_523"
    if (re.search(r"(?:\b(?:http|status|code|error|response)\s*:?\s*429\b|\b429\s+too many)", text)
            or "too many requests" in text or "throttl" in text or "rate limit" in text):
        return "api_throttled"
    if "connection refused" in text:
        return "tcp_refused"
    if "eof" in text or "stream ended" in text or "no additional packets" in text:
        return "stream_eof"
    if "invalid data" in text:
        return "invalid_data"
    if "unclosed" in text:
        return "unclosed_connection"
    # Only unambiguous connectivity failures; routine "timeout" wording is not a network outage.
    if any(x in text for x in ("cannot connect", "unreachable", "name resolution", "clientconnectorerror",
                               "network is unreachable", "no route to host")):
        return "network"
    return "other"


class Sentinel:
    """Per-camera health state machine, circuit breakers and global reload budget."""

    def __init__(self, rng=None):
        self.cameras = {}
        self.reloads = []            # [(at, source, automatic)]
        self.throttled_until = 0.0
        self.network_until = 0.0
        self.api_errors = {}         # class -> count (bounded by class set)
        self.history = []            # bounded transition/decision log
        self.rng = rng or random.Random()

    # ------------------------------------------------------------ helpers
    def cam(self, camera):
        return self.cameras.setdefault(camera, Camera())

    def _log(self, kind, camera, now, **data):
        self.history.append({"at": round(now, 3), "kind": kind, "camera": camera, **data})
        del self.history[:-MAX_HISTORY]

    def breaker_state(self, camera, now):
        return self.cam(camera).breaker.state(now)

    # ------------------------------------------------------------ evidence
    def api_error(self, kind, now):
        if kind not in ("api_throttled", "network", "live_view_523", "unclosed_connection", "other",
                        "tcp_refused", "stream_eof", "invalid_data"):
            kind = "other"
        self.api_errors[kind] = self.api_errors.get(kind, 0) + 1
        if kind == "api_throttled":
            if now >= self.throttled_until:
                self._log("api_throttled", None, now)
            self.throttled_until = max(self.throttled_until, now + THROTTLE_HOLD_S)
        elif kind == "network":
            self.network_until = max(self.network_until, now + NETWORK_HOLD_S)

    def playback_missing(self, camera, now):
        """The managed kiosk requested this feed live and saw no advancing frames.
        Returns True when persisted state changed."""
        item = self.cam(camera)
        if item.failing_since is None:
            item.failing_since = now
            return True
        return False

    def stream_error(self, camera, kind, now):
        item = self.cam(camera)
        if item.failing_since is None:
            item.failing_since = now
        item.stream_errors = [t for t in item.stream_errors if now - t < STREAM_WINDOW_S][-50:] + [now]
        item.last_error_kind = kind
        if kind == "live_view_523":
            self.api_error(kind, now)

    def verified_playback(self, camera, now):
        """Fresh advancing frames: the only proof that recovery worked.
        A locked breaker (manual intervention) is cleared only by the owner's reset or
        fresh device telemetry, never by a report. Returns True when persisted state changed."""
        item = self.cam(camera)
        changed = (item.failing_since is not None or item.targeted_count or item.reload_pending_since is not None
                   or item.last_verified is None or now - item.last_verified > 300)
        item.last_verified = now
        item.failing_since = None
        item.targeted_count = 0
        item.stream_errors = []
        item.reload_pending_since = None
        if item.breaker.state(now) != "locked" and (item.breaker.failures or item.breaker.trips):
            self._log("breaker_closed", camera, now, after_failures=item.breaker.failures)
            item.breaker = Breaker()
            changed = True
        return bool(changed)

    def targeted_started(self, cameras, now):
        """Single-camera recovery (stream release + player recreation); no shared reload."""
        for camera in cameras:
            item = self.cam(camera)
            item.targeted_at = now
            item.targeted_count += 1
        self._log("targeted_recovery", ",".join(cameras), now)

    def reload_started(self, cameras, now, source, automatic=True, verifiable=True):
        """Record a shared reload. A verification window (and thus a possible breaker trip)
        opens only for automatic reloads that a live playback reporter can actually verify;
        owner reloads and reloads nobody is watching never count against a camera."""
        self.reloads = [r for r in self.reloads if now - r[0] < 86400] + [(now, source, bool(automatic))]
        if automatic and verifiable:
            for camera in cameras:
                self.cam(camera).reload_pending_since = now

    def cancel_verification(self, now):
        """The playback reporter went away: open windows cannot be judged; drop them unscored."""
        cams = [c for c, item in self.cameras.items() if item.reload_pending_since is not None]
        for camera in cams:
            self.cameras[camera].reload_pending_since = None
        if cams:
            self._log("verification_unavailable", ",".join(cams), now)
        return cams

    def unverified_after_reload(self, camera, now):
        """The post-reload verification window ended without fresh frames."""
        item = self.cam(camera)
        item.reload_pending_since = None
        b = item.breaker
        b.failures = min(MAX_COUNTER, b.failures + 1)
        b.trips = min(MAX_COUNTER, b.trips + 1)
        b.last_failure = now
        backoff = min(BREAKER_CAP_S, BREAKER_BASE_S * 2 ** min(16, b.failures - 1))
        backoff *= 1 + self.rng.uniform(-BREAKER_JITTER, BREAKER_JITTER)
        b.open_until = now + backoff
        self._log("breaker_open", camera, now, failures=b.failures, backoff_s=round(backoff, 1),
                  locked=b.trips >= BREAKER_MAX_TRIPS)

    def expire_reload_windows(self, now):
        """Return cameras whose post-reload verification window elapsed."""
        expired = [c for c, item in self.cameras.items()
                   if item.reload_pending_since is not None and now - item.reload_pending_since >= POST_RELOAD_VERIFY_S]
        for camera in expired:
            self.unverified_after_reload(camera, now)
        return expired

    def reset(self, camera, now):
        item = self.cam(camera)
        item.breaker = Breaker()
        item.stream_errors = []
        item.reload_pending_since = None
        self._log("manual_reset", camera, now)

    # ------------------------------------------------------------ budget
    def budget(self, now):
        auto = [r for r in self.reloads if r[2]]
        hour = sum(1 for r in auto if now - r[0] < 3600)
        day = sum(1 for r in auto if now - r[0] < 86400)
        return {"hour": hour, "hour_limit": BUDGET_HOUR, "day": day, "day_limit": BUDGET_DAY,
                "allowed": hour < BUDGET_HOUR and day < BUDGET_DAY}

    def may_trigger_recovery(self, camera, now):
        """(allowed, reason). Never True for a suspended, throttled or broken camera."""
        if now < self.throttled_until:
            return False, THROTTLED
        if now < self.network_until:
            return False, NETWORK
        item = self.cam(camera)
        if item.state not in RECOVERY_ELIGIBLE:
            return False, item.state
        breaker = item.breaker.state(now)
        if breaker in ("open", "locked"):
            return False, "circuit_" + breaker
        if not self.budget(now)["allowed"]:
            return False, "budget_exhausted"
        return True, "eligible"

    # ------------------------------------------------------------ machine
    def observe(self, camera, ev, now, others_online, reload_in_progress=False, dashboard_live=True):
        """Advance one camera. Returns (old, new) on a transition, else None.

        others_online: True when at least one *other* paired camera explicitly
        reports online == True (rules out an integration-wide outage).
        """
        item = self.cam(camera)
        reasons = []
        b0 = item.breaker
        if (b0.trips and _finite(b0.last_failure) and now - b0.last_failure > BREAKER_DECAY_S
                and now >= b0.open_until):
            self._log("breaker_decayed", camera, now, trips=b0.trips)
            item.breaker = Breaker()
        # Remember explicit evidence; unknown never erases it.
        pct = ev.battery_pct if _finite(ev.battery_pct) else None
        if ev.battery == "low" or (pct is not None and pct <= LOW_PCT):
            item.low_seen_at = now
        elif ev.battery == "ok" and ev.online is True:
            # Battery explicitly ok while online (e.g. replaced): forget old low evidence.
            item.low_seen_at = None
            item.offline_events = []
        if item.low_seen_at is not None and now - item.low_seen_at > LOW_MEMORY_S:
            item.low_seen_at = None
        if ev.online is False:
            if item.offline_since is None:
                item.offline_since = now
                if others_online:
                    item.offline_events = [t for t in item.offline_events if now - t < FLAP_WINDOW_S][-10:] + [now]
        elif ev.online is True:
            if item.offline_since is not None or (item.suspended_since is not None and item.state != DEPLETED):
                item.returned_at = now
                item.failing_since = None
            item.offline_since = None
        if not dashboard_live:
            # No live requests while paused: older failure evidence cannot age into a verdict.
            item.failing_since = None
        fresh = (_finite(ev.reported_at) and ev.reported_at <= now + FUTURE_TOLERANCE_S)
        if fresh and (not item.report_times or ev.reported_at > item.report_times[-1]):
            item.report_times = (item.report_times + [float(ev.reported_at)])[-CADENCE_SAMPLES:]
        age = (now - ev.reported_at) if fresh else None
        offline_for = (now - item.offline_since) if item.offline_since is not None else 0
        b = item.breaker.state(now)

        if b == "locked":
            state = MANUAL; reasons.append("recovery_attempts_exhausted")
        elif now < self.network_until and not others_online:
            state = NETWORK; reasons.append("integration_network_errors")
        elif ev.online is False and offline_for >= OFFLINE_CONFIRM_S and not others_online:
            # Every camera offline together: a shared outage, never per-device proof.
            state = NETWORK; reasons.append("shared_outage")
        elif (ev.online is False and offline_for >= OFFLINE_CONFIRM_S and item.low_seen_at is not None):
            state = DEPLETED; reasons += ["explicit_low_battery", "sustained_offline"]
        elif ev.online is False and offline_for >= OFFLINE_CONFIRM_S:
            state = OFFLINE; reasons.append("sustained_offline")
        elif (item.low_seen_at is not None
              and len([t for t in item.offline_events if now - t < FLAP_WINDOW_S]) >= FLAP_COUNT):
            state = DEPLETED; reasons += ["explicit_low_battery", "repeated_offline_episodes"]
        elif (item.low_seen_at is not None and ev.online is not False and item.failing_since is not None
              and now - item.failing_since >= OFFLINE_CONFIRM_S
              and (item.last_verified is None or item.last_verified < item.failing_since)
              and now >= self.throttled_until and now >= self.network_until
              and self.others_verified_since(camera, item.failing_since)):
            # Cloud may still say "online" after a battery dies; explicit low battery plus
            # sustained absence of frames is the evidence, never unavailability alone.
            state = DEPLETED; reasons += ["explicit_low_battery", "sustained_playback_failure"]
        elif pct is not None and pct <= CRITICAL_PCT and ev.online is not False:
            state = CRITICAL; reasons.append("reported_percentage")
        elif now < self.throttled_until:
            state = THROTTLED; reasons.append("vendor_throttle_signal")
        elif age is not None and age > stale_after(item.report_times):
            state = STALE; reasons.append("no_fresh_report")
        elif reload_in_progress:
            state = RECOVERING
        elif item.returned_at is not None and now - item.returned_at < WAKING_SETTLE_S:
            state = WAKING; reasons.append("returned_settling")
        elif b == "open" or (item.reload_pending_since is not None):
            state = COOLDOWN; reasons.append("circuit_open" if b == "open" else "awaiting_verified_playback")
        elif ev.battery == "low" or (pct is not None and pct <= LOW_PCT):
            state = LOW
        elif item.last_verified is not None and now - item.last_verified < VERIFIED_FRESH_S:
            state = VERIFIED
        elif ev.online is True and len([t for t in item.stream_errors if now - t < STREAM_WINDOW_S]) >= STREAM_FAIL_COUNT:
            state = STREAM_FAIL; reasons.append(item.last_error_kind or "stream_errors")
        elif ev.stream_starting:
            state = STARTING
        elif ev.online is False:
            # Not yet sustained: no conclusion beyond "not live right now".
            state = SLEEPING; reasons.append("offline_unconfirmed")
        elif dashboard_live and item.last_verified is not None and now - item.last_verified < HEALTHY_FRESH_S:
            state = HEALTHY
        else:
            state = SLEEPING if ev.online is True else HEALTHY if ev.online is None and not ev.available else SLEEPING
            if ev.online is None:
                reasons.append("online_unknown")

        old = item.state
        item.reasons = reasons
        if state in SUSPEND_PLAYBACK:
            if item.suspended_since is None:
                item.suspended_since = now
                item.episode = correlation_id(camera, now, state)
        elif item.suspended_since is not None and not (state in (NETWORK, THROTTLED, STALE)):
            # Leave suspension only on fresh, explicit evidence (or exhausted lock cleared).
            item.suspended_since = None
            item.dismiss = item.dismiss or item.notified
            item.notified = False
        if state == old:
            return None
        item.state, item.since = state, now
        self._log("transition", camera, now, old=old, new=state, reasons=list(reasons))
        return old, state

    def others_verified_since(self, camera, since):
        """Another camera showed advancing frames after `since`: the failure is not shared."""
        return any(c != camera and v.last_verified is not None and v.last_verified > since
                   for c, v in self.cameras.items())

    def suspended(self, camera):
        item = self.cameras.get(camera)
        return bool(item and item.suspended_since is not None)

    def needs_notification(self, camera):
        item = self.cameras.get(camera)
        return bool(item and item.suspended_since is not None and not item.notified)

    # ------------------------------------------------------------ export
    def attributes(self, camera, now):
        item = self.cam(camera)
        return {
            "state": item.state,
            "since": round(item.since, 3),
            "reasons": list(item.reasons),
            "suspend_playback": item.suspended_since is not None,
            "suspended_since": item.suspended_since,
            "recovery_allowed": self.may_trigger_recovery(camera, now)[0],
            "circuit": item.breaker.state(now),
            "circuit_open_until": round(item.breaker.open_until, 3) if item.breaker.open_until > now else None,
            "unverified_recoveries": item.breaker.failures,
            "last_verified_playback": item.last_verified,
            "recent_stream_errors": len([t for t in item.stream_errors if now - t < STREAM_WINDOW_S]),
            "last_error_class": item.last_error_kind,
            "low_battery_evidence_at": item.low_seen_at,
            "failing_since": item.failing_since,
            "telemetry_cadence_s": cadence(item.report_times),
            "stale_after_s": stale_after(item.report_times),
            "last_report_at": item.report_times[-1] if item.report_times else None,
            "targeted_recoveries": item.targeted_count,
            "sessions_released_at": item.sessions_released_at,
            "episode": item.episode,
        }

    def to_dict(self):
        return {"cameras": {c: asdict(v) for c, v in self.cameras.items()},
                "reloads": [list(r) for r in self.reloads][-MAX_HISTORY:],
                "throttled_until": self.throttled_until, "network_until": self.network_until,
                "history": self.history[-MAX_HISTORY:]}

    @classmethod
    def from_dict(cls, data, now, rng=None):
        """Strict restore; anything invalid raises ValueError (caller starts fresh)."""
        out = cls(rng)
        if not isinstance(data, dict):
            raise ValueError("sentinel state")
        cams = data.get("cameras", {})
        if not isinstance(cams, dict) or len(cams) > 64:
            raise ValueError("cameras")
        for camera, raw in cams.items():
            if not (isinstance(camera, str) and camera.startswith("camera.") and isinstance(raw, dict)):
                raise ValueError("camera")
            br = raw.get("breaker") or {}
            if not isinstance(br, dict):
                raise ValueError("breaker")
            breaker = Breaker(min(MAX_COUNTER, int(br.get("failures", 0))), float(br.get("open_until", 0.0)),
                              min(MAX_COUNTER, int(br.get("trips", 0))),
                              br.get("last_failure") if _finite(br.get("last_failure")) else None)
            if breaker.failures < 0 or breaker.trips < 0 or not math.isfinite(breaker.open_until):
                raise ValueError("breaker values")
            # A future open_until beyond the cap is clamped, never extended.
            breaker.open_until = min(breaker.open_until, now + BREAKER_CAP_S)
            state = raw.get("state", HEALTHY)
            if state not in STATES:
                raise ValueError("state")
            def stamp(key):
                v = raw.get(key)
                if v is None:
                    return None
                if not _finite(v) or v < 0:
                    raise ValueError(key)
                return min(float(v), now)
            item = Camera(state=state, since=stamp("since") or 0.0,
                          reasons=[str(r)[:40] for r in raw.get("reasons", [])][:6],
                          low_seen_at=stamp("low_seen_at"), offline_since=stamp("offline_since"),
                          returned_at=stamp("returned_at"), suspended_since=stamp("suspended_since"),
                          notified=bool(raw.get("notified", False)), last_verified=stamp("last_verified"),
                          reload_pending_since=stamp("reload_pending_since"), stream_errors=[],
                          last_error_kind=raw.get("last_error_kind") if isinstance(raw.get("last_error_kind"), str) else None,
                          sessions_released_at=stamp("sessions_released_at"), breaker=breaker,
                          episode=raw.get("episode") if isinstance(raw.get("episode"), str) else None,
                          dismiss=bool(raw.get("dismiss", False)),
                          failing_since=stamp("failing_since"),
                          offline_events=[min(float(t), now) for t in raw.get("offline_events", [])
                                          if _finite(t) and now - t < FLAP_WINDOW_S][-10:],
                          report_times=sorted(min(float(t), now) for t in raw.get("report_times", [])
                                              if _finite(t) and t > 0)[-CADENCE_SAMPLES:],
                          targeted_at=stamp("targeted_at"),
                          targeted_count=max(0, int(raw.get("targeted_count", 0))))
            out.cameras[camera] = item
        reloads = data.get("reloads", [])
        if not isinstance(reloads, list):
            raise ValueError("reloads")
        for r in reloads:
            if (not isinstance(r, list) or len(r) != 3 or not _finite(r[0]) or not isinstance(r[1], str)
                    or not isinstance(r[2], bool)):
                raise ValueError("reload record")
            if now - r[0] < 86400:
                out.reloads.append((min(float(r[0]), now), r[1], r[2]))
        for key in ("throttled_until", "network_until"):
            v = data.get(key, 0.0)
            if not _finite(v):
                raise ValueError(key)
            setattr(out, key, min(float(v), now + THROTTLE_HOLD_S))
        hist = data.get("history", [])
        out.history = [h for h in hist if isinstance(h, dict)][-MAX_HISTORY:] if isinstance(hist, list) else []
        return out


class Aggregator:
    """Collapse repeated identical failures: first occurrence passes, then one
    summary per window. A change of error class is a meaningful transition and
    always passes."""

    def __init__(self, window=600):
        self.window = window
        self.rows = {}

    def accept(self, key, kind, now):
        """Returns (emit, suppressed_since_last_emit)."""
        row = self.rows.get(key)
        if row is None or row["kind"] != kind or now - row["at"] >= self.window:
            suppressed = row["suppressed"] if row and row["kind"] == kind else 0
            self.rows[key] = {"kind": kind, "at": now, "suppressed": 0}
            if len(self.rows) > 256:
                self.rows.pop(next(iter(self.rows)))
            return True, suppressed
        row["suppressed"] += 1
        return False, row["suppressed"]


def record(device, trigger, evidence, classification, decision, attempt, cooldown, result,
           verification, correlation, at):
    """One structured, redacted recovery record (Project SENTINEL schema v1)."""
    return {
        "schema": "horus.sentinel.recovery/1",
        "timestamp": round(at, 3),
        "device": device,
        "trigger": redact(trigger, 60),
        "evidence": {k: (redact(v, 80) if isinstance(v, str) else v) for k, v in (evidence or {}).items()},
        "classification": classification,
        "decision": decision,
        "attempt": attempt,
        "cooldown": cooldown,
        "result": result,
        "playback_verification": verification,
        "correlation_id": correlation,
    }
