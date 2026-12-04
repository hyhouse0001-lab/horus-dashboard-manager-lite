"""Isolated upstream Blink receiver with an owner-only ingress setup and a fixed HA action."""
import base64
import hashlib
import html
import json
import os
import queue
from collections import OrderedDict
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
MOTION_CAMERAS = {
    "front door bell": "doorbell",
    "back door": "back",
    "side of house": "side",
    "driveway 1": "drivel",
    "driveway 2": "driver",
    "cellar doors": "cellar",
    "back of house": "backhouse",
    "front of house": "fronthouse",
}

def motion_kind(event):
    if not isinstance(event, dict):
        return None
    kind = event.get("event_type")
    classification = event.get("classification")
    if classification == "camera_motion" and kind in ("pir", "cv_motion", "cam2sm_motion"):
        return "early_motion"
    # The six missing cameras delivered this exact type in the Dec 4 walk test.
    # Descriptions from the doorbell can describe a button press, so exclude
    # those unless Blink supplies a separately validated early motion event.
    name = event.get("camera_name")
    if (classification == "other" and kind == "smart_video_description"
            and isinstance(name, str) and name.strip().casefold() in MOTION_CAMERAS
            and MOTION_CAMERAS[name.strip().casefold()] != "doorbell"):
        return "description_fallback"
    return None


def motion_rejection(event, now):
    """Bounded, non-sensitive reason for a motion delivery rejection."""
    if not isinstance(event, dict) or event.get("schema_version") != 1 or event.get("source") != "blink_live_events":
        return "invalid_schema"
    if motion_kind(event) is None:
        return "not_supported_motion"
    name = event.get("camera_name")
    if not isinstance(name, str) or name.strip().casefold() not in MOTION_CAMERAS:
        return "unknown_camera"
    identifier = event.get("event_id")
    if not isinstance(identifier, str) or len(identifier) != 64 or any(c not in "0123456789abcdef" for c in identifier):
        return "invalid_event_id"
    received = epoch(event.get("received_at"))
    if received is None or not -1 <= now - received <= MAX_AGE:
        return "stale_receipt"
    return None


def push_diagnostic(event, now=None):
    """Log only allowlisted metadata; never payload, identity, title or description."""
    now = time.time() if now is None else now
    if not isinstance(event, dict):
        return "class=unknown type=unknown camera=unknown reason=invalid_schema"
    kind = event.get("event_type")
    classification = event.get("classification")
    name = event.get("camera_name")
    key = MOTION_CAMERAS.get(name.strip().casefold()) if isinstance(name, str) else None
    kind = kind if kind in ("pir", "cv_motion", "cam2sm_motion", "button_press", "smart_video_description") else "unknown"
    classification = classification if classification in ("camera_motion", "doorbell_press", "other") else "unknown"
    occurred = epoch(event.get("created_at")) or epoch(event.get("provider_timestamp"))
    reason = motion_rejection(event, now) or ("missing_provider_time" if occurred is None else "motion_ready" if motion_kind(event) == "early_motion" else "description_fallback_ready")
    return f"class={classification} type={kind} camera={key or 'unknown'} reason={reason}"


def deliver_motion(event, now=None, request=ha_request):
    now = time.time() if now is None else now
    if motion_rejection(event, now):
        return False
    key = MOTION_CAMERAS[event['camera_name'].strip().casefold()]
    identifier = event['event_id']
    received = epoch(event['received_at'])
    occurred = epoch(event.get("created_at")) or epoch(event.get("provider_timestamp"))
    # Missing or old provider time is observable but will not trigger the dashboard.
    request("/events/horus_blink_motion_observed", {
        "key": key, "source": "blink_live_events", "event_id": identifier,
        "received_at": datetime.fromtimestamp(received, timezone.utc).isoformat(),
        "occurred_at": datetime.fromtimestamp(occurred, timezone.utc).isoformat() if occurred is not None else None,
        "signal_kind": motion_kind(event),
        "timestamp_kind": "created_at" if epoch(event.get("created_at")) is not None else "provider_sent" if occurred is not None else "unknown",
    })
    return True

