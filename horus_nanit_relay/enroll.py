"""HA ingress-only, local, two-step Nanit enrollment. Never log form data."""
import html
import json
import os
from pathlib import Path
import secrets
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs
from urllib.request import Request, urlopen

SESSION = Path("/data/session.json")
GATEWAY = "172.30.32.2"
CSRF = secrets.token_urlsafe(32)
PENDING = {}
LOCK = threading.Lock()

def login(payload):
    req = Request("https://api.nanit.com/login", data=json.dumps(payload).encode(),
                  headers={"Content-Type": "application/json", "nanit-api-version": "1"})
    with urlopen(req, timeout=15) as response:
        return json.loads(response.read(262144))

def save_session(mfa, refresh):
    if not isinstance(mfa, str) or not isinstance(refresh, str) or not refresh:
        raise ValueError("Invalid enrollment response")
    tmp = SESSION.with_name("session.json.new")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "w") as handle:
            json.dump({"revision": 3, "authToken": mfa, "refreshToken": refresh}, handle)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, SESSION)
    finally:
        tmp.unlink(missing_ok=True)

class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def page(self, message="", step=1, status=200):
        fields = ('<label>Email <input name="email" type="email" required></label><br>'
                  '<label>Password <input name="password" type="password" required></label>'
                  if step == 1 else '<label>Email verification code <input name="code" autocomplete="one-time-code" required></label>')
        form = ('<form method="post"><input type="hidden" name="csrf" value="' + CSRF +
                '"><input type="hidden" name="step" value="' + str(step) + '">' + fields +
                '<br><button type="submit">Continue</button></form>') if step in (1, 2) else ""
        body = ('<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width">'
                '<h1>HORUS Nanit Relay enrollment</h1><p>' + html.escape(message) + '</p>' + form).encode()
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Security-Policy", "default-src 'none'; form-action 'self'; frame-ancestors 'self'")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def allowed(self):
        if self.client_address[0] != GATEWAY:
            self.send_error(403)
            return False
        return True

    def do_GET(self):
        if not self.allowed():
            return
        if SESSION.is_file():
            self.page("Enrollment present. Stop this app before changing session settings.", 0)
        else:
            self.page("Sign in to Nanit. Credentials stay inside this Home Assistant app.")

    def do_POST(self):
        if not self.allowed():
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 8192 or SESSION.exists():
                return self.page("Enrollment unavailable.", 0, 400)
            data = parse_qs(self.rfile.read(length).decode(), max_num_fields=6)
            get = lambda k: data.get(k, [""])[0]
            if not secrets.compare_digest(get("csrf"), CSRF):
                return self.page("Request rejected.", 0, 403)
            with LOCK:
                if get("step") == "1":
                    if PENDING and time.monotonic() < PENDING.get("until", 0):
                        return self.page("Verification already requested. Enter the code.", 2)
                    PENDING.clear()
                    email, password = get("email"), get("password")
                    if not email or not password:
                        raise ValueError()
                    result = login({"email": email, "password": password, "channel": "email"})
                    token = result.get("mfa_token")
                    if not isinstance(token, str) or not token:
                        raise ValueError()
                    PENDING.update(email=email, password=password, token=token, until=time.monotonic()+300)
                    self.page("Enter the verification code sent by Nanit.", 2)
                elif get("step") == "2":
                    if time.monotonic() >= PENDING.get("until", 0):
                        PENDING.clear()
                        return self.page("Verification expired. Start again.")
                    pending = dict(PENDING)
                    PENDING.clear()
                    code = get("code").strip()
                    if not code or not code.isdigit() or len(code)>12:
                        raise ValueError()
                    result = login({"email": pending["email"], "password": pending["password"],
                                    "channel": "email", "mfa_token": pending["token"], "mfa_code": code})
                    save_session(pending["token"], result.get("refresh_token"))
                    self.page("Enrollment saved locally. Relay is still disabled. Complete the network and rollback gates before enabling.", 0)
                else:
                    self.page("Request rejected.", 0, 400)
        except Exception:
            with LOCK:
                PENDING.clear()
            self.page("Enrollment failed. Check credentials or code and retry.", 1, 400)

def serve():
    server = ThreadingHTTPServer(("0.0.0.0", 8099), Handler)
    server.daemon_threads = True
    return server

def expire():
    while True:
        time.sleep(10)
        with LOCK:
            if PENDING and time.monotonic() >= PENDING.get("until", 0):
                PENDING.clear()
