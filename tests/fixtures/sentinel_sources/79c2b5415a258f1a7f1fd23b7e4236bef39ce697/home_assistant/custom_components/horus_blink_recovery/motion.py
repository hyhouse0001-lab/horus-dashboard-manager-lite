"""Project SENTINEL Standby: one shared record of active Blink motion (pure, no HA imports).

Blink publishes motion *start* notifications only (receiver event
``horus_blink_motion_observed``); there is no native motion-clear. An episode
therefore ends by a bounded, documented inactivity expiry:

* HOLD_S after the most recent accepted motion notification for that camera, or
* MAX_S after the episode started, whichever comes first. After a MAX_S expiry
  the camera is in a quiet period (REARM_S, doubling for each consecutive
  MAX_S episode up to REARM_MAX_S): notifications are recorded but do not start
  a new automatic episode. Continuous motion such as a tree or rain therefore
  converges to at most MAX_S / (MAX_S + REARM_MAX_S) (~8 %) live time instead
  of holding a battery camera live. An episode that ends by inactivity resets
  the escalation.

Every client (kiosk, iPhone, iPad) reads the same published record, so mode
changes, clears, reconnects and page reloads are synchronised and no client
keeps its own timers. Nothing here wakes or polls a camera.
"""
import re

HOLD_S = 45.0        # inactivity expiry after the latest notification
MAX_S = 300.0        # longest automatic episode
REARM_S = 120.0      # first quiet period after a MAX_S expiry
REARM_MAX_S = 3600.0 # escalation cap for consecutive MAX_S episodes
MAX_RECEIPT_AGE = 30.0
MAX_OCCURRED_AGE = 60.0
FUTURE_SKEW = 5.0
SEEN_LIMIT = 256
HISTORY = 20
_EVENT_ID = re.compile(r"^[a-f0-9]{64}$")

# Receiver camera keys (horus_blink_event_receiver.MOTION_CAMERAS) -> Blink Live View entities.
KEYS = {
    "doorbell": "camera.front_of_house_front_door_bell_live",
    "back": "camera.back_of_house_back_door_live",
    "side": "camera.side_of_the_house_side_of_house_2",
    "drivel": "camera.driveway_driveway_1_live",
    "driver": "camera.driveway_driveway_2_live",
    "cellar": "camera.cellar_doors_cellar_doors_live",
    "backhouse": "camera.back_of_house_back_of_house",
    "fronthouse": "camera.front_of_house_front_of_house_live",
}


def _epoch(value):
    if not isinstance(value, str):
        return None
    try:
        from datetime import datetime
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (ValueError, OverflowError):
        return None
    return parsed.timestamp() if parsed.tzinfo is not None else None


