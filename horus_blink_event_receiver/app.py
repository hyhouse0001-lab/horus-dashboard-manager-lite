"""Isolated upstream Blink receiver with an owner-only ingress setup and a fixed HA action."""
import base64
import hashlib
import html
import json
import os
import secrets
import signal
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
import uuid
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

DATA = Path("/data/horus-blink")
SCRIPT = "script.horus_doorbell_live_view"
HA = "http://supervisor/core/api"
INGRESS_PROXY = "172.30.32.2"
DUMMY = "http://127.0.0.1/api/webhook/horus-internal"
MAX_AGE = 30
DUPLICATE_SECONDS = 8

def epoch(value):
    if not isinstance(value, str):
        return None
    try:
        d = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return d.timestamp() if d.tzinfo is not None else None
    except (ValueError, OverflowError):
        return None

def eligible(event, now):
    if not isinstance(event, dict):
        return False
    if (event.get("schema_version") != 1 or event.get("source") != "blink_live_events"
            or event.get("classification") != "doorbell_press" or event.get("event_type") != "button_press"):
        return False
    key = event.get("event_id")
    if not isinstance(key, str) or len(key) != 64 or any(c not in "0123456789abcdef" for c in key):
        return False
    name = event.get("camera_name")
    # This household has one Blink doorbell. Some ring messages omit camera_name.
    if name is not None and (not isinstance(name, str) or name.strip().casefold() not in ("", "front door bell")):
        return False
    received = epoch(event.get("received_at"))
    if received is None or not -5 <= now - received <= MAX_AGE:
        return False
    for field in ("provider_timestamp", "created_at"):
        if event.get(field):
            parsed = epoch(event[field])
            if parsed is not None and not -5 <= now - parsed <= MAX_AGE:
                return False
            if field == "provider_timestamp" and parsed is None:
                return False
    return True

def ha_request(path, data=None):
    token = os.environ.get("SUPERVISOR_TOKEN")
    if not token:
        raise OSError("HA token unavailable")
    request = urllib.request.Request(HA + path,
        data=None if data is None else json.dumps(data).encode(),
        headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"},
        method="GET" if data is None else "POST")
    with urllib.request.urlopen(request, timeout=5) as response:
        return json.loads(response.read(65536))

def deliver(event, now=None, request=ha_request):
    now = time.time() if now is None else now
    if not eligible(event, now):
        return False
    state = request("/states/" + SCRIPT)
    if state.get("entity_id") != SCRIPT or state.get("state") not in ("on", "off"):
        raise OSError("Existing HORUS doorbell script unavailable")
    last = epoch(state.get("attributes", {}).get("last_triggered"))
    if state["state"] == "on" or (last is not None and -5 <= now - last < DUPLICATE_SECONDS):
        return False
    request("/services/script/turn_on", {"entity_id": SCRIPT})
    return True

# Observation only: no camera controls, no streaming calls, and no polling.
# Upstream receiver.capture.MOTION_TYPES: Outdoor 3/4 send cam2sm_motion, the doorbell and
# Mini Pan-Tilt send pir (category media), other models cloud_motion. Accept all of them.
MOTION_TYPES = ("pir", "cv_motion", "cam2sm_motion", "cloud_motion")
KEYS = ("doorbell", "back", "side", "drivel", "driver", "cellar", "backhouse", "fronthouse")
MOTION_CAMERAS = {
    "front door bell": "doorbell",
    "back door": "back",
    "side of house": "side",
    "side of house 2": "side",
    "driveway 1": "drivel",
    "driveway 2": "driver",
    "cellar doors": "cellar",
    "back of house": "backhouse",
    "front of house": "fronthouse",
}
STATS = DATA / "horus-motion-stats.json"
UNMAPPED_REPEAT = 600


def norm(value):
    """Case-, space- and punctuation-insensitive camera label."""
    if not isinstance(value, str):
        return None
    out = "".join(c if c.isalnum() else " " for c in value.casefold())
    return " ".join(out.split()) or None


def owner_map(raw=None):
    """Owner overrides from the add-on option camera_map: ["<Blink camera name or id>=<key>", ...]."""
    if raw is None:
        raw = os.environ.get("HORUS_CAMERA_MAP", "[]")
    try:
        items = json.loads(raw) if isinstance(raw, str) else raw
    except ValueError:
        return {}
    out = {}
    for item in items if isinstance(items, list) else []:
        if isinstance(item, str) and item.count("=") == 1:
            label, key = (x.strip() for x in item.split("="))
            if key in KEYS and norm(label):
                out[norm(label)] = key
    return out


