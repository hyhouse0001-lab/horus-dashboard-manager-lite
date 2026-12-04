"""PROJECT VERITAS — Background Activity diagnostics for the Dashboard Manager (read-only).

Pure rendering and export helpers. Data comes only from the read-only Home Assistant
actions horus_background.get_summary / get_history / get_reconciliation; this module
never touches cameras, streams or the dashboard. Zero JavaScript (CSP-compatible).
Colours follow the existing HORUS palette: boxwood = confirmed success, lantern =
degraded or unverified, signal = confirmed failure, slate = legitimate suppression.
"""
import csv
import html
import io
import json
import re
from datetime import datetime, timezone

WINDOWS = {"1h": 1, "24h": 24, "7d": 168, "30d": 720}
CAMERAS = ("doorbell", "back", "side", "drivel", "driver", "cellar", "backhouse", "fronthouse", "heru", "front")
CAMERA_NAMES = {"doorbell": "Front door bell", "back": "Back door", "side": "Side of house", "drivel": "Driveway 1",
                "driver": "Driveway 2", "cellar": "Cellar doors", "backhouse": "Back of house", "fronthouse": "Front of house",
                "heru": "Heru (Nanit)", "front": "Reolink front"}
_CLIENT = re.compile(r"^[a-z0-9-]{4,40}$")
_ROUTE = re.compile(r"^/background_(1h|24h|7d|30d)_([a-z]+|all)_([a-z0-9-]{4,40}|all)$")
_EXPORT = re.compile(r"^/background-export_(1h|24h|7d|30d)_([a-z]+|all)_([a-z0-9-]{4,40}|all)\.(json|csv)$")
COLOR = {"green": "var(--boxwood)", "amber": "var(--lantern)", "red": "var(--signal)", "gray": "var(--slate)"}
OUTCOME_COLOR = {"displayed": "green", "tile_only": "amber", "in_progress": "amber", "no_display_report": "amber",
                 "unprocessed": "red", "failed": "red", "frozen": "red", "rejected": "amber",
                 "suppressed": "gray", "suppressed_on_client": "gray"}
SEVERITY_COLOR = {"red": "red", "amber": "amber", "gray": "gray", "info": "gray"}


def parse_route(path):
    """Returns (window, camera|None, client|None) or None for anything not exactly valid."""
    m = _ROUTE.match(path)
    if not m:
        return None
    win, cam, client = m.groups()
    if cam != "all" and cam not in CAMERAS:
        return None
    return win, None if cam == "all" else cam, None if client == "all" else client


def parse_export(path):
    m = _EXPORT.match(path)
    if not m:
        return None
    win, cam, client, fmt = m.groups()
    if cam != "all" and cam not in CAMERAS:
        return None
    return win, None if cam == "all" else cam, None if client == "all" else client, fmt


def route(win, cam=None, client=None):
    return "background_%s_%s_%s" % (win, cam or "all", client or "all")


def query(win, cam=None, client=None):
    data = {"hours": WINDOWS[win]}
    if cam:
        data["camera"] = cam
    if client:
        data["client"] = client
    return data


def ts(value):
    if not isinstance(value, (int, float)):
        return "—"
    return datetime.fromtimestamp(value, timezone.utc).astimezone().strftime("%b %d %H:%M:%S")


def sec(value):
    return "—" if not isinstance(value, (int, float)) else ("%.2f s" % value if value < 10 else "%.1f s" % value)


def dot(color, text):
    return ('<span style="display:inline-flex;align-items:center;gap:7px"><span style="width:9px;height:9px;border-radius:50%;'
            'background:' + COLOR[color] + ';flex:none"></span>' + html.escape(str(text)) + '</span>')


def _link(href, label, active=False):
    return ('<a class="control ' + ("primary" if active else "secondary") + '" style="padding:6px 12px;font-size:13px" href="'
            + html.escape(href, quote=True) + '">' + html.escape(label) + '</a>')


def filters(win, cam, client, clients):
    out = '<div class="actions" style="flex-wrap:wrap;gap:8px">'
    out += "".join(_link(route(w, cam, client), w, w == win) for w in WINDOWS) + "</div>"
    out += '<div class="actions" style="flex-wrap:wrap;gap:6px">' + _link(route(win, None, client), "All cameras", cam is None)
    out += "".join(_link(route(win, c, client), CAMERA_NAMES[c], c == cam) for c in CAMERAS) + "</div>"
    ids = [c.get("client_id") for c in clients or () if isinstance(c, dict) and _CLIENT.match(str(c.get("client_id") or ""))]
    out += '<div class="actions" style="flex-wrap:wrap;gap:6px">' + _link(route(win, cam, None), "All devices", client is None)
    out += "".join(_link(route(win, cam, i), i, i == client) for i in ids[:12]) + "</div>"
    return out