class MotionDispatcher:
    """One bounded delivery gate shared by the fast lane and durable replay.

    Record successes only after HA accepts the POST. Keep event IDs and a short
    per-camera correlation window, not notification text or registration data.
    """
    def __init__(self):
        self.lock = threading.Lock()
        self.sent = OrderedDict()
        self.recent = {}

    def send(self, event, now=None, request=ha_request):
        now = time.time() if now is None else now
        if motion_rejection(event, now):
            return False
        eid = event["event_id"]
        key = MOTION_CAMERAS[event["camera_name"].strip().casefold()]
        kind = motion_kind(event)
        source_at = epoch(event.get("created_at")) or epoch(event.get("provider_timestamp"))
        with self.lock:
            if eid in self.sent:
                return False
            recent = self.recent.get(key)
            # Do not let a later AI description re-wake a camera for the same
            # observed incident. Raw motion always retains priority.
            if (kind == "description_fallback" and recent and source_at is not None
                    and recent[0] is not None and abs(source_at - recent[0]) <= 10
                    and 0 <= now - recent[1] <= 30):
                self.sent[eid] = now
                result = False
            else:
                result = deliver_motion(event, now, request)
                if result:
                    self.sent[eid] = now
                    self.recent[key] = (source_at, now)
            while len(self.sent) > 512:
                self.sent.popitem(last=False)
            return result


DISPATCH = MotionDispatcher()


def fast_capture_class(base, payload_fields, classify, build_event, utc_now, dispatcher=DISPATCH):
    """Queue current motion before the upstream disk journal scan.

    Upstream capture still persists and acknowledges every message. Queue full
    or failed delivery falls back to the existing durable worker; the socket
    reader never waits for the Home Assistant HTTP request.
    """
    class FastCapture(base):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.fast_queue = queue.Queue(maxsize=64)
            threading.Thread(target=self.fast_worker, name="horus-motion-fast", daemon=True).start()

        def fast_worker(self):
            while True:
                event = self.fast_queue.get()
                try:
                    if dispatcher.send(event):
                        print("HORUS VELOCITY fast motion delivered", flush=True)
                except Exception as error:
                    print("HORUS VELOCITY fast delivery failed: " + type(error).__name__, flush=True)
                finally:
                    self.fast_queue.task_done()

        def handle(self, message, client):
            try:
                payload = payload_fields(message)
                # Never fast-forward a doorbell press or an unrecognized push.
                # The upstream FCM client already inserts the ID before invoking
                # this callback. The dispatcher is the authoritative dedup gate.
                if message.persistent_id:
                    event = build_event({"payload": payload, "classification": classify(payload),
                                         "received_at": utc_now(), "provider_sent_ms": message.sent,
                                         "fcm": {"persistent_id": message.persistent_id}})
                    now = time.time()
                    # Never treat a replayed old push as a fresh observation.
                    source_at = epoch(event.get("created_at")) or epoch(event.get("provider_timestamp"))
                    if motion_kind(event) and source_at is not None and -5 <= now - source_at <= 60:
                        self.fast_queue.put_nowait(event)
            except queue.Full:
                print("HORUS VELOCITY fast queue full; durable fallback", flush=True)
            except Exception as error:
                print("HORUS VELOCITY capture fallback: " + type(error).__name__, flush=True)
            return super().handle(message, client)
    return FastCapture


class DirectDelivery:
    """Upstream worker calls this instead of a network webhook. No external listener."""
    def __init__(self, url, timeout_seconds=5):
        if url != DUMMY:
            raise ValueError("Only fixed internal bridge is allowed")
    def send(self, event):
        print("HORUS Blink push " + push_diagnostic(event), flush=True)
        if motion_kind(event):
            if DISPATCH.send(event):
                print("HORUS Blink motion observation delivered", flush=True)
            return
        if deliver(event):
            print("HORUS front doorbell press delivered to existing script", flush=True)

# Keep a single FCM session, but give every reconnect its own socket and workers.
# A transmit is not proof of a healthy inbound connection.
FCM_HEARTBEAT_S = 30
FCM_RECEIVE_DEADLINE_S = 75

