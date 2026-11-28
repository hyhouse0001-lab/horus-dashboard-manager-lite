import ipaddress
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import time

def configuration(opts):
    ip = ipaddress.IPv4Address(opts["relay_ip"])
    if not ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_unspecified:
        raise ValueError("Private LAN relay address required")
    uid = opts["baby_uid"]
    password = opts["rtsp_password"]
    if not re.fullmatch(r"[a-z0-9_-]+", uid) or not re.fullmatch(r"[A-Za-z0-9_-]{24,128}", password):
        raise ValueError("Invalid stream identity or password")
    return str(ip), {
        "api": {"listen": "127.0.0.1:1984"},
        "rtsp": {"listen": ":8554", "username": "heru_trial", "password": password},
        "webrtc": {"listen": ""},
        "streams": {"nanit": f"ffmpeg:rtmp://127.0.0.1:1935/local/{uid}"}
    }

def main():
    os.umask(0o077)
    opts = json.loads(Path("/data/options.json").read_text())
    if not opts.get("enabled"):
        print("Trial disabled; no receiver started", flush=True)
        return
    ip, cfg = configuration(opts)
    session = Path("/data/session.json")
    if not session.is_file() or session.is_symlink() or session.stat().st_mode & 0o077:
        raise RuntimeError("Private enrolled session file required")
    if not json.loads(session.read_text()).get("refreshToken"):
        raise RuntimeError("Session enrollment required")
    path = Path("/tmp/horus-go2rtc.json")
    path.write_text(json.dumps(cfg))
    env = dict(os.environ, NANIT_RTMP_ADDR=f"{ip}:1935", NANIT_SESSION_FILE=str(session), NANIT_LOG_LEVEL="warn", NANIT_MQTT_ENABLED="false", NANIT_EVENTS_POLLING="false")
    jobs = []
    def stop(*_):
        raise SystemExit(0)
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    try:
        jobs.append(subprocess.Popen(["nanit"], env=env))
        jobs.append(subprocess.Popen(["go2rtc", "-config", str(path)]))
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

if __name__ == "__main__":
    main()