def camera_key(event, overrides=None):
    """Exact owner override (camera id, then name) first, then the built-in name table."""
    overrides = owner_map() if overrides is None else overrides
    for label in (event.get("camera_id"), event.get("camera_name")):
        if norm(label) in overrides:
            return overrides[norm(label)]
    key = MOTION_CAMERAS.get(norm(event.get("camera_name")) or "")
    if key is None and event.get("camera_name") is None and event.get("camera_id") is None \
            and str(event.get("category") or "").casefold() == "media" and event.get("event_type") == "pir":
        # Doorbell PIR arrives as category=media/pir; like the press path, this household has one
        # Blink doorbell, so an unnamed media PIR is the doorbell.
        key = "doorbell"
    return key


def _iso(t):
    return datetime.fromtimestamp(t, timezone.utc).isoformat() if t is not None else None


class Stats:
    """Small private counters for the setup page (the listener runs in a child process)."""
    def __init__(self, path=None):
        self.path = path or STATS
        self.data = {"received": 0, "delivered": 0, "rejected": {}, "unmapped": {}, "last": None}

    def note(self, outcome, event, now, key=None, reason=None):
        d = self.data
        d["received"] += 1
        if outcome == "delivered":
            d["delivered"] += 1
        else:
            d["rejected"][reason] = d["rejected"].get(reason, 0) + 1
        d["last"] = {"at": _iso(now), "outcome": outcome, "reason": reason, "key": key,
                     "event_type": str(event.get("event_type"))[:40], "camera_name": str(event.get("camera_name"))[:60]}
        try:
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(d))
            tmp.replace(self.path)
        except OSError:
            pass


STATS_SINK = Stats()
_UNMAPPED_SENT = {}


def deliver_motion(event, now=None, request=ha_request, overrides=None, stats=None):
    now = time.time() if now is None else now
    stats = STATS_SINK if stats is None else stats
    if not isinstance(event, dict) or event.get("schema_version") != 1 or event.get("source") != "blink_live_events":
        return False
    if event.get("classification") != "camera_motion" or event.get("event_type") not in MOTION_TYPES:
        stats.note("rejected", event, now, reason="not_motion")
        return False
    identifier = event.get("event_id")
    received = epoch(event.get("received_at"))
    if not isinstance(identifier, str) or len(identifier) != 64 or any(c not in "0123456789abcdef" for c in identifier):
        stats.note("rejected", event, now, reason="malformed_id")
        return False
    if received is None or not -1 <= now - received <= MAX_AGE:
        stats.note("rejected", event, now, reason="stale_receipt")
        return False
    key = camera_key(event, overrides)
    if not key:
        # Never silent: one diagnostic HA event per unknown camera label per 10 minutes, so the
        # owner can add a camera_map entry. No camera or script is touched.
        label = (norm(event.get("camera_name")) or "", str(event.get("camera_id") or ""))
        stats.data["unmapped"][label[0] + "|" + label[1]] = stats.data["unmapped"].get(label[0] + "|" + label[1], 0) + 1
        stats.note("rejected", event, now, reason="unmapped_camera")
        if now - _UNMAPPED_SENT.get(label, 0) >= UNMAPPED_REPEAT:
            _UNMAPPED_SENT[label] = now
            request("/events/horus_blink_motion_unmapped", {
                "source": "blink_live_events", "event_id": identifier, "event_type": event.get("event_type"),
                "camera_name": str(event.get("camera_name"))[:80] if event.get("camera_name") is not None else None,
                "camera_id": str(event.get("camera_id"))[:80] if event.get("camera_id") is not None else None,
                "received_at": _iso(received)})
        return False
    created = epoch(event.get("created_at"))
    provider = epoch(event.get("provider_timestamp"))
    occurred = created if created is not None else provider
    # Missing or old provider time is observable but will not trigger the dashboard.
    request("/events/horus_blink_motion_observed", {
        "key": key, "source": "blink_live_events", "event_id": identifier,
        "event_type": event.get("event_type"),
        "received_at": _iso(received), "occurred_at": _iso(occurred),
        # Per-stage latency evidence (Blink, Google and HA clocks differ; see VERITAS bounds).
        "created_at": _iso(created), "provider_at": _iso(provider), "forwarded_at": _iso(time.time()),
    })
    stats.note("delivered", event, now, key=key)
    return True

