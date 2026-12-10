"""REFLEX: local-only, bounded nursery motion detection from the existing relay.

Never connects to the physical camera, saves frames, or restarts video services.
A single low-resolution grayscale sample path emits event timestamps immediately.
"""
import asyncio
import logging
import math
import statistics
import threading
import time
from datetime import timedelta
from urllib.parse import urlsplit

LOG = logging.getLogger(__name__)
CAMERA = "camera.bedroom_heru_trial"
POWER = "switch.herus_room_herus_nanit_camera_power"
TITLE = "002bc97a_horus_nanit_relay"
HOSTS = {"002bc97a-horus-nanit-relay", "002bc97a_horus_nanit_relay"}
SENSOR = "sensor.horus_reflex_motion_health"
WIDTH, HEIGHT = 128, 72
INTERVAL = 0.125
CPU_BUDGET = 0.55

def valid_source(url):
    try:
        x = urlsplit(url)
        return (x.scheme == "rtsp" and x.hostname in HOSTS and x.port == 8554
                and x.path == "/nanit" and x.username == "heru_trial"
                and bool(x.password) and not x.query and not x.fragment)
    except (TypeError, ValueError, AttributeError):
        return False

class Detector:
    """Two localized changes within a three-sample window, with quiet rearm."""
    def __init__(self):
        self.previous = None
        self.hits = []
        self.armed = False
        self.quiet_since = None
        self.last_event = -math.inf
        self.start = None

    def feed(self, gray, now):
        if len(gray) != WIDTH * HEIGHT:
            raise ValueError("invalid sample")
        previous, self.previous = self.previous, gray
        if previous is None:
            self.start = now
            self.quiet_since = now
            return False
        delta = [int(a) - int(b) for a, b in zip(gray, previous)]
        offset = statistics.median(delta)
        noise = statistics.median(abs(x-offset) for x in delta)
        threshold = max(12, min(30, 8 + 4 * noise))
        tiles = [0] * ((WIDTH//8) * (HEIGHT//8))
        changed = 0
        for i, v in enumerate(delta):
            if abs(v-offset) >= threshold:
                changed += 1
                tiles[(i//WIDTH//8)*(WIDTH//8)+(i%WIDTH//8)] += 1
        # Broad changes and automatic IR/exposure transitions are not motion.
        global_change = abs(offset) > 18 or changed > len(delta)*0.55 or noise > 12
        localized = not global_change and changed >= 24 and max(tiles) >= 8
        if global_change:
            self.hits.clear()
            self.armed = False
            self.quiet_since = None
            return False
        if not localized:
            if self.quiet_since is None:
                self.quiet_since = now
            if now-self.quiet_since >= 0.45 and now-self.start >= 0.6:
                self.armed = True
        else:
            self.quiet_since = None
            self.hits.append(now)
        self.hits = [t for t in self.hits if now-t <= 0.40]
        if localized and self.armed and len(self.hits)>=2 and now-self.last_event>=0.65:
            self.last_event = now
            self.armed = False
            self.hits.clear()
            return True
        return False

def worker(url, stop, report, emit, *, clock=time.monotonic, wall=time.time):
    """One additional subscriber to go2rtc, not an additional Nanit session."""
    if not valid_source(url):
        report("source_unverified", 0.0, 0.0)
        return
    status = "connecting"
    report(status, 0.0, 0.0)
    try:
        import av
        with av.open(url, mode="r", options={"rtsp_transport":"tcp","fflags":"discardcorrupt"},
                     timeout=(3, 3)) as container:
            stream = container.streams.video[0]
            stream.codec_context.thread_count = 1
            detector = Detector()
            last_sample = -math.inf
            last_report = clock()
            cpu_start = time.thread_time()
            cpu_window = clock()
            samples = 0
            cpu = 0.0
            excessive = 0
            base_pts = base_clock = None
            for frame in container.decode(stream):
                if stop.is_set():
                    break
                now = clock()
                if frame.pts is None or frame.time_base is None:
                    continue
                pts = float(frame.pts * frame.time_base)
                if base_pts is None:
                    base_pts, base_clock = pts, now
                lag = (now-base_clock)-(pts-base_pts)
                # Reject delayed/bursty frames rather than publishing old motion.
                if abs(lag)>1.0 or now-last_sample>2 and last_sample!=-math.inf:
                    base_pts,base_clock=pts,now
                    detector=Detector()
                    status="warming"
                    report(status,cpu,0.0)
                if now-last_sample < INTERVAL:
                    continue
                last_sample = now
                sample_at = wall()
                plane = frame.reformat(width=WIDTH,height=HEIGHT,format="gray").planes[0]
                raw = bytes(plane)
                gray = b"".join(raw[y*plane.line_size:y*plane.line_size+WIDTH] for y in range(HEIGHT))
                motion = detector.feed(gray, now)
                samples += 1
                elapsed = now-cpu_window
                if elapsed>=5:
                    cpu = (time.thread_time()-cpu_start)/elapsed
                    excessive = excessive+1 if cpu>CPU_BUDGET else 0
                    cpu_start,cpu_window=time.thread_time(),now
                    if excessive>=2:
                        report("cpu_backoff",cpu,0.0)
                        return
                # Report readiness before emitting the very first qualified
                # motion; do not wait for the one-second telemetry interval.
                ready=detector.start is not None and now-detector.start>=0.6
                if ready and status!="local_ready":
                    status="local_ready"
                    report(status,cpu,samples/max(now-last_report,0.125))
                if now-last_report>=1:
                    rate=samples/(now-last_report)
                    status="local_ready" if ready else "warming"
                    report(status,cpu,rate)
                    samples,last_report=0,now
                if motion and status=="local_ready":
                    emit(wall(), sample_at)
            if not stop.is_set():
                report("stream_ended",cpu,0.0)
    except Exception:
        # FFmpeg exceptions may contain credentials; deliberately omit them.
        if not stop.is_set():
            report("stream_unavailable",0.0,0.0)

async def setup(hass, on_motion, on_health):
    from homeassistant.components.camera import async_get_stream_source
    from homeassistant.config_entries import ConfigEntryState
    from homeassistant.const import EVENT_HOMEASSISTANT_STOP
    from homeassistant.helpers import entity_registry as er
    from homeassistant.helpers.event import async_track_time_interval
    from homeassistant.core import callback

    stop = threading.Event()
    thread = None
    session_stop = None
    generation = 0
    next_attempt = 0.0
    last_heartbeat = 0.0
    status = "waiting"
    last_status = None
    cpu = rate = 0.0

    def power_on():
        s=hass.states.get(POWER)
        return s is not None and s.state=="on"

    def entry():
        row=er.async_get(hass).async_get(CAMERA)
        e=hass.config_entries.async_get_entry(row.config_entry_id) if row and row.platform=="generic" and row.config_entry_id else None
        return e if e and e.domain=="generic" and e.title==TITLE and e.state==ConfigEntryState.LOADED else None

    @callback
    def health(g, phase, usage, fps):
        nonlocal status,last_heartbeat,next_attempt,last_status,cpu,rate
        if stop.is_set() or g!=generation or (phase=="local_ready" and (not power_on() or (session_stop and session_stop.is_set()))):
            return
        status, cpu, rate = phase, usage, fps
        if phase=="local_ready":
            last_heartbeat=time.monotonic()
        on_health(phase=="local_ready")
        if phase=="cpu_backoff":
            next_attempt=time.monotonic()+300
        elif phase in ("stream_unavailable","stream_ended","source_unverified"):
            next_attempt=time.monotonic()+30
        attrs={"friendly_name":"HORUS REFLEX motion health","sample_target_hz":8,
               "sample_hz":round(fps,2),"worker_cpu_cores":round(usage,3),
               "source":"existing_local_relay","cloud_fallback":phase!="local_ready"}
        if phase!=last_status:
            LOG.info("HORUS_REFLEX %s",phase)
            last_status=phase
        hass.states.async_set(SENSOR,phase,attrs)

    @callback
    def motion(g, at, sample_at):
        if (not stop.is_set() and g==generation and status=="local_ready" and power_on()
                and 0<=time.time()-at<=2 and time.monotonic()-last_heartbeat<=3):
            on_motion(at, sample_at)

    async def tick(_now=None):
        nonlocal thread, session_stop, generation, next_attempt
        if stop.is_set():
            return
        if not power_on() or not entry():
            if session_stop:session_stop.set()
            health(generation,"waiting_target",0.0,0.0)
            return
        if thread and thread.is_alive():
            if status=="local_ready" and time.monotonic()-last_heartbeat>3:
                if session_stop:session_stop.set()
                health(generation,"stream_unavailable",0.0,0.0)
            return
        if time.monotonic()<next_attempt:
            return
        # Reserve a retry window before the await: no duplicate stream workers.
        next_attempt=time.monotonic()+10
        try:
            url=await asyncio.wait_for(async_get_stream_source(hass,CAMERA),timeout=4)
        except Exception:
            health(generation,"source_unverified",0.0,0.0)
            return
        if stop.is_set() or not power_on() or not entry() or not valid_source(url):
            health(generation,"source_unverified",0.0,0.0)
            return
        generation+=1;g=generation
        session_stop=threading.Event()
        def enqueue(fn,*args):
            if not stop.is_set():
                try:hass.loop.call_soon_threadsafe(fn,g,*args)
                except RuntimeError:pass
        thread=threading.Thread(target=worker,args=(url,session_stop,
            lambda *a:enqueue(health,*a),lambda at,sample_at:enqueue(motion,at,sample_at)),name="horus-reflex",daemon=True)
        thread.start()

    health(generation,"waiting",0.0,0.0)
    unsubscribe=async_track_time_interval(hass,tick,timedelta(seconds=2))
    async def shutdown(_event):
        stop.set();unsubscribe()
        if session_stop:session_stop.set()
    hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP,shutdown)
    hass.async_create_task(tick())
