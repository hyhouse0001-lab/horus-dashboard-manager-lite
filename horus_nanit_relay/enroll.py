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
from urllib.error import HTTPError, URLError

SESSION = Path("/data/session.json")
GATEWAY = "172.30.32.2"
CSRF = secrets.token_urlsafe(32)
PENDING = {}
LOCK = threading.Lock()

class EnrollmentError(Exception):
    """Only fixed, non-secret messages may be shown or logged."""
    pass

def login(payload):
    req = Request("https://api.nanit.com/login", data=json.dumps(payload).encode(),
                  headers={"Content-Type": "application/json", "nanit-api-version": "1",
                           "User-Agent": "Nanit/767 CFNetwork/1498.700.2 Darwin/23.6.0"})
    try:
        try:
            response = urlopen(req, timeout=15)
        except HTTPError as err:
            # urllib raises on 482, which is Nanit's ordinary MFA challenge.
            response = err
        with response:
            status = response.code
            if status == 401:
                raise EnrollmentError("Nanit rejected the login or verification code (HTTP 401).")
            if status == 429:
                raise EnrollmentError("Nanit rate limited login (HTTP 429). Do not retry immediately.")
            if status not in (200, 201, 482):
                raise EnrollmentError(f"Nanit login returned HTTP {status}.")
            try:
                body = json.loads(response.read(262144))
            except (ValueError, UnicodeError):
                raise EnrollmentError("Nanit returned an unreadable login response.") from None
            if not isinstance(body, dict):
                raise EnrollmentError("Nanit returned an unexpected login response.")
            if isinstance(body.get("mfa_token"), str) and body["mfa_token"]:
                print("Nanit enrollment: MFA challenge received", flush=True)
                return body
            if status == 482:
                raise EnrollmentError("Nanit requested MFA but returned no challenge token.")
            if all(isinstance(body.get(k), str) and body[k] for k in ("access_token", "refresh_token")):
                print("Nanit enrollment: token pair received", flush=True)
                return body
            raise EnrollmentError("Nanit did not return a usable login session.")
    except (URLError, TimeoutError, OSError):
        raise EnrollmentError("Cannot connect to Nanit login service (network or TLS).") from None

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

def discover_babies(session):
    """Read account camera metadata locally; rotate tokens only if required."""
    headers = {"nanit-api-version": "1",
               "User-Agent": "Nanit/767 CFNetwork/1498.700.2 Darwin/23.6.0"}
    def request(path, token, payload=None):
        req = Request("https://api.nanit.com" + path,
                      data=None if payload is None else json.dumps(payload).encode(),
                      headers={**headers, "Authorization": token, "Content-Type": "application/json"})
        with urlopen(req, timeout=15) as response:
            return json.loads(response.read(262144))
    try:
        try:
            result = request("/babies", session["authToken"])
        except HTTPError as err:
            if err.code != 401:
                err.close()
                raise
            err.close()
            pair = request("/tokens/refresh", session["authToken"], {"refresh_token": session["refreshToken"]})
            save_session(pair["access_token"], pair["refresh_token"])
            result = request("/babies", pair["access_token"])
        rows = result.get("babies")
        if not isinstance(rows, list):
            raise ValueError()
        return rows
    except Exception:
        raise RuntimeError("Nanit camera discovery failed; inspect account authorization and network") from None

