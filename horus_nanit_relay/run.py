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

def lan_address(value):
    ip = ipaddress.IPv4Address(value)
    if not any(ip in ipaddress.IPv4Network(n) for n in ("10.0.0.0/8","172.16.0.0/12","192.168.0.0/16")):
        raise ValueError("Private LAN address required")
    return str(ip)

def configuration(opts):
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
        "streams": {"nanit": f"ffmpeg:rtmp://127.0.0.1:1935/local/{uid}"}
    }

def main():
    os.umask(0o077)
    opts = json.loads(Path("/data/options.json").read_text())
    jobs = []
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
        ip, camera, uid, cfg = configuration(opts)
        session = Path("/data/session.json")
        if not session.is_file() or session.is_symlink() or session.stat().st_mode & 0o077:
            raise RuntimeError("Private enrolled session required")
        if not json.loads(session.read_text()).get("refreshToken"):
            raise RuntimeError("Session enrollment required")
        path.write_text(json.dumps(cfg))
        env = dict(os.environ, HORUS_CAMERA_IP=camera, HORUS_BABY_UID=uid,
                   NANIT_RTMP_ADDR=f"{ip}:1935", NANIT_SESSION_FILE=str(session),
                   NANIT_LOG_LEVEL="warn", NANIT_MQTT_ENABLED="false", NANIT_EVENTS_POLLING="false")
        jobs.append(subprocess.Popen(["nanit"], env=env))
        jobs.append(subprocess.Popen(["go2rtc", "-config", str(path)]))
        print("Trial started; audio not yet verified", flush=True)
        while all(p.poll() is None for p in jobs):
            time.sleep(1)
        raise RuntimeError("Relay process stopped; trial ended")
    finally:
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
