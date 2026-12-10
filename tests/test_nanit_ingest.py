"""horus_nanit_motion 1.3.0: cloud/local arbitration. ALL DATA SYNTHETIC.

Reproduces the production miss of 2026-12-10 13:54:08 (Nanit cloud MOTION while REFLEX was
local_ready, never published by 1.2.1) and the other silent-drop paths, through the real
async_setup with explicit Home Assistant fakes.
"""
import asyncio
import json
import importlib
import shutil
import sys
import tempfile
import time
import types
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1] / "horus_dashboard_manager"
NEW = ROOT / "nanit_ingest_payload"
OLD = ROOT / "sentinel_payload"


def ha_fakes(store_data):
    mods = {}
    def mod(name, **attrs):
        m = types.ModuleType(name); m.__dict__.update(attrs); mods[name] = m; return m
    class Store:
        def __init__(self, hass, version, key): self.key = key
        async def async_load(self): return store_data.get(self.key)
        def async_delay_save(self, fn, delay): store_data[self.key] = json.loads(json.dumps(fn()))
        async def async_save(self, data): store_data[self.key] = json.loads(json.dumps(data))
    mod("homeassistant"); mod("homeassistant.helpers")
    mod("homeassistant.core", callback=lambda f: f, SupportsResponse=SimpleNamespace(ONLY="only"))
    mod("homeassistant.helpers.storage", Store=Store)
    mod("homeassistant.const", EVENT_HOMEASSISTANT_STOP="stop")
    mod("homeassistant.exceptions", Unauthorized=type("Unauthorized", (Exception,), {}))
    timers = []
    mod("homeassistant.helpers.event", async_track_time_interval=lambda hass, fn, delta: timers.append(fn) or (lambda: None))
    mod("homeassistant.helpers.entity_registry", async_get=lambda hass: hass.registry)
    return mods


class Coordinator:
    def __init__(self):
        self.last_update_success, self.data, self.listeners = True, [], []
    def async_add_listener(self, fn):
        self.listeners.append(fn)
        return lambda: self.listeners.remove(fn)
    def poll(self, *events):
        self.data = list(events)
        for fn in list(self.listeners):
            fn()


def msg(ident, ts, kind="MOTION"):
    return SimpleNamespace(id=ident, timestamp=ts, event_type=kind)


class Hass:
    def __init__(self, coordinator):
        self.published = []
        self.state = {}
        entity = SimpleNamespace(platform="nanit", config_entry_id="e1", unique_id="cam1_cloud_motion")
        self.registry = SimpleNamespace(async_get=lambda eid: entity)
        entry = SimpleNamespace(domain="nanit", runtime_data=SimpleNamespace(cameras={"cam1": SimpleNamespace(cloud_coordinator=coordinator)}))
        self.config_entries = SimpleNamespace(async_get_entry=lambda eid: entry)
        self.services = SimpleNamespace(async_register=lambda *a, **k: None)
        self.bus = SimpleNamespace(async_listen_once=lambda ev, fn: setattr(self, "stop", fn))
        self.auth = SimpleNamespace(async_get_user=None)
        self.states = SimpleNamespace(async_set=self._set, get=lambda eid: self.state.get(eid))
    def _set(self, eid, state, attrs):
        self.state[eid] = SimpleNamespace(state=state, attributes=attrs)
        if eid == "sensor.horus_nanit_motion_event" and attrs.get("event_id"):
            self.published.append(dict(attrs, state=state))


class Runtime:
    """Loads a payload directory as a package and runs async_setup against the fakes."""
    def __init__(self, payload, store_data, coordinator):
        self.tmp = tempfile.mkdtemp()
        pkg = "nanit_pkg_%d" % id(self)
        shutil.copytree(payload, Path(self.tmp) / pkg)
        self.fakes = ha_fakes(store_data)
        self.reflex = {}
        sys.path.insert(0, self.tmp)
        saved = {k: sys.modules.get(k) for k in self.fakes}
        sys.modules.update(self.fakes)
        try:
            self.m = importlib.import_module(pkg)
            reflex_mod = importlib.import_module(pkg + ".reflex")
            async def setup(hass, on_motion, on_health):
                self.reflex.update(motion=on_motion, health=on_health)
            reflex_mod.setup = setup
            self.hass = Hass(coordinator)
            asyncio.run(self.m.async_setup(self.hass, {}))
        finally:
            for k, v in saved.items():
                if v is None: sys.modules.pop(k, None)
                else: sys.modules[k] = v
            sys.path.remove(self.tmp)
    def close(self):
        shutil.rmtree(self.tmp, ignore_errors=True)
    def diag(self):
        return self.hass.state["sensor.horus_reflex_motion_diagnostics"].attributes["cloud_arbitration"]