def reliable_client_class(base_client, base_socket, dial, clock=time.monotonic):
    import select

    class ReceiverSocket(base_socket):
        def __init__(self):
            super().__init__()
            self.last_inbound = clock()
            self.close_lock = threading.Lock()
            self.closed = False

        def start(self):
            with self.close_lock:
                if not self.closed:
                    super().start()

        def close(self, err=None):
            with self.close_lock:
                if self.closed:
                    return
                self.closed = True
            super().close(err)

        def _read_loop(self):
            print("[horus_fcm] reader started", flush=True)
            while not self._stop.is_set():
                sock = self.sock
                if sock is None:
                    return
                try:
                    # TLS can have decoded data buffered even without a readable fd.
                    if not sock.pending() and not select.select([sock], [], [], 1.0)[0]:
                        continue
                    if self._stop.is_set():
                        return
                    chunk = sock.recv(32 * 1024)
                    if not chunk:
                        print("[horus_fcm] peer closed", flush=True)
                        self.close()
                        return
                    if self._stop.is_set():
                        return
                    self.last_inbound = clock()
                    self._buf.extend(chunk)
                    self._on_data()
                except Exception as error:
                    print("[horus_fcm] reader failure: " + type(error).__name__, flush=True)
                    self.close(error)
                    return

        def _heartbeat_loop(self):
            while not self._stop.wait(min(FCM_HEARTBEAT_S, max(1, self.heartbeat_interval_sec))):
                try:
                    self.send_heartbeat_ping()
                except Exception as error:
                    self.close(error)
                    return

        def _watchdog_loop(self):
            while not self._stop.wait(2):
                if clock() - self.last_inbound > FCM_RECEIVE_DEADLINE_S:
                    print("[horus_fcm] inbound watchdog expired; reconnecting", flush=True)
                    self.close()
                    return

    class ReceiverClient(base_client):
        def __init__(self):
            super().__init__()
            self._reconnect_pending = False

        def _connect_and_start(self):
            handler = ReceiverSocket()
            handler.heartbeat_interval_sec = min(FCM_HEARTBEAT_S, max(1, self.heartbeat_interval_sec))
            handler.sock = dial()
            try:
                handler.sock.settimeout(5)
                with self._reconnect_lock:
                    if self._stop.is_set():
                        handler.close()
                        return
                    handler.is_alive = True
                    handler.init()
                    self._socket = handler
                handler.on_message = lambda tag, msg: self._on_message(tag, msg) if self._socket is handler and not handler.closed else None
                handler.on_tag = lambda tag, name: self._on_tag_internal(tag, name) if self._socket is handler and not handler.closed else None
                # Avoid scheduling another reconnect from a failed initial login write.
                handler.send(self._build_login_request_packet())
                if handler.closed:
                    raise OSError("FCM login write failed")
                handler.on_close = lambda err: self._on_socket_close(err) if self._socket is handler else None
                handler.last_inbound = clock()
                handler.start()
                print("[horus_fcm] new socket generation; inbound watchdog active", flush=True)
            except Exception:
                handler.close()
                raise

        def close(self):
            with self._reconnect_lock:
                self._stop.set()
                handler = self._socket
            handler.close()

        def _on_socket_close(self, err):
            self._set_status("disconnected")
            with self._reconnect_lock:
                if self._stop.is_set():
                    return
                self._reconnect_pending = True
                if self._reconnector and self._reconnector.is_alive():
                    return
                self._reconnector = threading.Thread(target=self._reconnect_loop, daemon=True)
                self._reconnector.start()

        def _reconnect_loop(self):
            delay = 1
            while not self._stop.is_set():
                with self._reconnect_lock:
                    self._reconnect_pending = False
                self._set_status("reconnecting")
                try:
                    self._connect_and_start()
                except Exception as error:
                    print("[horus_fcm] reconnect failure: " + type(error).__name__, flush=True)
                    if self._stop.wait(delay):
                        return
                    delay = min(delay * 2, 60)
                    continue
                with self._reconnect_lock:
                    if not self._reconnect_pending:
                        self._reconnector = None
                        return
                if self._stop.wait(delay):
                    return
                delay = min(delay * 2, 60)

    return ReceiverClient


def listen():
    from receiver.blink_live_events import ha_delivery, daemon, capture
    from receiver.vendor.fcm_receiver.fcm_socket import FCMSocketHandler, dial_fcm
    ha_delivery.HomeAssistantWebhook = DirectDelivery
    daemon.MessageCapture = fast_capture_class(capture.MessageCapture, capture.payload_fields, capture.classify, ha_delivery.build_ha_event, capture.utc_now)
    daemon.FCMClient = reliable_client_class(daemon.FCMClient, FCMSocketHandler, dial_fcm)
    os.environ["BLINK_LIVE_EVENTS_HA_WEBHOOK_URL"] = DUMMY
    daemon.listen(DATA, heartbeat_seconds=FCM_HEARTBEAT_S)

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
                '<body><h1>HORUS Blink Events</h1><p>' + html.escape(self.status) +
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

def main():
    if sys.argv[1:] == ["listen"]:
        return listen()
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
