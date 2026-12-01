"""Native household watchdog for verified nursery playback failures.

Only a fresh, active, authenticated report can cause a bounded probe of the
existing local relay. Never operate the original Nanit or other cameras.
"""
import asyncio
import logging
import time
from datetime import timedelta
from urllib.parse import urlsplit

CAMERA="camera.bedroom_heru_trial"
POWER="switch.herus_room_herus_nanit_camera_power"
TITLE="002bc97a_horus_nanit_relay"
SENSOR="sensor.horus_watchdog_nanit_playback"
SOURCE="horus_watchdogs_nanit_v1"
LOG=logging.getLogger(__name__)
HOSTS={"002bc97a-horus-nanit-relay","002bc97a_horus_nanit_relay"}
FRESH=9
COOLDOWN=300

def valid_source(url):
    try:
        x=urlsplit(url)
        return (x.scheme=="rtsp" and x.hostname in HOSTS and x.port==8554
                and x.path=="/nanit" and x.username=="heru_trial"
                and bool(x.password) and not x.query and not x.fragment)
    except (TypeError,ValueError,AttributeError):
        return False

class Policy:
    def __init__(self,clock=time.monotonic):
        self.clock=clock;self.reports={};self.last_attempt=-1e20
        self.attempted=False;self.started=clock()
    def clean(self):
        now=self.clock()
        self.reports={k:v for k,v in self.reports.items() if 0<=now-v[2]<=30}
    def report(self,key,status):
        self.clean();now=self.clock()
        if key not in self.reports and len(self.reports)>=16:return
        old=self.reports.get(key)
        if status=="live":
            self.reports[key]=(status,now,now,1)
            self.attempted=False
        elif old and old[0]=="stalled" and 4<=now-old[2]<=FRESH:
            self.reports[key]=(status,old[1],now,old[3]+1)
        elif old and old[0]=="stalled" and now-old[2]<4:
            return
        else:self.reports[key]=(status,now,now,1)
    def candidate(self):
        self.clean();now=self.clock()
        if self.attempted or now-self.started<60 or now-self.last_attempt<COOLDOWN:return None
        if any(v[0]=="live" and now-v[2]<=FRESH for v in self.reports.values()):return None
        return next((k for k,v in self.reports.items() if v[0]=="stalled" and v[3]>=3 and now-v[1]>=10 and now-v[2]<=FRESH),None)
    def attempted_now(self):
        self.attempted=True;self.last_attempt=self.clock()

def probe(url):
    # PyAV consumes the existing go2rtc RTSP output only, not Nanit directly.
    # No frames saved, no URLs/logged exceptions, no new Nanit session.
    if not valid_source(url):return False
    import av
    end=time.monotonic()+9
    seen={"audio":set(),"video":set()}
    try:
        with av.open(url,mode="r",options={"rtsp_transport":"tcp"},timeout=(3,3)) as stream:
            for i,packet in enumerate(stream.demux()):
                if i>=500 or time.monotonic()>end:return False
                kind=packet.stream.type
                if kind in seen and packet.pts is not None and packet.size>0:
                    if len(seen[kind])<2:seen[kind].add(packet.pts)
                if all(len(v)>=2 for v in seen.values()):return True
    except Exception:
        return False
    return False

async def setup(hass):
    from homeassistant.components.camera import async_get_stream_source
    from homeassistant.config_entries import ConfigEntryState
    from homeassistant.const import EVENT_HOMEASSISTANT_STOP
    from homeassistant.helpers import entity_registry as er
    from homeassistant.helpers.event import async_track_time_interval
    from homeassistant.helpers.service import async_register_admin_service
    import voluptuous as vol
    policy=Policy()
    task=None
    stopped=False
    next_probe=0
    def publish(state):
        hass.states.async_set(SENSOR,state,{"friendly_name":"HORUS Nanit playback watchdog","source":SOURCE})
    publish("waiting_for_playback")
    def entry():
        row=er.async_get(hass).async_get(CAMERA)
        e=hass.config_entries.async_get_entry(row.config_entry_id) if row and row.platform=="generic" and row.config_entry_id else None
        return e if e and e.domain=="generic" and e.title==TITLE and e.state==ConfigEntryState.LOADED else None
    def powered():
        state=hass.states.get(POWER)
        return state is not None and state.state=="on"
    async def recover(key):
        nonlocal next_probe
        try:
            e=entry()
            if not e or not powered():publish("target_unverified");return
            url=await asyncio.wait_for(async_get_stream_source(hass,CAMERA),timeout=4)
            if not valid_source(url):publish("relay_source_unverified");return
            publish("checking_relay")
            ok=await hass.async_add_executor_job(probe,url)
            if not ok:publish("relay_unverified");return
            # Playback demand may have ended or another viewer recovered while probing.
            if stopped or policy.candidate()!=key or entry() is not e or not powered():return
            policy.attempted_now()
            publish("reloading_generic_camera")
            LOG.info("HORUS_NANIT_WATCHDOG confirmed playback stall; reloading verified Generic Camera entry")
            result=await hass.config_entries.async_reload(e.entry_id)
            publish("awaiting_playback_verification" if result else "reload_failed")
        except asyncio.CancelledError:
            raise
        except Exception:
            publish("recovery_error")
            LOG.warning("HORUS_NANIT_WATCHDOG recovery unavailable")
        finally:
            next_probe=time.monotonic()+60
    async def report(call):
        owner=call.context.user_id
        user=await hass.auth.async_get_user(owner) if owner else None
        if not user or not user.is_active or not user.is_admin:return
        status=call.data["status"]
        policy.report((owner,call.data["session"]),status)
        if status=="live":publish("playback_verified")
    schema=vol.Schema({vol.Required("session"):vol.Match(r"^[a-f0-9]{32}$"),vol.Required("status"):vol.In(["live","stalled"])})
    async_register_admin_service(hass,"horus_watchdogs","nanit_playback_report",report,schema=schema)
    async def tick(_now):
        nonlocal task
        if stopped or task and not task.done() or time.monotonic()<next_probe:return
        key=policy.candidate()
        if key is not None:task=hass.async_create_task(recover(key))
    unsubscribe=async_track_time_interval(hass,tick,timedelta(seconds=5))
    async def stop(_event):
        nonlocal stopped
        stopped=True;unsubscribe()
        if task and not task.done():task.cancel()
    hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP,stop)