class Base(unittest.TestCase):
    payload = NEW
    def start(self, store=None, now=None):
        self.store = {} if store is None else store
        self.coord = Coordinator()
        self.rt = Runtime(self.payload, self.store, self.coord)
        self.addCleanup(self.rt.close)
        return self.rt


class ProductionMiss(Base):
    def test_cloud_motion_while_reflex_ready_is_published_with_provenance(self):
        rt = self.start()
        now = time.time()
        self.coord.poll(msg(1, now - 300))                      # first observation seeds, never replays
        rt.reflex["health"](True)                               # REFLEX local_ready, as at 13:54
        rt.reflex["motion"](now - 436)                          # last REFLEX event long before
        self.coord.poll(msg(1, now - 300), msg(2, now - 12))    # cloud MOTION REFLEX did not see
        cloud = [p for p in rt.hass.published if p["detector"] == "cloud"]
        self.assertEqual(len(cloud), 1)
        self.assertAlmostEqual(datetime.fromisoformat(cloud[0]["state"]).timestamp(), now - 12, places=3)  # original detection time
        self.assertEqual(cloud[0]["provenance"]["kind"], "cloud_fallback")
        self.assertEqual(cloud[0]["provenance"]["reason"], "reflex_no_detection")
        d = rt.diag()
        self.assertEqual((d["counts"]["published_fallback"], d["counts"]["reflex_missed"], d["counts"]["stale"]), (1, 1, 1))

    def test_1_2_1_drops_the_same_motion_silently(self):
        """Regression proof: the production payload publishes nothing for this sequence."""
        self.payload = OLD
        rt = self.start()
        now = time.time()
        self.coord.poll(msg(1, now - 300))
        rt.reflex["health"](True)
        rt.reflex["motion"](now - 436)
        self.coord.poll(msg(1, now - 300), msg(2, now - 12))
        self.assertEqual([p for p in rt.hass.published if p["detector"] == "cloud"], [])


class Arbitration(Base):
    def test_same_motion_seen_by_both_is_published_once(self):
        rt = self.start()
        now = time.time()
        self.coord.poll()
        self.coord.poll(msg(0, now - 400))                      # cursor exists now
        rt.reflex["health"](True)
        rt.reflex["motion"](now - 20)
        local_id = rt.hass.published[-1]["event_id"]
        self.coord.poll(msg(0, now - 400), msg(5, now - 15))   # cloud lags REFLEX by 5 s
        self.assertEqual([p["detector"] for p in rt.hass.published], ["reflex"])
        last = rt.diag()["recent"][-1]
        self.assertEqual((last["outcome"], last["matched_event_id"], last["matched_offset_s"]),
                         ("duplicate_of_local", local_id, -5.0))

    def test_several_events_in_one_poll_are_each_judged(self):
        rt = self.start()
        now = time.time()
        self.coord.poll(msg(0, now - 500))
        rt.reflex["health"](True)
        rt.reflex["motion"](now - 50)
        self.coord.poll(msg(0, now - 500), msg(7, now - 85), msg(8, now - 49), msg(9, now - 5))
        outcomes = [(d["outcome"], round(time.time() - datetime.fromisoformat(d["cloud_at"]).timestamp()))
                    for d in rt.diag()["recent"][-3:]]
        self.assertEqual(len(outcomes), 3)
        cloud = [p for p in rt.hass.published if p["detector"] == "cloud"]
        self.assertEqual(len(cloud), 1)              # the one older than the published REFLEX event is not published
        outcomes = [d["outcome"] for d in rt.diag()["recent"][-3:]]
        self.assertEqual(outcomes, ["superseded_by_newer", "duplicate_of_local", "published_fallback"])
        stamps = [datetime.fromisoformat(p["state"]).timestamp() for p in rt.hass.published]
        self.assertEqual(stamps, sorted(stamps), "the stream never moves backwards")

    def test_reflex_not_ready_reason(self):
        rt = self.start()
        now = time.time()
        self.coord.poll(msg(0, now - 500))
        self.coord.poll(msg(0, now - 500), msg(1, now - 3))
        cloud = [p for p in rt.hass.published if p["detector"] == "cloud"]
        self.assertEqual(cloud[0]["provenance"]["reason"], "reflex_not_ready")
        self.assertEqual(rt.diag()["counts"]["reflex_missed"], 0)

    def test_stale_cloud_report_recorded_not_published(self):
        sys.path.insert(0, str(NEW)); import ingest; sys.path.remove(str(NEW))
        now = time.time()
        arb = ingest.Arbiter(started=now - 1000)                 # observer running for 1000 s
        self.assertEqual(arb.judge([msg(0, now - 1100)], now - 999, True), [])  # pre-start event: seed
        self.assertEqual(arb.decisions[-1]["outcome"], "startup_seed")
        self.assertEqual(arb.judge([msg(0, now - 1100), msg(1, now - 120)], now, True), [])
        self.assertEqual((arb.decisions[-1]["outcome"], arb.decisions[-1]["reason"]), ("stale", "cloud_report_too_late"))
        arb2 = ingest.Arbiter(saved=arb.snapshot(), started=now - 60)            # Core restarted 60 s ago
        self.assertEqual(arb2.judge([msg(2, now - 150)], now, True), [])
        self.assertEqual((arb2.decisions[-1]["outcome"], arb2.decisions[-1]["reason"]), ("stale", "restart_gap"))
        self.assertEqual(arb2.counts["stale"], 2)                                # counts persist across restart

    def test_repeated_polls_never_republish(self):
        rt = self.start()
        now = time.time()
        self.coord.poll(msg(0, now - 500))
        for _ in range(5):
            self.coord.poll(msg(0, now - 500), msg(1, now - 3))
        self.assertEqual(len([p for p in rt.hass.published if p["detector"] == "cloud"]), 1)

    def test_sound_events_ignored(self):
        rt = self.start()
        now = time.time()
        self.coord.poll(msg(0, now - 500))
        self.coord.poll(msg(0, now - 500), msg(1, now - 3, "SOUND"))
        self.assertEqual(rt.hass.published, [])


