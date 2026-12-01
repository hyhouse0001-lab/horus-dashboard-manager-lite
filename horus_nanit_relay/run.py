import ipaddress
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import threading
import time
import enroll
from media_probe import monitor_output

def diag(event, **fields):
    """One structured, credential-free diagnostic line per relay transition (v0.1.8)."""
    row = {"event": event, "at": round(time.time(), 3)}
    row.update({k: v for k, v in fields.items() if v is not None})
    print("HORUS_NANIT " + json.dumps(row, sort_keys=True), flush=True)


class Supervisor:
    """Keep each relay child running without restart storms.

    v0.1.7 ended the whole trial when either child exited, and the app has no
    Supervisor watchdog, so playback stayed down until someone restarted it.
    Each child is now restarted alone after a bounded backoff; a child that ran
    STABLE_S seconds resets its backoff; more than MAX_PER_HOUR restarts of one
    child in an hour holds it for the longest step instead of looping.
    """
    BACKOFF = (5, 15, 30, 60, 120, 300)
    STABLE_S = 600
    MAX_PER_HOUR = 12

    def __init__(self, specs, spawn=subprocess.Popen, clock=time.monotonic, log=diag):
        self.specs, self.spawn, self.clock, self.log = dict(specs), spawn, clock, log
        self.procs, self.started, self.failures, self.history, self.due = {}, {}, {}, {}, {}

    def start(self, name):
        args, env = self.specs[name]
        self.procs[name] = self.spawn(args, env=env) if env is not None else self.spawn(args)
        self.started[name] = self.clock()
        self.due.pop(name, None)
        self.log("child_started", child=name, restarts_last_hour=len(self.history.get(name, [])))

    def start_all(self):
        for name in self.specs:
            self.start(name)

    def tick(self):
        now = self.clock()
        for name in self.specs:
            proc = self.procs.get(name)
            if name in self.due:
                if now >= self.due[name]:
                    self.start(name)
                continue
            if proc is None or proc.poll() is None:
                continue
            ran = now - self.started.get(name, now)
            self.failures[name] = 0 if ran >= self.STABLE_S else self.failures.get(name, 0) + 1
            hist = [t for t in self.history.get(name, []) if now - t < 3600] + [now]
            self.history[name] = hist
            step = self.BACKOFF[-1] if len(hist) > self.MAX_PER_HOUR else self.BACKOFF[min(self.failures[name], len(self.BACKOFF) - 1)]
            self.due[name] = now + step
            self.log("child_exited", child=name, code=proc.returncode, ran_s=round(ran, 1), restart_in_s=step,
                     restarts_last_hour=len(hist))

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
        diag("relay_started", version="0.1.8")
        print("Trial started; outgoing Opus audio not yet verified", flush=True)
        probe_thread = threading.Thread(target=monitor_output, args=(probe_stop, opts["rtsp_password"]), daemon=True)
        probe_thread.start()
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