def tile(label, value, color):
    return ('<div style="border:1px solid var(--hair);border-radius:14px;padding:10px 14px;min-width:120px">'
            '<div class="muted" style="font-size:12px">' + html.escape(label) + '</div><div style="font-size:22px;color:'
            + COLOR[color] + '">' + html.escape(str(value)) + '</div></div>')


def render(summary, history, reconciliation, win, cam, client, csrf_form):
    """Full Background Activity page body. Never raises on partial data."""
    s = summary or {}
    rec = reconciliation or {}
    out = '<div class="module"><h2>Background Activity — PROJECT VERITAS</h2>'
    out += ('<p class="muted">What actually appeared as the Home background: independent provider records, Home Assistant '
            'receipt, the HORUS decision and each device\'s display report (first advancing frame). Read-only.</p>')
    out += filters(win, cam, client, s.get("clients"))
    out += '<div style="display:flex;flex-wrap:wrap;gap:10px;margin:14px 0">'
    src = s.get("source_events") or {}
    out += tile("Provider records", sum(v for v in src.values() if isinstance(v, int)), "gray")
    out += tile("HA receipts", s.get("ha_received", 0), "gray")
    out += tile("Confirmed promotions", s.get("promotions_confirmed", 0), "green")
    out += tile("Failed / frozen", s.get("failed", 0), "red" if s.get("failed") else "green")
    out += tile("Unmatched provider records", s.get("missing_from_ha", 0), "amber" if s.get("missing_from_ha") else "gray")
    out += tile("Legitimate suppressions", s.get("suppressed", 0), "gray")
    out += tile("No display report", s.get("no_display_report", 0), "amber" if s.get("no_display_report") else "green")
    out += tile("Gallery / default", "%s / %s" % (s.get("gallery_transitions", 0), s.get("default_restorations", 0)), "gray")
    out += "</div>"
    out += ('<p class="muted" style="font-size:13px">Real events: ' + html.escape(str(s.get("real_events", 0)))
            + ' · synthetic test events: ' + html.escape(str(s.get("synthetic_events", 0))) + '</p>')
    # latency
    lat = s.get("latency") or {}
    out += '<h3>Display latency</h3><p class="muted">Uncalibrated client/server clocks are not subtracted. Client transition uses one browser clock; blank cross-clock values are unverified, not zero.</p><table style="width:100%;font-size:14px"><tr>'
    out += "".join("<th style='text-align:left'>" + h + "</th>" for h in ("Source", "Count", "Average", "Median", "P95", "Maximum")) + "</tr>"
    for name in ("blink", "heru", "reolink", "all", "client_transition"):
        row = lat.get(name) or {}
        out += ("<tr><td>" + html.escape(name) + "</td><td>" + html.escape(str(row.get("count", 0))) + "</td><td>" + sec(row.get("avg_s"))
                + "</td><td>" + sec(row.get("median_s")) + "</td><td>" + sec(row.get("p95_s")) + "</td><td>" + sec(row.get("max_s")) + "</td></tr>")
    out += "</table>"
    # reconciliation
    status = rec.get("status") or "never_run"
    color = {"reconciled": "green", "issues": "red", "incomplete": "amber", "unavailable": "amber"}.get(status, "amber")
    out += '<h3>Reconciliation</h3><p class="muted">Blink compares independently recorded media clips, not every raw PIR trigger. The last few minutes remain provisional until the motion and reporting window settles.</p><p>' + dot(color, status) + ' · last run ' + html.escape(ts(rec.get("finished")))
    out += ' · window ' + html.escape(ts(rec.get("window_start"))) + ' – ' + html.escape(ts(rec.get("window_end"))) + '</p>'
    cov = rec.get("coverage") or {}
    if cov:
        out += '<ul style="margin:0 0 8px 18px;font-size:14px">'
        for name, c in cov.items():
            st = (c or {}).get("status")
            out += "<li>" + dot("green" if st == "ok" else "amber", "%s: %s" % (name, st)) + ' <span class="muted">' + html.escape(str((c or {}).get("detail") or "")) + "</span></li>"
        out += "</ul>"
    if status in ("incomplete", "unavailable", "never_run"):
        out += ('<p style="color:var(--lantern);font-size:14px">Not reconciled: a successful reconciliation requires Blink\'s '
                'independent history and active kiosk display telemetry. Home Assistant data alone never counts.</p>')
    out += csrf_form
    findings = [f for f in rec.get("findings") or () if isinstance(f, dict)]
    if findings:
        out += '<h3>Findings</h3><ul style="margin:0 0 8px 18px;font-size:14px">'
        for f in findings[:60]:
            out += "<li>" + dot(SEVERITY_COLOR.get(f.get("severity"), "amber"), f.get("kind")) + ' <span class="muted">' + html.escape(str(f.get("detail") or "")) + "</span></li>"
        out += "</ul>"
    incidents = [i for i in rec.get("incidents") or () if isinstance(i, dict) and i.get("status") in ("new", "ongoing")]
    if incidents:
        out += '<h3>Open incidents</h3><ul style="margin:0 0 8px 18px;font-size:14px">'
        for i in incidents[:20]:
            out += "<li>" + dot("red" if i.get("severity") == "red" else "amber", "%s · %s" % (i.get("status"), i.get("kind"))) + ' <span class="muted">' + html.escape(
                "%s ×%s since %s" % (i.get("detail") or "", i.get("occurrences"), ts(i.get("first_seen")))) + "</span></li>"
        out += "</ul>"
    # history
    events = [e for e in (history or {}).get("events") or () if isinstance(e, dict)]
    out += '<h3>Chronological history</h3>'
    if not events:
        out += '<p class="muted">No motion events in this window.</p>'
    else:
        out += '<table style="width:100%;font-size:13px"><tr>' + "".join("<th style='text-align:left'>" + h + "</th>" for h in (
            "Received", "Camera", "Source", "Decision", "Outcome", "Latency", "Device", "Provider match")) + "</tr>"
        for e in events[-200:][::-1]:
            outcome = e.get("final_outcome")
            out += ("<tr><td>" + html.escape(ts(e.get("ha_received_at"))) + "</td><td>" + html.escape(CAMERA_NAMES.get(e.get("camera_key"), str(e.get("camera_key"))))
                    + ("" if not e.get("synthetic") else ' <span class="muted">(synthetic)</span>') + "</td><td>" + html.escape(str(e.get("event_source")))
                    + "</td><td>" + html.escape(str(e.get("horus_outcome")) + (" — " + str(e.get("suppression_reason")) if e.get("suppression_reason") else ""))
                    + "</td><td>" + dot(OUTCOME_COLOR.get(outcome, "gray" if outcome == "source_only" else "amber"), outcome) + "</td><td>" + (sec(e.get("display_latency_s")) if e.get("display_latency_s") is not None else (sec(e.get("client_transition_latency_s")) + " (client)" if e.get("client_transition_latency_s") is not None else "—"))
                    + "</td><td>" + html.escape(str(e.get("client_device") or "—")) + "</td><td>" + html.escape(str(e.get("source_reconciliation"))) + "</td></tr>")
        out += "</table>"
        if (history or {}).get("next_offset") is not None:
            out += '<p class="muted">Showing the latest %d of %s events; use Export for the full window.</p>' % (min(200, len(events)), html.escape(str(history.get("total"))))
    backgrounds = [b for b in (history or {}).get("backgrounds") or () if isinstance(b, dict)]
    if backgrounds:
        out += '<h3>Gallery and default background</h3><table style="width:100%;font-size:13px"><tr>' + "".join(
            "<th style='text-align:left'>" + h + "</th>" for h in ("Start", "Kind", "Device", "Outcome", "Previous", "Next")) + "</tr>"
        for b in backgrounds[-80:][::-1]:
            good = b.get("outcome") == "confirmed"
            out += ("<tr><td>" + html.escape(ts(b.get("requested_at"))) + "</td><td>" + html.escape(str(b.get("kind"))) + "</td><td>"
                    + html.escape(str(b.get("client_id"))) + "</td><td>" + dot("green" if good else "red" if b.get("outcome") in ("frozen", "failed") else "amber", b.get("outcome"))
                    + "</td><td>" + html.escape(str(b.get("previous_bg") or "—")) + "</td><td>" + html.escape(str(b.get("next_bg") or "—")) + "</td></tr>")
        out += "</table>"
    exp = "background-export_%s_%s_%s" % (win, cam or "all", client or "all")
    out += ('<div class="actions" style="margin-top:14px">' + _link(exp + ".json", "Export JSON") + _link(exp + ".csv", "Export CSV")
            + _link("operational", "Operational controls") + "</div></div>")
    return out


EXPORT_COLUMNS = ("event_id", "camera_name", "camera_key", "entity", "event_source", "synthetic", "source_motion_at", "ha_received_at",
                  "horus_processed_at", "horus_outcome", "suppression_reason", "background_transition_at", "first_advancing_frame_at",
                  "playback_duration_s", "previous_background", "subsequent_background", "client_device", "client_kind",
                  "final_outcome", "end_to_end_latency_s", "display_latency_s", "client_transition_latency_s", "display_latency_upper_bound_s", "cross_clock_latency_status", "source_reconciliation", "source_ref")


def export(events, backgrounds, fmt, meta):
    if fmt == "json":
        return json.dumps({**meta, "events": events, "backgrounds": backgrounds}, indent=1, sort_keys=True).encode("utf-8"), "application/json"
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(EXPORT_COLUMNS)
    for e in events:
        w.writerow(["" if e.get(c) is None else e.get(c) for c in EXPORT_COLUMNS])
    return buf.getvalue().encode("utf-8"), "text/csv; charset=utf-8"
