"""Pure, deterministic battery-replacement recovery policy.

Times are wall-clock seconds (time.time()) because incidents must survive a
Home Assistant restart. No Home Assistant imports: everything here is unit
tested directly.

Required, independently observed and correctly ordered sequence per camera:
  1. battery explicitly reported "low" while the camera is online   -> LOW
  2. the same camera then explicitly reports online == False         -> OFFLINE
     (not during a shared reload/grace window, not a shared outage)
  3. after (2), battery explicitly "ok" AND online == True           -> RETURNED
  4. coordinator re-validates, applies cooldowns, batches and performs
     at most one shared Blink Live View reload for all RETURNED cameras.
Anything unknown, unavailable, missing or contradictory is ignored: it never
advances an incident. Stream errors are never used as battery evidence.
"""
from dataclasses import asdict, dataclass, field
import math

LOW, OFFLINE, RETURNED = "low", "offline", "returned"
PHASES = (LOW, OFFLINE, RETURNED)
BATTERY_COOLDOWN = 6 * 3600          # retained from the ChatGPT battery watchdog
BATCH_WINDOW = 60                    # collect simultaneous eligible incidents
SHARED_OUTAGE_WINDOW = 120           # other cameras offline this close => shared outage
INCIDENT_MAX_AGE = 14 * 86400        # a LOW/OFFLINE incident expires after two weeks
RETURNED_MAX_AGE = 24 * 3600         # an eligible incident expires if never actionable
FUTURE_TOLERANCE = 300
MAX_CLOSED = 20


def battery_value(*sources):
    """Combine battery reports. Returns "low", "ok" or None (ambiguous)."""
    seen = set()
    for value in sources:
        if value is None:
            continue
        text = str(value).strip().lower()
        if text in ("low", "on", "true"):
            seen.add("low")
        elif text in ("ok", "off", "false", "normal", "good"):
            seen.add("ok")
        # unknown / unavailable / anything else contributes nothing
    return seen.pop() if len(seen) == 1 else None


def online_value(state, attributes):
    """Only the explicit Blink Live View `online` attribute counts."""
    if state is None or state in ("unknown", "unavailable"):
        return None
    value = (attributes or {}).get("online")
    return value if type(value) is bool else None


