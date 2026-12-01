"""Bounded loopback-only RTSP samples: no media payloads saved or logged."""
import json
import math
import subprocess
import time

def analyze_packets(report):
    streams = report.get("streams", [])
    audio = next((s for s in streams if s.get("codec_type") == "audio"), {})
    video = next((s for s in streams if s.get("codec_type") == "video"), {})
    pts = []
    missing = 0
    for p in report.get("packets", []):
        if not audio or p.get("stream_index") != audio.get("index"):
            continue
        try:
            v = float(p["pts_time"])
            if not math.isfinite(v):
                raise ValueError()
            pts.append(v)
        except (KeyError, TypeError, ValueError):
            missing += 1
    deltas = [b-a for a,b in zip(pts, pts[1:])]
    gap = max(deltas, default=0)
    span = pts[-1] - pts[0] if len(pts) > 1 else 0
    backwards = sum(d <= 0 for d in deltas)
    return {
        "audio_codec": "opus" if audio.get("codec_name") == "opus" else "other_or_missing",
        "video_codec": "h264" if video.get("codec_name") == "h264" else "other_or_missing",
        "audio_packets": len(pts), "audio_span_s": round(span, 2),
        "max_audio_pts_step_ms": round(gap * 1000, 1),
        "audio_steps_over_100ms": sum(d > .100001 for d in deltas),
        "non_increasing_audio_pts": backwards, "missing_audio_pts": missing,
        "video_packets": sum(1 for p in report.get("packets", []) if video and p.get("stream_index") == video.get("index")),
        "sample_pass": bool(audio.get("codec_name") == "opus" and video.get("codec_name") == "h264"
                            and span >= 7 and len(pts) >= 100 and 0 < gap <= .100001
                            and not backwards and not missing
                            and any(video and p.get("stream_index") == video.get("index") for p in report.get("packets", []))),
    }

def monitor_output(stop, password, note_video=None):
    # Probe the same RTSP endpoint as the test player, not a second camera session.
    # Wait for publisher startup. Never print the URL, password, stderr or packet payload.
    if stop.wait(15):
        return
    while not stop.is_set():
        p = None
        video_ok = False
        try:
            start = time.monotonic()
            url = "rtsp://heru_trial:" + password + "@127.0.0.1:8554/nanit"
            p = subprocess.Popen([
                "ffprobe", "-v", "error", "-rtsp_transport", "tcp",
                "-read_intervals", "%+10", "-show_streams", "-show_packets",
                "-show_entries", "stream=index,codec_name,codec_type:packet=stream_index,pts_time",
                "-of", "json", url,
            ], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
            deadline = start + 25
            while not stop.is_set() and time.monotonic() < deadline:
                try:
                    output, _ = p.communicate(timeout=.5)
                    if p.returncode == 0:
                        result = analyze_packets(json.loads(output))
                        result["wall_sample_s"] = round(time.monotonic()-start, 1)
                        # Missing audio is degraded, not a video outage.
                        video_ok = result["video_codec"] == "h264" and result["video_packets"] > 0
                        print("HORUS outgoing RTSP sample: " + json.dumps(result), flush=True)
                    else:
                        print("HORUS outgoing RTSP sample: probe failed", flush=True)
                    break
                except subprocess.TimeoutExpired:
                    continue
            else:
                if not stop.is_set():
                    print("HORUS outgoing RTSP sample: timeout", flush=True)
        except (OSError, ValueError, TypeError):
            print("HORUS outgoing RTSP sample: unavailable", flush=True)
        finally:
            if p is not None and p.poll() is None:
                p.kill()
                p.communicate()
        if note_video is not None and not stop.is_set():
            note_video(video_ok)
        if stop.wait(45):
            return
