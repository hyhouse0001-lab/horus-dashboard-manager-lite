import http.client
import ipaddress
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import threading
import time
import urllib.request
import enroll
from media_probe import monitor_output

def diag(event, **fields):
    """One structured, credential-free diagnostic line per relay transition."""
    row = {"event": event, "at": round(time.time(), 3)}
    row.update({k: v for k, v in fields.items() if v is not None})
    print("HORUS_NANIT " + json.dumps(row, sort_keys=True), flush=True)


class Supervisor:
    """Own child lifecycle only. Reuse the existing RTSP probe for output health.

    The Go relay owns camera START/STOP and control reconnection. Only escalate
    prolonged output silence, one child at a time, with a true rolling restart cap.
    Output needs BOTH children, so silence is only judged once both are running
    again: a full window counted from the last (re)start, never from the stop.
    """
    BACKOFF = (5, 15, 30, 60, 120, 300)
    STABLE_S = 600
    MAX_PER_HOUR = 12
    MEDIA_SILENCE_S = 120
    MAX_SILENCE_S = 600
    RECOVERY_RESTART_S = 5
    TERMINATE_GRACE_S = 10

    def __init__(self, specs, spawn=subprocess.Popen, clock=time.monotonic, log=diag):
        self.specs, self.spawn, self.clock, self.log = dict(specs), spawn, clock, log
        self.procs, self.started, self.failures, self.history, self.due = {}, {}, {}, {}, {}
        self.terminating = {}
        self.probe_lock = threading.Lock()
        self.last_video = self.clock()
        self.failed_samples = 0
        self.escalation = 0
        self.last_escalation = self.last_video

    def _history(self, name, now):
        hist = [t for t in self.history.get(name, []) if now - t < 3600]
        self.history[name] = hist
        return hist

    def start(self, name, restart=False):
        args, env = self.specs[name]
        now = self.clock()
        hist = self._history(name, now)
        if restart and len(hist) >= self.MAX_PER_HOUR:
            self.due[name] = max(now, hist[0] + 3600)
            return
        try:
            proc = self.spawn(args, env=env) if env is not None else self.spawn(args)
        except OSError:
            # Failed spawns consume the same retry budget.
            if restart:
                hist.append(now)
            self.failures[name] = self.failures.get(name, 0) + 1
            self.due[name] = now + self.BACKOFF[min(self.failures[name]-1, len(self.BACKOFF)-1)]
            self.log("child_spawn_failed", child=name)
            return
        if restart:
            hist.append(now)
        self.procs[name] = proc
        self.started[name] = now
        self.due.pop(name, None)
        if restart:
            # Samples taken while a child was down say nothing about the other one.
            with self.probe_lock:
                self.last_escalation = now
                self.failed_samples = 0
        self.log("child_started", child=name, restarts_last_hour=len(hist))

    def start_all(self):
        for name in self.specs:
            self.start(name)

    def note_probe(self, video_ok):
        # Called by the existing output-probe thread; never spawn another probe.
        with self.probe_lock:
            if video_ok:
                self.last_video = self.clock()
                self.failed_samples = 0
                self.escalation = 0
            else:
                self.failed_samples += 1

    def _silence_window(self):
        # Try each child once quickly, then slow down during a long outage.
        return min(self.MEDIA_SILENCE_S * 2 ** min(max(0, self.escalation - 1), 8), self.MAX_SILENCE_S)

    def video_silence(self):
        with self.probe_lock:
            return self.clock() - self.last_video

    def _media_tick(self, now):
        if self.due or self.terminating:
            return
        with self.probe_lock:
            if self.failed_samples < 2 or now - max(self.last_video, self.last_escalation) < self._silence_window():
                return
            # First rule out a wedged RTSP output path; only escalate to the
            # camera-facing relay after another full silence window.
            choices = ("go2rtc", "nanit") if self.escalation % 2 == 0 else ("nanit", "go2rtc")
            name = next((n for n in choices if n in self.procs and self.procs[n].poll() is None
                         and len(self._history(n, now)) < self.MAX_PER_HOUR), None)
            if name is None:
                return
            self.last_escalation = now
            self.escalation += 1
            self.failed_samples = 0
        try:
            self.procs[name].terminate()
        except OSError:
            if self.procs[name].poll() is None:
                self.log("media_recovery_signal_failed", child=name)
                return
        self.terminating[name] = now + self.TERMINATE_GRACE_S
        self.log("media_silence_recovery", child=name, silence_s=round(now-self.last_video, 1))

    def tick(self):
        now = self.clock()
        for name in self.specs:
            hist = self._history(name, now)
            proc = self.procs.get(name)
            if name in self.due:
                if now >= self.due[name]:
                    self.start(name, restart=True)
                continue
            if proc is None:
                continue
            if proc.poll() is None:
                deadline = self.terminating.get(name)
                if deadline is not None and now >= deadline:
                    try:
                        proc.kill()
                    except OSError:
                        pass
                    self.terminating[name] = now + self.TERMINATE_GRACE_S
                continue
            stalled = name in self.terminating
            self.terminating.pop(name, None)
            ran = now - self.started.get(name, now)
            if stalled:
                # Our own stop, not a crash: bring it straight back.
                step = self.RECOVERY_RESTART_S
            else:
                self.failures[name] = 0 if ran >= self.STABLE_S else self.failures.get(name, 0) + 1
                step = self.BACKOFF[max(0, min(self.failures[name]-1, len(self.BACKOFF)-1))]
            due = now + step
            if len(hist) >= self.MAX_PER_HOUR:
                due = max(due, hist[0] + 3600)
            self.due[name] = due
            self.log("child_exited", child=name, code=proc.returncode, ran_s=round(ran, 1),
                     restart_in_s=round(due-now, 1), restarts_last_hour=len(hist))
        self._media_tick(now)

    def stop_all(self):
        for p in self.procs.values():
            if p.poll() is None:
                p.terminate()
        for p in self.procs.values():
            try:
                p.wait(timeout=10)
            except subprocess.TimeoutExpired:
                p.kill()
                p.wait()