def _finite(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and value >= 0


@dataclass
class BatteryIncident:
    camera: str
    phase: str
    low_at: float
    offline_at: float | None = None
    battery_ok_at: float | None = None
    returned_at: float | None = None
    shadow_reported: bool = False
    excluded: str | None = None

    def valid(self, now):
        if self.phase not in PHASES or not isinstance(self.camera, str) or not self.camera.startswith("camera."):
            return False
        stamps = [self.low_at, self.offline_at, self.battery_ok_at, self.returned_at]
        if not _finite(self.low_at) or any(s is not None and not _finite(s) for s in stamps):
            return False
        if any(s is not None and s > now + FUTURE_TOLERANCE for s in stamps):
            return False
        if self.phase in (OFFLINE, RETURNED) and (self.offline_at is None or self.offline_at < self.low_at):
            return False
        if self.phase == RETURNED and (self.returned_at is None or self.returned_at < self.offline_at):
            return False
        return type(self.shadow_reported) is bool and (self.excluded is None or isinstance(self.excluded, str))


@dataclass
class BatteryPolicy:
    incidents: dict = field(default_factory=dict)
    offline_seen: dict = field(default_factory=dict)   # camera -> last explicit offline transition
    last_online: dict = field(default_factory=dict)    # camera -> last observed online value
    closed: list = field(default_factory=list)          # sanitized history

    # ----- observation -------------------------------------------------
    def observe(self, camera, battery, online, now, suppressed=False):
        """Feed the current combined view of one camera. Returns a short event string."""
        previous_online = self.last_online.get(camera)
        if online is not None:
            self.last_online[camera] = online
        went_offline = online is False and previous_online is True
        if went_offline and not suppressed:
            self.offline_seen[camera] = now
        item = self.incidents.get(camera)
        if battery is None or online is None:
            return "ambiguous"
        if item is None:
            if battery == "low" and online is True:
                self.incidents[camera] = BatteryIncident(camera, LOW, now)
                return "low"
            return "none"
        if item.phase == LOW:
            if battery == "ok" and online is True:
                self._close(camera, "battery_ok_without_offline", now)
                return "cleared"
            if went_offline:
                if suppressed:
                    return "offline_suppressed"
                if self.shared_outage(camera, now):
                    item.excluded = "shared_outage"
                    return "offline_shared_outage"
                item.phase, item.offline_at, item.excluded = OFFLINE, now, None
                item.battery_ok_at = None
                return "offline"
            return "unchanged"
        if item.phase == OFFLINE:
            if online is True and battery == "ok":
                item.battery_ok_at = item.battery_ok_at or now
                item.phase, item.returned_at = RETURNED, now
                return "returned"
            if online is True and battery == "low":
                # Came back without a healthy battery: not a replacement.
                item.phase, item.offline_at, item.battery_ok_at = LOW, None, None
                return "back_low"
            if online is False and battery == "ok":
                item.battery_ok_at = item.battery_ok_at or now
                return "battery_ok_offline"
            if online is False and battery == "low":
                item.battery_ok_at = None
            return "unchanged"
        # RETURNED: eligibility is lost if the evidence regresses.
        if online is False:
            if suppressed:
                return "offline_suppressed"   # reload/grace fallout is not regression evidence
            item.phase, item.returned_at, item.battery_ok_at = OFFLINE, None, None
            item.offline_at = now
            return "regressed_offline"
        if battery == "low":
            item.phase, item.offline_at, item.battery_ok_at, item.returned_at = LOW, None, None, None
            return "regressed_low"
        return "unchanged"

    def shared_outage(self, camera, now):
        """Another camera explicitly went offline within the window -> shared outage."""
        hit = False
        for other, at in self.offline_seen.items():
            if other != camera and abs(now - at) <= SHARED_OUTAGE_WINDOW:
                hit = True
                inc = self.incidents.get(other)
                # Retroactively exclude a peer that was just advanced by the same outage.
                if inc is not None and inc.phase == OFFLINE and inc.offline_at is not None and abs(inc.offline_at - at) < 1:
                    inc.phase, inc.offline_at, inc.battery_ok_at, inc.excluded = LOW, None, None, "shared_outage"
        return hit

    # ----- coordination ------------------------------------------------
    def eligible(self):
        return sorted(c for c, i in self.incidents.items() if i.phase == RETURNED)

    def decide(self, now, last_battery_reload, shared_ready):
        """Return (action, cameras, wait_until). action: none|wait|reload."""
        cams = self.eligible()
        if not cams:
            return "none", [], None
        oldest = min(self.incidents[c].returned_at for c in cams)
        if now - oldest < BATCH_WINDOW:
            return "wait", cams, oldest + BATCH_WINDOW
        if last_battery_reload is not None and now - last_battery_reload < BATTERY_COOLDOWN:
            return "wait", cams, last_battery_reload + BATTERY_COOLDOWN
        if not shared_ready:
            return "wait", cams, None
        return "reload", cams, None

    def covered_by_reload(self, started_at, source):
        """A shared reload that began after a camera returned satisfies its incident."""
        covered = []
        for camera in self.eligible():
            if self.incidents[camera].returned_at <= started_at:
                self._close(camera, "covered_by_" + source + "_reload", started_at)
                covered.append(camera)
        return covered

    def mark_reloaded(self, cameras, at, outcome):
        for camera in cameras:
            if camera in self.incidents:
                self._close(camera, outcome, at)

    def expire(self, now):
        expired = []
        for camera, item in tuple(self.incidents.items()):
            if now - item.low_at > INCIDENT_MAX_AGE or (item.phase == RETURNED and now - item.returned_at > RETURNED_MAX_AGE):
                self._close(camera, "expired", now)
                expired.append(camera)
        return expired

    def forget_camera(self, camera):
        self.incidents.pop(camera, None)
        self.offline_seen.pop(camera, None)
        self.last_online.pop(camera, None)

    def _close(self, camera, outcome, at):
        item = self.incidents.pop(camera, None)
        if item is not None:
            self.closed.append({"camera": camera, "outcome": outcome, "at": round(at, 3)})
            del self.closed[:-MAX_CLOSED]

    # ----- persistence ---------------------------------------------------
    def to_dict(self):
        return {"incidents": {c: asdict(i) for c, i in self.incidents.items()},
                "closed": list(self.closed)}

    @classmethod
    def from_dict(cls, data, now):
        """Strict restore. Raises ValueError on any malformed content."""
        if not isinstance(data, dict):
            raise ValueError("battery state is not a mapping")
        policy = cls()
        raw = data.get("incidents", {})
        if not isinstance(raw, dict):
            raise ValueError("battery incidents malformed")
        for camera, value in raw.items():
            if not isinstance(value, dict) or value.get("camera") != camera:
                raise ValueError("battery incident malformed")
            try:
                item = BatteryIncident(**value)
            except TypeError as exc:
                raise ValueError("battery incident fields") from exc
            if not item.valid(now):
                raise ValueError("battery incident invalid")
            policy.incidents[camera] = item
        closed = data.get("closed", [])
        if not isinstance(closed, list):
            raise ValueError("battery history malformed")
        policy.closed = [c for c in closed if isinstance(c, dict) and isinstance(c.get("camera"), str)
                         and isinstance(c.get("outcome"), str) and _finite(c.get("at"))][-MAX_CLOSED:]
        return policy