class MotionTracker:
    """Accept, deduplicate and expire Blink motion episodes.

    ``eligible(entity)`` is supplied by the watcher and returns None when the
    camera may be promoted, or a short reason string when it may not
    (mode off, confirmed offline, health hold).
    """

    def __init__(self):
        self.active = {}          # key -> episode dict
        self.rearm_until = {}     # key -> wall time
        self.storm = {}           # key -> consecutive MAX_S episodes
        self.seen = {}            # event_id -> wall time (bounded, insertion ordered)
        self.history = []
        self.counts = {"accepted": 0, "extended": 0, "duplicate": 0, "stale": 0, "invalid": 0,
                       "ineligible": 0, "quiet_period": 0, "expired": 0, "max_duration": 0, "cleared": 0}

    # ------------------------------------------------------------------ input
    def _note(self, key, event_id, outcome, now):
        self.counts[outcome] = self.counts.get(outcome, 0) + 1
        self.history.append({"key": key, "event_id": (event_id or "")[:12], "outcome": outcome, "at": round(now, 3)})
        del self.history[:-HISTORY]
        return outcome

    def observe(self, data, now, eligible):
        """Returns the outcome string; mutates state only for accepted/extended."""
        if not isinstance(data, dict) or data.get("source") != "blink_live_events":
            return self._note(None, None, "invalid", now)
        key, event_id = data.get("key"), data.get("event_id")
        if key not in KEYS or not isinstance(event_id, str) or not _EVENT_ID.match(event_id):
            return self._note(key if key in KEYS else None, None, "invalid", now)
        if event_id in self.seen:
            return self._note(key, event_id, "duplicate", now)
        received, occurred = _epoch(data.get("received_at")), _epoch(data.get("occurred_at"))
        self.seen[event_id] = now
        while len(self.seen) > SEEN_LIMIT:
            self.seen.pop(next(iter(self.seen)))
        # Replayed, delayed or undated notifications are recorded, never promoted.
        if (received is None or occurred is None or not -FUTURE_SKEW <= now - received <= MAX_RECEIPT_AGE
                or not -FUTURE_SKEW <= now - occurred <= MAX_OCCURRED_AGE):
            return self._note(key, event_id, "stale", now)
        reason = eligible(KEYS[key])
        episode = self.active.get(key)
        if episode is not None and now >= episode["expires_at"]:
            # A late expiry timer never lets a finished episode be extended.
            self.expire(now)
            episode = self.active.get(key)
        if reason:
            if episode is not None:
                self._clear(key, "ineligible:" + reason, now)
            return self._note(key, event_id, "ineligible", now)
        occurred = min(occurred, now)
        if episode is not None:
            # Out-of-order notifications never move an episode backwards.
            if occurred > episode["last_motion_at"]:
                episode["last_motion_at"] = occurred
                episode["event_id"] = event_id
                episode["received_at"] = min(received, now)
                episode["signal_kind"] = data.get("signal_kind") if data.get("signal_kind") in ("early_motion", "description_fallback") else "unknown"
            episode["expires_at"] = min(episode["started_at"] + MAX_S, max(episode["expires_at"], occurred + HOLD_S))
            episode["events"] += 1
            return self._note(key, event_id, "extended", now)
        if now < self.rearm_until.get(key, 0):
            return self._note(key, event_id, "quiet_period", now)
        # A late-delivered notification still gets a full hold from its receipt, so the camera has
        # time to verify live frames; arbitration keeps using the true occurrence time.
        anchor = max(occurred, min(received, now))
        self.active[key] = {"entity": KEYS[key], "event_id": event_id, "started_at": occurred,
                            "last_motion_at": occurred, "expires_at": min(occurred + MAX_S, anchor + HOLD_S),
                            "events": 1, "received_at": min(received, now),
                            "signal_kind": data.get("signal_kind") if data.get("signal_kind") in ("early_motion", "description_fallback") else "unknown"}
        return self._note(key, event_id, "accepted", now)

    # ---------------------------------------------------------------- expiry
    def _clear(self, key, reason, now):
        episode = self.active.pop(key, None)
        if episode is None:
            return None
        if reason == "max_duration":
            self.storm[key] = self.storm.get(key, 0) + 1
            self.rearm_until[key] = now + min(REARM_MAX_S, REARM_S * 2 ** (self.storm[key] - 1))
        elif reason == "inactivity":
            self.storm.pop(key, None)
        self.counts["cleared"] += 1
        self.history.append({"key": key, "event_id": episode["event_id"][:12], "outcome": "clear:" + reason,
                             "at": round(now, 3), "duration_s": round(now - episode["started_at"], 1)})
        del self.history[:-HISTORY]
        return episode

    def expire(self, now):
        """Clear every episode past its deadline. Returns cleared keys."""
        cleared = []
        for key, episode in tuple(self.active.items()):
            if now >= episode["expires_at"]:
                capped = episode["expires_at"] >= episode["started_at"] + MAX_S - 1e-6
                self.counts["max_duration" if capped else "expired"] += 1
                self._clear(key, "max_duration" if capped else "inactivity", now)
                cleared.append(key)
        return cleared

    def revalidate(self, now, eligible):
        """Drop episodes whose camera lost eligibility (mode off, offline, held)."""
        cleared = []
        for key, episode in tuple(self.active.items()):
            reason = eligible(episode["entity"])
            if reason:
                self._clear(key, "ineligible:" + reason, now)
                cleared.append(key)
        return cleared

    def clear_all(self, reason, now):
        return [key for key in tuple(self.active) if self._clear(key, reason, now)]

    def next_deadline(self):
        return min((e["expires_at"] for e in self.active.values()), default=None)

    # --------------------------------------------------------------- publish
    def snapshot(self, now):
        return {
            # Full id (64 hex) so dashboard display reports correlate exactly in the VERITAS ledger.
            "cameras": {key: {"entity": e["entity"], "event_id": e["event_id"],
                              "started_at": round(e["started_at"], 3), "last_motion_at": round(e["last_motion_at"], 3),
                              "expires_at": round(e["expires_at"], 3), "events": e["events"],
                              "received_at": round(e.get("received_at", e["started_at"]), 3),
                              "signal_kind": e.get("signal_kind", "unknown"),
                              "clear": "inactivity_expiry"} for key, e in self.active.items()},
            "quiet_until": {k: round(v, 3) for k, v in self.rearm_until.items() if v > now},
            "hold_s": HOLD_S, "max_s": MAX_S, "rearm_s": REARM_S, "rearm_max_s": REARM_MAX_S,
            "continuous_motion": {k: v for k, v in self.storm.items() if v},
            "counts": dict(self.counts), "recent": list(self.history[-10:]),
        }