def send_alert(service, token, opener=urllib.request.urlopen):
    """One phone notification through Home Assistant. Never raises or logs details."""
    body = {"title": "Nursery camera is down",
            "message": "No picture in Horus for over 10 minutes. Use the Nanit app until it is back.",
            "data": {"tag": "horus-nanit-relay-down", "push": {"interruption-level": "time-sensitive"}}}
    request = urllib.request.Request(
        "http://supervisor/core/api/services/notify/" + service, method="POST",
        data=json.dumps(body).encode(),
        headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"})
    try:
        with opener(request, timeout=10) as response:
            return 200 <= response.status < 300
    except (OSError, ValueError, http.client.HTTPException):
        return False


class OutageAlert:
    """One alert per outage; a failed send is retried each minute until video returns."""
    AFTER_S = 600
    RETRY_S = 60

    def __init__(self, silence, send, clock=time.monotonic, log=diag):
        self.silence, self.send, self.clock, self.log = silence, send, clock, log
        self.sent = False
        self.next_try = 0

    def check(self):
        silence = self.silence()
        if silence < self.AFTER_S:
            self.sent = False
            self.next_try = 0
            return
        now = self.clock()
        if self.sent or now < self.next_try:
            return
        self.next_try = now + self.RETRY_S
        self.sent = bool(self.send())
        self.log("outage_alert", sent=self.sent, silence_s=round(silence, 1))

    def run(self, stop):
        # Own thread: a slow Home Assistant must never delay child supervision.
        while not stop.wait(5):
            self.check()


def alert_service(opts):
    service = opts.get("alert_service") or ""
    if not re.fullmatch(r"(mobile_app_[a-z0-9_]{1,100})?", service):
        # A bad alert setting must never keep the camera itself from starting.
        print("Alert service setting ignored: not a mobile_app notify service", flush=True)
        return ""
    return service


def lan_address(value):
    ip = ipaddress.IPv4Address(value)
    if not any(ip in ipaddress.IPv4Network(n) for n in ("10.0.0.0/8","172.16.0.0/12","192.168.0.0/16")):
        raise ValueError("Private LAN address required")
    return str(ip)

def publisher_port(opts):
    port = opts.get("publisher_port", 1936)
    if type(port) is not int or not 1024 <= port <= 65535:
        raise ValueError("Invalid publisher port")
    return port

def publisher_address(opts):
    return f'{lan_address(opts["relay_ip"])}:{publisher_port(opts)}'

def configuration(opts):
    publisher_port(opts)
    ip = lan_address(opts["relay_ip"])
    camera = lan_address(opts["camera_ip"])
    if ip == camera:
        raise ValueError("Camera and relay must have distinct addresses")
    uid, password = opts["baby_uid"], opts["rtsp_password"]
    if not re.fullmatch(r"[a-z0-9_-]{1,128}", uid) or not re.fullmatch(r"[A-Za-z0-9_-]{24,128}", password):
        raise ValueError("Invalid stream identity or password")
    if opts.get("previous_preload_disabled") is not True:
        raise ValueError("Confirm old local push stopped first")
    return ip, camera, uid, {
        "api": {"listen": "127.0.0.1:1984"},
        "rtsp": {"listen": ":8554", "username": "heru_trial", "password": password},
        "webrtc": {"listen": ""},
        "ffmpeg": {"nanit_input": "-fflags +genpts -i {input}"},
        "streams": {"nanit": f"ffmpeg:rtmp://127.0.0.1:1935/local/{uid}#input=nanit_input#video=copy#audio=opus"}
    }

def select_baby_uid(rows):
    uids = {row.get("uid") for row in rows if isinstance(row, dict)
            and row.get("camera_uid") and isinstance(row.get("uid"), str)
            and re.fullmatch(r"[a-z0-9_-]{1,128}", row["uid"])}
    if len(uids) != 1:
        raise RuntimeError("Automatic baby UID requires exactly one camera-equipped baby; configure UID explicitly")
    return next(iter(uids))

def main():
    os.umask(0o077)
    # Kept out of the environment so neither child process inherits it.
    token = os.environ.pop("SUPERVISOR_TOKEN", "")
    os.environ.pop("HASSIO_TOKEN", None)
    opts = json.loads(Path("/data/options.json").read_text())
    sup = None
    probe_stop = threading.Event()
    probe_thread = None
    def stop(*_):
        raise SystemExit(0)
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    server = enroll.serve()
    threading.Thread(target=server.serve_forever, daemon=True).start()
    threading.Thread(target=enroll.expire, daemon=True).start()
    path = Path("/tmp/horus-go2rtc.json")
    try:
        if not opts.get("enabled"):
            print("Enrollment only: receiver disabled", flush=True)
            while True:
                time.sleep(60)
        # Validate addresses/password/rollback gate before contacting Nanit.
        configuration(dict(opts, baby_uid=opts.get("baby_uid") or "discovery"))
        service = alert_service(opts)
        session = Path("/data/session.json")
        if not session.is_file() or session.is_symlink() or session.stat().st_mode & 0o077:
            raise RuntimeError("Private enrolled session required")
        session_data = json.loads(session.read_text())
        if not session_data.get("refreshToken"):
            raise RuntimeError("Session enrollment required")
        if not opts.get("baby_uid"):
            opts["baby_uid"] = select_baby_uid(enroll.discover_babies(session_data))
            print("Nanit relay: selected the only camera-equipped baby", flush=True)
        ip, camera, uid, cfg = configuration(opts)
        path.write_text(json.dumps(cfg))
        env = dict(os.environ, HORUS_CAMERA_IP=camera, HORUS_BABY_UID=uid,
                   NANIT_RTMP_ADDR=publisher_address(opts), NANIT_SESSION_FILE=str(session),
                   NANIT_LOG_LEVEL="warn", NANIT_MQTT_ENABLED="false", NANIT_EVENTS_POLLING="false")
        sup = Supervisor({"nanit": (["nanit"], env), "go2rtc": (["go2rtc", "-config", str(path)], None)})
        sup.start_all()
        diag("relay_started", version="0.1.9")
        print("Trial started; outgoing Opus audio not yet verified", flush=True)
        probe_thread = threading.Thread(target=monitor_output, args=(probe_stop, opts["rtsp_password"], sup.note_probe), daemon=True)
        probe_thread.start()
        if service and token:
            alert = OutageAlert(sup.video_silence, lambda: send_alert(service, token))
            threading.Thread(target=alert.run, args=(probe_stop,), daemon=True).start()
        while True:
            sup.tick()
            time.sleep(1)
    finally:
        probe_stop.set()
        if probe_thread is not None:
            probe_thread.join(timeout=3)
        if sup is not None:
            sup.stop_all()
        path.unlink(missing_ok=True)
        server.shutdown()

if __name__ == "__main__":
    main()