class DirectDelivery:
    """Upstream worker calls this instead of a network webhook. No external listener."""
    def __init__(self, url, timeout_seconds=5):
        if url != DUMMY:
            raise ValueError("Only fixed internal bridge is allowed")
    def send(self, event):
        if isinstance(event, dict) and event.get("classification") == "camera_motion":
            if deliver_motion(event):
                print("HORUS Blink motion observation delivered", flush=True)
            return
        if deliver(event):
            print("HORUS front doorbell press delivered to existing script", flush=True)

def listen():
    from receiver.blink_live_events import ha_delivery, daemon
    ha_delivery.HomeAssistantWebhook = DirectDelivery
    os.environ["BLINK_LIVE_EVENTS_HA_WEBHOOK_URL"] = DUMMY
    daemon.listen(DATA)

def b64(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")

class Setup:
    def __init__(self):
        self.lock = threading.Lock()
        self.csrf = secrets.token_urlsafe(32)
        self.pending = None
        self.worker = None
        self.status = "Awaiting owner authorization"

    def ready(self):
        try:
            fcm = json.loads((DATA / "fcm-state.json").read_text())
            auth = json.loads((DATA / "blink-auth.json").read_text())
            return fcm.get("status") == "ready" and all(auth.get(k) for k in ("tier", "account_id", "client_id"))
        except (OSError, ValueError):
            return False

    def start(self):
        if not self.ready():
            return
        if self.worker and self.worker.poll() is None:
            return
        self.worker = subprocess.Popen([sys.executable, __file__, "listen"])
        self.status = "Receiver process started; physical event test still required"

    def stop(self):
        if self.worker and self.worker.poll() is None:
            self.worker.terminate()
            try:
                self.worker.wait(timeout=8)
            except subprocess.TimeoutExpired:
                self.worker.kill()
                self.worker.wait(timeout=3)
        self.worker = None

    def begin(self):
        from receiver.blink_live_events import blink_account as b
        from receiver.blink_live_events.fcm_registration import register_fcm
        self.pending = None
        self.stop()
        if not (DATA / "fcm-state.json").exists():
            register_fcm(None, DATA)
        hardware = str(uuid.uuid4()).upper()
        state = b64(secrets.token_bytes(32))
        verifier = b64(secrets.token_bytes(64))
        challenge = b64(hashlib.sha256(verifier.encode("ascii")).digest())
        url = b._authorization_url(hardware, state, challenge)
        self.pending = (hardware, state, verifier, time.monotonic() + 900, url)
        self.status = "Complete Blink sign-in in your browser"

    def complete(self, callback):
        from receiver.blink_live_events import blink_account as b
        from receiver.blink_live_events.state import atomic_json
        pending, self.pending = self.pending, None
        if pending is None or time.monotonic() > pending[3]:
            raise ValueError("Sign-in expired")
        hardware, state, verifier, _, _ = pending
        code = b._callback_code(callback, state)
        status, _, response = b._request("POST", b.OAUTH_TOKEN_URL,
            headers={"Accept": "application/json"}, form={
                "grant_type": "authorization_code", "redirect_uri": b.OAUTH_REDIRECT_URI,
                "code": code, "code_verifier": verifier, "client_id": b.OAUTH_CLIENT_ID})
        if status != 200:
            raise ValueError("Blink token exchange rejected")
        auth = {"format": 2, "hardware_id": hardware, "oauth_client_id": b.OAUTH_CLIENT_ID,
                **b._token_fields(b._json_object(response, "oauth_token_exchange"))}
        atomic_json(DATA / b.AUTH_STATE_NAME, auth)
        b.associate_fcm_token(DATA)
        self.start()

    def motion_summary(self):
        try:
            d = json.loads(STATS.read_text())
        except (OSError, ValueError):
            return "Motion pushes: none received since start."
        last = d.get("last") or {}
        unmapped = ", ".join(sorted(k.split("|")[0] or ("id " + k.split("|")[1]) for k in (d.get("unmapped") or {})))[:300]
        return ("Motion pushes received %d, delivered %d, rejected %s. Last: %s %s (%s)." % (
            d.get("received", 0), d.get("delivered", 0), json.dumps(d.get("rejected") or {}),
            last.get("at"), last.get("outcome"), last.get("reason") or last.get("key"))
            + (" Unmapped cameras: " + unmapped + ". Add camera_map entries in the app Configuration." if unmapped else ""))

    def view(self):
        if self.worker is not None and self.worker.poll() is not None:
            self.status = "Receiver stopped; see app logs or select Restart receiver"
        sign_in = ""
        if self.pending is not None and time.monotonic() < self.pending[3]:
            sign_in = ('<p><a target="_blank" rel="noopener noreferrer" href="' +
                       html.escape(self.pending[4], quote=True) + '">Open Blink secure sign-in</a></p>'
                       '<label>Full callback URL from Blink <input name="callback" type="password" '
                       'maxlength="2048" autocomplete="off"></label>'
                       '<button name="op" value="complete">Finish authorization</button>')
        return ('<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" '
                'content="width=device-width,initial-scale=1"><title>HORUS Blink Events</title></head>'
                '<body><h1>HORUS Blink Events</h1><p>' + html.escape(self.status) + '</p><p>' + html.escape(self.motion_summary()) +
                '</p><p>Alexa remains unchanged. Only a recent physical doorbell press can call '
                'the existing camera overlay script. Sign in on Blink’s own website; never enter '
                'your password or verification code here.</p><form method="post" action="">'
                '<input type="hidden" name="csrf" value="' + self.csrf + '">' +
                '<button name="op" value="begin">Authorize / reauthorize Blink</button> '
                '<button name="op" value="start">Restart receiver</button> '
                + sign_in + '</form><p>Refresh this page to view status. Test a real press and separate motion.</p></body></html>')

SETUP = Setup()

class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass  # Never log callback URLs or form data.

    def respond(self, status, body):
        raw = body.encode()
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'none'; form-action 'self'; base-uri 'none'")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        if self.client_address[0] != INGRESS_PROXY:
            return self.respond(403, "Forbidden")
        with SETUP.lock:
            self.respond(200, SETUP.view())

    def do_POST(self):
        if self.client_address[0] != INGRESS_PROXY:
            return self.respond(403, "Forbidden")
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 8192:
                raise ValueError()
            if self.headers.get_content_type() != "application/x-www-form-urlencoded":
                raise ValueError()
            self.connection.settimeout(10)
            fields = urllib.parse.parse_qs(self.rfile.read(length).decode(), strict_parsing=True)
            if not secrets.compare_digest(fields.get("csrf", [""])[0], SETUP.csrf):
                return self.respond(403, "Forbidden")
            op = fields.get("op", [""])[0]
            with SETUP.lock:
                try:
                    if op == "begin":
                        SETUP.begin()
                    elif op == "complete":
                        SETUP.complete(fields.get("callback", [""])[0].strip())
                    elif op == "start":
                        SETUP.stop()
                        SETUP.start()
                    else:
                        raise ValueError("Unknown action")
                except Exception as exc:
                    SETUP.status = "Setup failed (" + type(exc).__name__ + "); try authorization again."
                self.respond(200, SETUP.view())
        except (ValueError, OSError):
            self.respond(400, "Invalid request")

def load_options(path=Path("/data/options.json")):
    try:
        return json.loads(path.read_text()).get("camera_map") or []
    except (OSError, ValueError, AttributeError):
        return []

def main():
    if sys.argv[1:] == ["listen"]:
        return listen()
    os.environ["HORUS_CAMERA_MAP"] = json.dumps([m for m in load_options() if isinstance(m, str)][:32])
    DATA.mkdir(mode=0o700, exist_ok=True)
    if os.getuid() == 0:
        os.chown(DATA, 1000, 1000)
        os.setgroups([])
        os.setgid(1000)
        os.setuid(1000)
    DATA.chmod(0o700)
    SETUP.start()
    server = ThreadingHTTPServer(("0.0.0.0", 8099), Handler)
    server.daemon_threads = True
    def stop(*_):
        threading.Thread(target=server.shutdown, daemon=True).start()
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    try:
        server.serve_forever()
    finally:
        SETUP.stop()
        server.server_close()

if __name__ == "__main__":
    main()