class PromotionTrial:
    """One bounded manual Blink backdrop test, isolated from real motion counters.

    Start-up is limited to 30 seconds. An authorized advancing-frame report
    grants a one-time 15-second display hold, never beyond 45 seconds total.
    Tests never enter MotionTracker.active, its replay cache or storm budget.
    """
    STARTUP_S = 30.0
    DISPLAY_S = 15.0
    MAX_S = 45.0
    COOLDOWN_S = 15.0

    def __init__(self):
        self.active = None
        self.last = None
        self.blocked_until = 0.0

    def begin(self, key, now, eligible, real_active):
        import secrets
        if key not in KEYS:
            raise ValueError("Unknown Blink camera")
        if self.active or now < self.blocked_until:
            raise ValueError("A test is active or cooling down")
        if real_active:
            raise ValueError("Genuine motion has priority")
        reason = eligible(KEYS[key])
        if reason:
            raise ValueError("Camera ineligible: " + reason)
        self.active = {"key": key, "entity": KEYS[key], "event_id": secrets.token_hex(32),
                       "started_at": now, "last_motion_at": now, "expires_at": now + self.STARTUP_S,
                       "events": 1, "synthetic": True, "clear": "test_expiry",
                       "first_frame_reported_at": None}
        return dict(self.active)

    def confirm(self, event_id, now):
        e = self.active
        if not e or e["event_id"] != event_id or e["first_frame_reported_at"] is not None or now >= e["expires_at"]:
            return False
        e["first_frame_reported_at"] = now
        e["expires_at"] = min(e["started_at"] + self.MAX_S, now + self.DISPLAY_S)
        return True

    def finish(self, now, reason):
        if not self.active:
            return False
        e = self.active
        self.last = {**e, "ended_at": now, "outcome": reason}
        self.active = None
        self.blocked_until = now + self.COOLDOWN_S
        return True

    def expire(self, now):
        if self.active and now >= self.active["expires_at"]:
            return self.finish(now, "display_reported" if self.active["first_frame_reported_at"] is not None else "display_unverified")
        return False

    def deadline(self):
        return self.active["expires_at"] if self.active else None

    def status(self):
        return {"active": dict(self.active) if self.active else None, "last": dict(self.last) if self.last else None}