class ReviewFindings(Base):
    def test_empty_first_poll_then_fresh_motion_is_published(self):
        # Review #1: the first observation is the first successful update, even an empty one.
        rt = self.start()
        now = time.time()
        rt.reflex["health"](True)
        self.coord.poll()                                        # no events yet
        self.coord.poll(msg(1, time.time() - 0.5))               # REFLEX missed it
        cloud = [p for p in rt.hass.published if p["detector"] == "cloud"]
        self.assertEqual(len(cloud), 1)
        self.assertEqual(rt.diag()["counts"]["startup_seed"], 0)

    def test_fresh_motion_in_first_ever_poll_after_start_is_published(self):
        rt = self.start()
        self.coord.poll(msg(1, time.time() - 0.2))               # happened after the observer started
        self.assertEqual(len([p for p in rt.hass.published if p["detector"] == "cloud"]), 1)

    def test_cloud_first_then_reflex_same_motion_is_one_event(self):
        # Review #2: cloud reports before REFLEX; REFLEX then detects the same motion.
        rt = self.start()
        now = time.time()
        self.coord.poll(msg(0, now - 500))
        rt.reflex["health"](True)
        self.coord.poll(msg(0, now - 500), msg(1, now - 12))     # published as fallback
        rt.reflex["motion"](now - 9)                             # same motion, REFLEX late
        self.assertEqual([p["detector"] for p in rt.hass.published], ["cloud"])
        last = rt.diag()["recent"][-1]
        self.assertEqual((last["outcome"], last["matched_event_id"]), ("local_after_fallback", rt.hass.published[0]["event_id"]))
        rt.reflex["motion"](now + 60)                            # a genuinely later motion still publishes
        self.assertEqual([p["detector"] for p in rt.hass.published], ["cloud", "reflex"])

    def test_future_cloud_clock_never_suppresses_reflex(self):
        # Review #4: a cloud timestamp ahead of HA's clock is clamped for ordering.
        rt = self.start()
        now = time.time()
        self.coord.poll(msg(0, now - 500))
        rt.reflex["health"](True)
        self.coord.poll(msg(0, now - 500), msg(1, time.time() + 4))
        cloud = rt.hass.published[-1]
        self.assertLessEqual(datetime.fromisoformat(cloud["state"]).timestamp(), time.time())
        self.assertAlmostEqual(datetime.fromisoformat(cloud["provenance"]["cloud_reported_at"]).timestamp(), now + 4, delta=1)
        rt.reflex["motion"](time.time() + 40)                    # later REFLEX motion is not dropped
        self.assertEqual(rt.hass.published[-1]["detector"], "reflex")

    def test_out_of_order_reflex_is_recorded_and_still_matches(self):
        # Review #5: a dropped REFLEX event is a decision and still suppresses its cloud copy.
        rt = self.start()
        now = time.time()
        self.coord.poll(msg(0, now - 500))
        rt.reflex["health"](True)
        rt.reflex["motion"](now - 5)
        rt.reflex["motion"](now - 40)                            # older than published
        self.assertEqual(rt.diag()["counts"]["local_out_of_order"], 1)
        self.coord.poll(msg(0, now - 500), msg(1, now - 38))
        self.assertEqual([p["detector"] for p in rt.hass.published], ["reflex"])
        self.assertEqual(rt.diag()["recent"][-1]["outcome"], "duplicate_of_local")

    def test_idless_events_at_close_times_are_distinct(self):
        # Review #6.
        sys.path.insert(0, str(NEW)); import ingest; sys.path.remove(str(NEW))
        now = time.time()
        evs = [SimpleNamespace(timestamp=now - 10.0001, event_type="MOTION"), SimpleNamespace(timestamp=now - 10.0002, event_type="MOTION")]
        self.assertEqual(len({k for k, _ in ingest.cloud_events(evs, now)}), 2)

    def test_publish_failure_is_recorded_not_raised(self):
        # Review #8: an exception during publication never escapes into Nanit's listeners.
        rt = self.start()
        now = time.time()
        self.coord.poll(msg(0, now - 500))
        real = rt.hass.states.async_set
        def boom(eid, state, attrs):
            if eid == "sensor.horus_nanit_motion_event" and attrs.get("detector") == "cloud":
                raise RuntimeError("state machine full")
            return real(eid, state, attrs)
        rt.hass.states.async_set = boom
        self.coord.poll(msg(0, now - 500), msg(1, now - 3))      # must not raise
        rt.hass.states.async_set = real
        self.coord.poll(msg(0, now - 500), msg(1, now - 3))
        self.assertEqual(rt.diag()["counts"]["publish_failed"], 1)
        self.assertEqual(rt.diag()["counts"]["published_fallback"], 0)


