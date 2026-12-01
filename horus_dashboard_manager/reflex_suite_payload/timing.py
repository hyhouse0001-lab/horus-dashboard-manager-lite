"""Bounded REFLEX timing ledger. No image data, credentials, or device identifiers."""
from datetime import datetime, timezone
import math
import time
from uuid import uuid4

LIMIT = 128
TTL = 7 * 86400
REPORT_TTL = 60
STAGES = ("kiosk_receipt", "gallery_dismissed", "background_selected", "home_rendered", "first_paint", "advancing_frame")
OUTCOMES = ("visible_live", "suppressed", "no_playback", "preempted", "timeout", "hidden", "stale")
REASONS = ("gallery_home", "home", "ineligible", "playback_unavailable", "higher_priority", "not_home", "hidden", "deadline", "preempted", "draw_failed", "disconnected", "no_receipt", "none")

def finite(value, minimum=0, maximum=60000):
    return type(value) in (int, float) and math.isfinite(value) and minimum <= value <= maximum

def utc(at):
    return datetime.fromtimestamp(at, timezone.utc).isoformat()

class Ledger:
    def __init__(self, saved=None):
        self.rows = []
        if isinstance(saved, dict) and isinstance(saved.get("rows"), list):
            self.rows = [r for r in saved["rows"] if isinstance(r, dict)
                         and isinstance(r.get("id"), str) and len(r["id"]) == 32
                         and finite(r.get("received_epoch"), 0, time.time()+5)
                         and type(r.get("synthetic")) is bool][-LIMIT:]
            # Monotonic timestamps never survive a Core restart.
            for r in self.rows:
                if r.get("status") == "pending":
                    r.update(status="timeout", reason="no_receipt")
        self.prune()

    def prune(self, now=None):
        now = time.time() if now is None else now
        self.rows = [r for r in self.rows if now-r["received_epoch"] <= TTL][-LIMIT:]

    def begin(self, *, at, received, detector, synthetic=False, sample_at=None, decision_at=None, received_mono=None):
        row = {"id":uuid4().hex, "synthetic":synthetic, "detector":detector,
               "detected_at":utc(at), "received_at":utc(received), "received_epoch":received,
               "sample_at":utc(sample_at) if sample_at is not None else None,
               "decision_at":utc(decision_at) if decision_at is not None else None,
               "received_mono_ms":round(received_mono*1000,3) if received_mono is not None else None,
               "published_at":None, "publish_delay_ms":None, "status":"pending", "reason":"none"}
        self.rows.append(row)
        self.prune(received)
        return row

    def publish(self, row, now, mono):
        row["published_at"] = utc(now)
        row["publish_delay_ms"] = round(mono*1000-row["received_mono_ms"],3) if row["received_mono_ms"] is not None else None

    def expire(self, now=None):
        now = time.time() if now is None else now
        changed = False
        for row in self.rows:
            if row["status"] == "pending" and now-row["received_epoch"] > REPORT_TTL:
                row.update(status="timeout", reason="no_receipt")
                changed = True
        prior = len(self.rows)
        self.prune(now)
        return changed or len(self.rows) != prior

    def report(self, data, now, mono):
        if not isinstance(data, dict) or data.get("status") not in OUTCOMES or data.get("reason") not in REASONS:
            raise ValueError("Invalid timing outcome")
        row = next((r for r in self.rows if r["id"] == data.get("event_id")), None)
        if row is None or row["status"] != "pending" or not 0 <= now-row["received_epoch"] <= REPORT_TTL:
            raise ValueError("Unknown, completed or expired correlation ID")
        stages = data.get("stages")
        if not isinstance(stages, dict) or set(stages)-set(STAGES) or "kiosk_receipt" not in stages:
            raise ValueError("Invalid timing stages")
        if any(not finite(v) for v in stages.values()) or stages["kiosk_receipt"] != 0:
            raise ValueError("Invalid relative monotonic timing")
        if data["status"] == "visible_live":
            required = ("background_selected", "home_rendered", "first_paint", "advancing_frame")
            if any(k not in stages for k in required) or any(stages[a]>stages[b] for a,b in zip(required,required[1:])):
                raise ValueError("Visible frame evidence incomplete or unordered")
        row["stages_ms"] = {k:round(v,3) for k,v in stages.items()}
        row["status"],row["reason"] = data["status"],data["reason"]
        row["ack_received_at"] = utc(now)
        row["ack_round_trip_ms"] = round(mono*1000-row["received_mono_ms"],3) if row["received_mono_ms"] is not None else None
        # Clock-probe values are browser estimates, explicitly not physical display scanout.
        clock=data.get("clock")
        row["clock"]=None
        row["server_to_visible_ms"]=None
        row["detected_to_visible_ms"]=None
        if isinstance(clock,dict) and finite(clock.get("rtt_ms"),0,5000) and finite(clock.get("offset_ms"),-86400000,86400000) and finite(clock.get("receipt_wall_ms"),0,now*1000+86400000):
            uncertainty=clock["rtt_ms"]/2
            row["clock"]={"offset_ms":round(clock["offset_ms"],3),"uncertainty_ms":round(uncertainty,3),"method":"client midpoint; browser estimate"}
            if row["status"]=="visible_live":
                visible=clock["receipt_wall_ms"]+clock["offset_ms"]+stages["advancing_frame"]
                server_ms=visible-row["received_epoch"]*1000
                if -uncertainty<=server_ms<=REPORT_TTL*1000:
                    row["server_to_visible_ms"]=round(server_ms,3)
                    detection=datetime.fromisoformat(row["detected_at"]).timestamp()*1000
                    row["detected_to_visible_ms"]=round(visible-detection,3)
        return row

    def snapshot(self):
        return {"rows":self.rows[-LIMIT:]}

    def latest(self, synthetic):
        return next((r for r in reversed(self.rows) if r["synthetic"] is synthetic), None)