class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def page(self, message="", step=1, status=200):
        nonce = secrets.token_urlsafe(24)
        fields = ('<label for="email">Email address</label>'
                  '<input id="email" name="email" type="email" autocomplete="username" autocapitalize="none" required>'
                  '<label for="password">Password</label>'
                  '<input id="password" name="password" type="password" autocomplete="current-password" required>'
                  if step == 1 else
                  '<label for="code">Email verification code</label>'
                  '<input id="code" name="code" type="text" inputmode="numeric" pattern="[0-9]+" maxlength="12" autocomplete="one-time-code" required>')
        button = "Send verification code" if step == 1 else "Verify and enroll"
        form = ('<form method="post"><input type="hidden" name="csrf" value="' + CSRF +
                '"><input type="hidden" name="step" value="' + str(step) + '">' + fields +
                '<button type="submit">' + button + '</button></form>') if step in (1, 2) else ""
        heading = {1: "Sign in to Nanit", 2: "Verify your identity"}.get(step, "Enrollment status")
        css = """
        :root { color-scheme: light; background: #fff; color: #000; font-family: system-ui, sans-serif; }
        * { box-sizing: border-box; }
        html, body { min-height: 100%; background: #fff; color: #000; }
        body { margin: 0; padding: 24px 16px; line-height: 1.5; }
        main { max-width: 440px; margin: 0 auto; }
        h1 { font-size: 24px; margin: 0 0 8px; }
        h2 { font-size: 20px; margin: 20px 0 8px; }
        p { margin: 0 0 20px; overflow-wrap: anywhere; }
        label { display: block; color: #000; font-weight: 650; margin: 16px 0 6px; }
        input:not([type=hidden]), button { width: 100%; min-height: 48px; border: 2px solid #000;
          border-radius: 8px; padding: 12px; font: inherit; font-size: 16px; opacity: 1; }
        input:not([type=hidden]) { background: #fff; color: #000; caret-color: #000; }
        button { background: #fff; color: #000; font-weight: 700; margin-top: 24px; cursor: pointer; }
        input:focus-visible, button:focus-visible { outline: 3px solid #145ad2; outline-offset: 3px; }
        a { color: #0645ad; display: inline-block; margin-top: 24px; }
        input::placeholder { color: #444; opacity: 1; }
        input:-webkit-autofill { -webkit-text-fill-color: #000; box-shadow: 0 0 0 1000px #fff inset; }
        """
        # Same-origin message contains layout preference only, never credentials.
        script = """
        if (window.parent !== window) {
          const requestLayout = () => window.parent.postMessage({
            type: "home-assistant/subscribe-properties", handleSafeArea: true
          }, window.location.origin);
          requestLayout();
          window.addEventListener("load", requestLayout, {once: true});
        }
        """
        body = ('<!doctype html><html lang="en"><head><meta charset="utf-8">'
                '<meta name="viewport" content="width=device-width, initial-scale=1">'
                '<meta name="color-scheme" content="light"><title>HORUS Nanit Relay</title>'
                '<style nonce="' + nonce + '">' + css + '</style></head><body><main>'
                '<h1>HORUS Nanit Relay</h1><h2>' + heading + '</h2><p role="status">' +
                html.escape(message) + '</p>' + form +
                '<p><a href="./?standalone=1" target="_top">Open enrollment directly</a></p>'
                '</main><script nonce="' + nonce + '">' + script + '</script></body></html>').encode()
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Security-Policy", f"default-src 'none'; style-src 'nonce-{nonce}'; script-src 'nonce-{nonce}'; form-action 'self'; frame-ancestors 'self'; base-uri 'none'")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
        print(f"Nanit enrollment UI: rendered step={step} status={status}", flush=True)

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
            with LOCK:
                pending = bool(PENDING and time.monotonic() < PENDING.get("until", 0))
            if pending:
                self.page("Enter the verification code sent by Nanit.", 2)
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
                    email, password = get("email").strip(), get("password")
                    if not email or not password:
                        raise ValueError()
                    result = login({"email": email, "password": password})
                    token = result.get("mfa_token")
                    if not token:
                        save_session(result["access_token"], result["refresh_token"])
                        return self.page("Enrollment saved locally. Relay is still disabled.", 0)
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
                                    "mfa_token": pending["token"], "mfa_code": code})
                    if result.get("mfa_token"):
                        PENDING.update(email=pending["email"], password=pending["password"],
                                       token=result["mfa_token"], until=time.monotonic()+300)
                        return self.page("Nanit returned a new verification challenge. Enter the latest code.", 2)
                    save_session(result["access_token"], result["refresh_token"])
                    self.page("Enrollment saved locally. Relay is still disabled. Complete the network and rollback gates before enabling.", 0)
                else:
                    self.page("Request rejected.", 0, 400)
        except EnrollmentError as err:
            with LOCK:
                PENDING.clear()
            print("Nanit enrollment: " + str(err), flush=True)
            self.page(str(err), 1, 400)
        except Exception:
            with LOCK:
                PENDING.clear()
            print("Nanit enrollment: unexpected local failure", flush=True)
            self.page("Enrollment failed locally. No credentials were logged.", 1, 400)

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
