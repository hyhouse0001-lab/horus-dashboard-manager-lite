"""Cloud/local Nanit motion arbitration (horus_nanit_motion 1.3.0). Pure logic, no I/O.

REFLEX (local decode of the existing relay) stays the preferred low-latency detector. Every
Nanit cloud MOTION message (already fetched by the Nanit integration's own 30 s poll; HORUS adds
no requests) is judged individually and always gets an explicit, recorded outcome:

  published_fallback   no REFLEX event within MATCH_S of the cloud timestamp -> published as a
                       'cloud' event (reason: reflex_not_ready or reflex_no_detection)
  duplicate_of_local   a real REFLEX event lies within MATCH_S -> not published again (the
                       matched REFLEX event id is recorded), so one motion is never two promotions
  stale                older than FRESH_S when first seen (e.g. during a restart gap); never
                       published because the dashboard would not promote it, but recorded
  startup_seed         present at the very first observation with no persisted cursor; recorded,
                       never replayed

Earlier versions (<= 1.2.1) dropped cloud motion silently whenever REFLEX was healthy, kept only
the newest of several events in one poll, and lost motion across restarts.
"""
import math
import time
from collections import deque

MATCH_S = 30.0       # cloud <-> REFLEX same-motion window (cloud lags by up to one 30 s poll)
FRESH_S = 90.0       # dashboard accepts detected->received <= 90 s (guardianNanitReport)
SEEN_MAX = 400       # processed cloud event keys remembered (cloud keeps ~300 s of events)
LOCAL_KEEP_S = 600.0
DECISIONS_MAX = 40


def cloud_events(events, now):
    """[(key, timestamp)] for every valid MOTION message, oldest first."""
    out = []
    for e in events if isinstance(events, (list, tuple)) else ():
        ts = getattr(e, "timestamp", None)
        if (str(getattr(e, "event_type", "")).upper() == "MOTION" and type(ts) in (int, float)
                and math.isfinite(ts) and 0 < ts <= now + 5):
            ident = getattr(e, "id", None)
            out.append(("id:%s" % ident if ident is not None else "ts:%.3f" % ts, float(ts)))
    return sorted(out, key=lambda x: x[1])


class Arbiter:
    def __init__(self, saved=None, started=None):
        saved = saved if isinstance(saved, dict) else {}
        self.started = time.time() if started is None else started   # this observer's start (Core start)
        cursor = saved.get("cursor")
        self.cursor = float(cursor) if type(cursor) in (int, float) and math.isfinite(cursor) else None
        self.seen = deque((k for k in saved.get("seen", []) if isinstance(k, str)), maxlen=SEEN_MAX)
        self._seen_set = set(self.seen)
        self.local = deque(maxlen=512)            # (detected_at, event_id) of real REFLEX events
        self.decisions = deque(maxlen=DECISIONS_MAX)
        counts = saved.get("counts") if isinstance(saved.get("counts"), dict) else {}
        self.counts = {k: int(counts.get(k, 0)) for k in
                       ("published_fallback", "duplicate_of_local", "stale", "startup_seed", "reflex_missed")}

    def snapshot(self):
        return {"cursor": self.cursor, "seen": list(self.seen), "counts": dict(self.counts)}

    def note_local(self, at, event_id, now):
        self.local.append((float(at), event_id))
        while self.local and now - self.local[0][0] > LOCAL_KEEP_S:
            self.local.popleft()

    def _match(self, at):
        best = None
        for t, ident in self.local:
            d = abs(t - at)
            if d <= MATCH_S and (best is None or d < best[0]):
                best = (d, ident, t)
        return best

    def _remember(self, key):
        if len(self.seen) == self.seen.maxlen:
            self._seen_set.discard(self.seen[0])
        self.seen.append(key)
        self._seen_set.add(key)

    def judge(self, events, now, local_ready):
        """Returns [(timestamp, decision)] to publish, oldest first; records every decision."""
        found = cloud_events(events, now)
        first = self.cursor is None
        out = []
        for key, at in found:
            if key in self._seen_set:
                continue
            self._remember(key)
            age = now - at
            if first:
                outcome, reason, match = "startup_seed", "no_persisted_cursor", None
            elif age > FRESH_S:
                # Happened before this observer started: HORUS was down (restart gap). Otherwise the
                # cloud delivered it late. Recorded either way, never replayed.
                outcome = "stale"
                reason = "restart_gap" if at < self.started else "cloud_report_too_late"
                match = None
            else:
                m = self._match(at)
                if m is not None:
                    outcome, reason, match = "duplicate_of_local", "reflex_detected_same_motion", m
                else:
                    outcome = "published_fallback"
                    reason = "reflex_no_detection" if local_ready else "reflex_not_ready"
                    match = None
            self.counts[outcome] += 1
            if outcome == "published_fallback" and local_ready:
                self.counts["reflex_missed"] += 1
            d = {"cloud_at": at, "seen_at": now, "age_s": round(age, 1), "outcome": outcome, "reason": reason,
                 "matched_event_id": match[1] if match else None,
                 "matched_offset_s": round(match[2] - at, 1) if match else None}
            self.decisions.append(d)
            if outcome == "published_fallback":
                out.append((at, d))
        if found:
            newest = found[-1][1]
            self.cursor = newest if self.cursor is None else max(self.cursor, newest)
        return out