class Restart(Base):
    def test_motion_during_restart_is_published_once_and_old_ones_recorded(self):
        store = {}
        rt = self.start(store)
        now = time.time()
        self.coord.poll(msg(0, now - 500), msg(1, now - 200))
        asyncio.run(rt.hass.stop(None))                          # persisted cursor
        # Core restarts; while it was down Nanit recorded two motions.
        rt2 = self.start(store)
        self.coord.poll(msg(0, now - 500), msg(1, now - 200), msg(2, now - 150), msg(3, now - 30))
        cloud = [p for p in rt2.hass.published if p["detector"] == "cloud"]
        self.assertEqual(len(cloud), 1)                          # the fresh one, never a replay of seen ones
        self.assertAlmostEqual(datetime.fromisoformat(cloud[0]["state"]).timestamp(), now - 30, places=3)
        reasons = [(d["outcome"], d["reason"]) for d in rt2.diag()["recent"]]
        self.assertIn(("stale", "restart_gap"), reasons)
        self.assertNotIn("startup_seed", [o for o, _ in reasons])

    def test_reflex_history_survives_restart_for_matching(self):
        store = {}
        rt = self.start(store)
        now = time.time()
        self.coord.poll(msg(0, now - 500))
        rt.reflex["health"](True)
        rt.reflex["motion"](now - 10)
        asyncio.run(rt.hass.stop(None))
        rt2 = self.start(store)
        self.coord.poll(msg(0, now - 500), msg(1, now - 4))
        self.assertEqual([p for p in rt2.hass.published if p["detector"] == "cloud"], [])
        self.assertEqual(rt2.diag()["recent"][-1]["outcome"], "duplicate_of_local")


class Unchanged(unittest.TestCase):
    def test_reflex_and_timing_byte_identical(self):
        for name in ("reflex.py", "timing.py", "services.yaml"):
            self.assertEqual((NEW / name).read_bytes(), (OLD / name).read_bytes(), name)

    def test_no_new_requests(self):
        src = (NEW / "__init__.py").read_text() + (NEW / "ingest.py").read_text()
        for word in ("async_request_refresh", "async_refresh", "aiohttp", "client.", "import requests", "requests."):
            self.assertNotIn(word, src)


if __name__ == "__main__":
    unittest.main()
