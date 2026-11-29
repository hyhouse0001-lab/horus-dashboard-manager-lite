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
    jobs = []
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
        jobs.append(subprocess.Popen(["nanit"], env=env))
        jobs.append(subprocess.Popen(["go2rtc", "-config", str(path)]))
        print("Trial started; outgoing Opus audio not yet verified", flush=True)
        probe_thread = threading.Thread(target=monitor_output, args=(probe_stop, opts["rtsp_password"]), daemon=True)
        probe_thread.start()
        while all(p.poll() is None for p in jobs):
            time.sleep(1)
        raise RuntimeError("Relay process stopped; trial ended")
    finally:
        probe_stop.set()
        if probe_thread is not None:
            probe_thread.join(timeout=3)
        for p in jobs:
            if p.poll() is None:
                p.terminate()
        for p in jobs:
            try:
                p.wait(timeout=10)
            except subprocess.TimeoutExpired:
                p.kill()
                p.wait()
        path.unlink(missing_ok=True)
        server.shutdown()

if __name__ == "__main__":
    main()
