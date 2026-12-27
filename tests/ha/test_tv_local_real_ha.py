"""TV power over the home network, on a real Home Assistant core with its real Samsung TV and Wake-on-LAN integrations.

The TV is simulated below those integrations (their bridge and the packet sender), so the integration's own 20 seconds of
assumed "off", its polling and its toggling power key are the real ones. Time is compressed 20 times. No device is contacted.
"""
import asyncio
import json
import re
import sys
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

import pytest
from homeassistant.config_entries import ConfigEntry
from homeassistant.setup import async_setup_component

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "horus_dashboard_manager"))
import tv_local_presets as L
import living_remote_presets as R
import tv_home_presets as H

SPEED = 20
LIVING, BEDROOM, ATV = L.LIVING, L.BEDROOM, R.ATV
MACS = {"living": "aa:bb:cc:00:00:01", "bedroom": "aa:bb:cc:00:00:02"}


class Tv:
    """What the physical TV does. `delay`: seconds until a change is reported. A key press toggles, also when it is off."""
    def __init__(self, hass, on, delay=2, wakes=True, obeys=True, reachable_off=True):
        self.hass, self.on, self.reported, self.delay, self.wakes, self.obeys, self.keys, self.packets = hass, on, on, delay, wakes, obeys, 0, 0
        self.reachable_off = reachable_off

    def turn(self, on):
        self.on = on
        def report(): self.reported = self.on
        self.hass.loop.call_later(self.delay / SPEED, report)

    def key(self):
        self.keys += 1
        if self.obeys: self.turn(not self.on)

    def packet(self):
        self.packets += 1
        if self.wakes and not self.on: self.turn(True)


def fast(node):
    """The same scripts with every number of seconds divided by SPEED."""
    text = json.dumps(node)
    for old, new in ((" + 22", " + %s" % (22 / SPEED)), (" + 15]", " + %s]" % (15 / SPEED)), ("< 34", "< %s" % (34 / SPEED)), (" > 30)", " > %s)" % (30 / SPEED)), ("< 56", "< %s" % (56 / SPEED)),
                     ("0.1, 58 -", "0.02, %s -" % (58 / SPEED)), ("8 if desired == 'on' else 1", "%s if desired == 'on' else %s" % (8 / SPEED, 1 / SPEED)),
                     ('"milliseconds": 150', '"milliseconds": 5'), ('"seconds": 4}', '"seconds": 0.2}'), ('"seconds": 20}', '"seconds": 1}'), ('"milliseconds": 1200', '"milliseconds": %s' % (1200 / SPEED)), ('"milliseconds": 3000', '"milliseconds": %s' % (3000 / SPEED)), ('"seconds": 3}', '"seconds": %s}' % (3 / SPEED)),
                     (" < 30 ", " < %s " % (30 / SPEED)), (" < 30)", " < %s)" % (30 / SPEED)), (" < 120 ", " < %s " % (120 / SPEED)), (" < 70 ", " < %s " % (70 / SPEED))):
        text = text.replace(old, new)
    assert not re.search(r"\+ 22\b|> 30\)|< 56|< 34|\+ 15\]|58 -", text)
    return json.loads(text)


@pytest.fixture
async def house(hass):
    from homeassistant.components.samsungtv import bridge as b, coordinator as c
    from homeassistant.helpers import device_registry as dr, entity_registry as er
    tvs = {}

    class Bridge(b.SamsungTVWSBridge):
        @property
        def tv(self): return tvs[self.host]
        async def async_device_info(self, force=False): return {"device": {"PowerState": "on" if self.tv.reported else "standby", "modelName": "UN75", "wifiMac": MACS[self.host]}}
        async def async_is_on(self): return self.tv.reported
        async def _async_send_power_off(self): self.tv.key()
        async def async_close_remote(self): pass
        async def async_request_app_list(self): self._notify_app_list_callback({})

    patches = [patch.object(b.SamsungTVBridge, "get_bridge", staticmethod(lambda h, m, host, port=None, data=None: Bridge(h, m, host, port, data))),
               patch.object(b, "SCAN_INTERVAL_PLUS_OFF_TIME", timedelta(seconds=20 / SPEED)), patch.object(c, "SCAN_INTERVAL", 10 / SPEED),
               patch("homeassistant.helpers.update_coordinator.REQUEST_REFRESH_DEFAULT_COOLDOWN", 10 / SPEED),
               patch("homeassistant.components.wake_on_lan.services.wakeonlan.send_magic_packet", lambda mac, **k: [tvs[r].packet() for r, m in MACS.items() if m == mac and r in tvs]),
               patch("homeassistant.components.ssdp.async_get_discovery_info_by_st", return_value=[])]
    for p in patches: p.start()
    assert await async_setup_component(hass, "homeassistant", {})
    assert await async_setup_component(hass, "wake_on_lan", {})
    hass.config.components.add("ssdp")
    devices, entities = dr.async_get(hass), er.async_get(hass)

    async def pair(room, entity_id):
        entry = ConfigEntry(version=2, minor_version=2, domain="samsungtv", title=room, source="user", unique_id=room, options={}, discovery_keys={}, subentries_data=(),
                            data={"host": room, "port": 8002, "method": "websocket", "mac": MACS[room], "manufacturer": "Samsung", "model": "UN75", "token": "x"})
        entities.async_get_or_create("media_player", "samsungtv", room, suggested_object_id=entity_id.split(".")[1])
        if room == "living": entities.async_get_or_create("remote", "samsungtv", room, suggested_object_id=L.LIVING_SEEN.split(".")[1])
        await hass.config_entries.async_add(entry); await hass.async_block_till_done()
        assert hass.states.get(entity_id), [s.entity_id for s in hass.states.async_all()]
        return entry

    class House: pass
    h = House(); h.tvs, h.pair, h.hass, h.sent, h.hdmi, h.calls, h.when, h.answers, h.lag, h.keys = tvs, pair, hass, [], True, [], [], True, 0, []

    async def remote(call):
        command = call.data["command"]; command = command[0] if isinstance(command, list) else command
        h.sent.append(command); h.calls.append(dict(call.data)); h.when.append(hass.loop.time())
        if not h.answers: return
        def atv(state): hass.loop.call_later(h.lag / SPEED, hass.states.async_set, ATV, state) if h.lag else hass.states.async_set(ATV, state)
        if command == "suspend":
            atv("off")
            if h.hdmi and tvs["living"].on: hass.loop.call_later(2 / SPEED, tvs["living"].turn, False)
        if command == "wakeup":
            if h.lag or hass.states.get(ATV).state not in ("playing", "paused", "buffering"): atv("idle")
            if h.hdmi and not tvs["living"].on: hass.loop.call_later(2 / SPEED, tvs["living"].turn, True)
        h.keys.append(command + " down" if command == "menu" else command)
        if call.data.get("hold_secs"):                  # as pyatv does it: nothing lets the key go if this is stopped
            await asyncio.sleep(call.data["hold_secs"] / SPEED); h.keys.append(command + " up")

    async def select(call): h.keys.append(call.data["source"])

    async def start(living=None, bedroom=None, atv="off", home=False):
        if living:
            tvs["living"] = living; await pair("living", LIVING)
            for _ in range(200):                       # the first poll
                if hass.states.get(L.LIVING_SEEN).state != "unknown": break
                await asyncio.sleep(0.02)
            assert hass.states.get(L.LIVING_SEEN).state == ("on" if living.on else "off")
        hass.states.async_set(ATV, atv)
        if bedroom:
            tvs["bedroom"] = bedroom
            other = ConfigEntry(version=1, minor_version=1, domain="dlna_dmr", title="d", source="user", unique_id="d", options={}, discovery_keys={}, subentries_data=(), data={})
            hass.config_entries._entries[other.entry_id] = other
            device = devices.async_get_or_create(config_entry_id=other.entry_id, connections={("mac", MACS["bedroom"])}, name="Bedroom TV")
            entities.async_get_or_create("media_player", "dlna_dmr", "d", suggested_object_id=BEDROOM.split(".")[1], device_id=device.id)
            hass.states.async_set(BEDROOM, "idle" if bedroom.on else "unavailable")
        hass.services.async_register("remote", "send_command", remote)
        hass.services.async_register("media_player", "select_source", select)
        assert await async_setup_component(hass, "script", {"script": fast({**R.presets(), **L.presets(), **(H.presets() if home else {})})})
        await hass.async_block_till_done()
    h.start = start
    yield h
    for p in patches: p.stop()


async def ask(hass, name, desired):
    return (await hass.services.async_call("script", name, {"desired": desired, "request_id": "r"}, blocking=True, return_response=True))["outcome"]


async def test_off_presses_the_key_once_and_waits_for_the_tv_itself(hass, house):
    tv = Tv(hass, True); await house.start(tv)
    assert await ask(hass, "horus_living_remote_power", "off") == "confirmed"
    assert (tv.on, tv.keys, tv.packets, house.sent) == (False, 1, 0, [])


async def test_off_when_already_off_never_presses_the_toggle(hass, house):
    tv = Tv(hass, False); await house.start(tv)
    assert await ask(hass, "horus_living_remote_power", "off") == "already_reported"
    assert (tv.on, tv.keys) == (False, 0)


async def test_an_old_report_of_on_is_not_trusted(hass, house):
    tv = Tv(hass, True); await house.start(tv)
    tv.on = tv.reported = False                       # its own remote, just now; Home Assistant still says on
    assert hass.states.get(LIVING).state == "on"
    assert await ask(hass, "horus_living_remote_power", "off") == "confirmed"
    assert (tv.on, tv.keys) == (False, 0)


async def test_the_apple_tv_switched_it_off_first(hass, house):
    tv = Tv(hass, True); await house.start(tv, atv="playing")
    assert await ask(hass, "horus_living_remote_power", "off") == "confirmed"
    assert (tv.on, tv.keys, house.sent) == (False, 0, ["suspend"]), "a key press would have switched it on again"


async def test_the_apple_tv_sleeps_but_hdmi_control_is_off(hass, house):
    house.hdmi = False
    tv = Tv(hass, True); await house.start(tv, atv="playing")
    assert await ask(hass, "horus_living_remote_power", "off") == "confirmed"
    assert (tv.on, tv.keys) == (False, 1)


async def test_a_tv_that_ignores_the_key_is_an_honest_failure(hass, house):
    tv = Tv(hass, True, obeys=False); await house.start(tv)
    assert await ask(hass, "horus_living_remote_power", "off") == "failed"
    assert tv.on and tv.keys == 2


async def test_a_report_rewritten_without_asking_the_tv_proves_nothing(hass, house):
    """update_entity within 10 seconds of another rewrites the old state without asking the TV."""
    tv = Tv(hass, True); await house.start(tv)
    ask_tv = lambda: hass.services.async_call("homeassistant", "update_entity", {"entity_id": LIVING}, blocking=True)
    await ask_tv(); tv.on = tv.reported = False                # its own remote, just now
    async def busy():
        for _ in range(60): await ask_tv(); await asyncio.sleep(0.5 / SPEED)
    task = hass.async_create_task(busy())
    assert await ask(hass, "horus_living_remote_power", "off") == "confirmed"
    assert (tv.on, tv.keys) == (False, 0); await task


async def test_pressing_off_on_two_screens_presses_the_key_once(hass, house):
    tv = Tv(hass, True); await house.start(tv)
    first = hass.async_create_task(ask(hass, "horus_living_remote_power", "off")); await asyncio.sleep(3 / SPEED)
    assert tv.keys == 1
    second = await ask(hass, "horus_living_remote_power", "off")
    await asyncio.gather(first, return_exceptions=True)
    assert second in ("confirmed", "already_reported") and (tv.on, tv.keys) == (False, 1)


async def test_on_wakes_it_over_the_network(hass, house):
    house.hdmi = False
    tv = Tv(hass, False, delay=4); await house.start(tv, atv="playing")
    assert await ask(hass, "horus_living_remote_power", "on") == "confirmed"
    assert tv.on and tv.keys == 0 and tv.packets >= 3


async def test_on_through_the_apple_tv_when_the_network_wake_does_not_work(hass, house):
    tv = Tv(hass, False, wakes=False); await house.start(tv)
    assert await ask(hass, "horus_living_remote_power", "on") == "confirmed"
    assert tv.on and tv.keys == 0 and house.sent == ["wakeup"]


async def test_on_when_on_changes_nothing(hass, house):
    tv = Tv(hass, True); await house.start(tv, atv="playing")
    assert await ask(hass, "horus_living_remote_power", "on") == "already_reported"
    assert tv.on and tv.keys == 0 and house.sent == []


async def test_nothing_wakes_it(hass, house):
    house.hdmi = False
    tv = Tv(hass, False, wakes=False); await house.start(tv)
    assert await ask(hass, "horus_living_remote_power", "on") == "failed" and tv.keys == 0


async def test_on_right_after_off_ends_on(hass, house):
    house.hdmi = False
    tv = Tv(hass, True); await house.start(tv)
    first = hass.async_create_task(ask(hass, "horus_living_remote_power", "off")); await asyncio.sleep(4 / SPEED)
    assert not tv.on
    assert await ask(hass, "horus_living_remote_power", "on") == "confirmed" and tv.on
    await asyncio.gather(first, return_exceptions=True)
    assert tv.keys == 1


@pytest.mark.parametrize("gap", [0.3, 1, 2, 3, 4, 6, 9, 14])
async def test_on_soon_after_off_with_the_apple_tv_awake_does_not_trust_the_old_on(hass, house, gap):
    tv = Tv(hass, True); await house.start(tv, atv="playing")
    first = hass.async_create_task(ask(hass, "horus_living_remote_power", "off")); await asyncio.sleep(gap / SPEED)
    assert await ask(hass, "horus_living_remote_power", "on") == "confirmed"
    assert tv.on and tv.reported and tv.keys == 0
    await asyncio.gather(first, return_exceptions=True)


async def test_off_right_after_on_ends_off(hass, house):
    house.hdmi = False
    tv = Tv(hass, False, delay=6); await house.start(tv)
    first = hass.async_create_task(ask(hass, "horus_living_remote_power", "on")); await asyncio.sleep(1 / SPEED)
    assert await ask(hass, "horus_living_remote_power", "off") == "confirmed" and not tv.on
    await asyncio.gather(first, return_exceptions=True)


async def test_home_wakes_a_tv_that_is_off(hass, house):
    tv = Tv(hass, False); await house.start(tv, atv="off")
    got = await hass.services.async_call("script", "horus_living_open", {"destination": "Home"}, blocking=True, return_response=True)
    assert got["outcome"] == "sent" and house.sent[-1] == "home"
    await asyncio.sleep(8 / SPEED); assert tv.on


async def test_bedroom_before_pairing_on_works_and_off_says_no_at_once(hass, house):
    tv = Tv(hass, False); await house.start(None, tv)
    async def player():
        while not tv.reported: await asyncio.sleep(0.01)
        hass.states.async_set(BEDROOM, "idle")
    task = hass.async_create_task(player())
    assert await ask(hass, "horus_bedroom_tv_power", "on") == "confirmed" and tv.on; await task
    began = hass.loop.time()
    assert await ask(hass, "horus_bedroom_tv_power", "off") == "failed" and hass.loop.time() - began < 0.5
    assert tv.keys == 0


async def test_bedroom_uses_the_samsung_integration_once_it_is_paired(hass, house):
    tv = Tv(hass, True); await house.start(None, tv)
    await house.pair("bedroom", "media_player.bedroom_paired_later")
    assert await ask(hass, "horus_bedroom_tv_power", "off") == "confirmed"
    assert (tv.on, tv.keys) == (False, 1)


async def test_no_wake_action_is_a_failure_not_a_crash(hass, house):
    house.hdmi = False
    tv = Tv(hass, False); await house.start(tv); hass.services.async_remove("wake_on_lan", "send_magic_packet")
    assert await ask(hass, "horus_living_remote_power", "on") == "failed"


def test_only_the_tv_changes_in_the_released_living_room_scripts():
    old, new = R.presets(), L.replaced()
    for name in (R.POWER, R.OPEN):
        assert new[name] != old[name] and json.dumps(new[name]).replace(L.LIVING, R.TV) == json.dumps(old[name])


async def test_the_placeholder_entry_offers_the_wake_action_and_goes_away_again(hass, house):
    """What the installer asks Home Assistant for, through the same flow."""
    import tv_local_upgrade as u
    hass.services.async_remove("wake_on_lan", "send_magic_packet"); hass.config.components.remove("wake_on_lan")
    flow = await hass.config_entries.flow.async_init("wake_on_lan", context={"source": "user"})
    assert flow["type"] == "form"
    made = await hass.config_entries.flow.async_configure(flow["flow_id"], {"mac": u.PLACEHOLDER}); await hass.async_block_till_done()
    entry = made["result"]
    assert entry.state.value == "loaded" and u.PLACEHOLDER in entry.title and hass.services.has_service("wake_on_lan", "send_magic_packet")
    await hass.config_entries.async_remove(entry.entry_id)
    assert not hass.config_entries.async_entries("wake_on_lan")


# Living room On with the Apple TV home screen (tv_home_presets.py).

async def later(house, count):
    """What the Apple TV got, once everything had time to happen."""
    for _ in range(100):
        if len(house.sent) >= count: break
        await asyncio.sleep(0.02)
    await asyncio.sleep(6 / SPEED)
    return house.sent


@pytest.mark.parametrize("atv", ["off", "standby", "paused", "idle", "playing"])
async def test_on_with_the_tv_off_wakes_both_and_goes_home_once(hass, house, atv):
    """"playing" too: with the TV off that is music, or a video nobody sees."""
    tv = Tv(hass, False); await house.start(tv, atv=atv, home=True)
    assert await ask(hass, "horus_living_remote_power", "on") == "confirmed" and tv.on and tv.keys == 0
    assert await later(house, 2) == ["wakeup", "menu"]
    assert house.calls[-1]["hold_secs"] == 1 and tv.on


async def test_the_apple_tv_does_not_wait_for_the_tv(hass, house):
    house.hdmi = False
    tv = Tv(hass, False, delay=10); await house.start(tv, atv="paused", home=True); began = hass.loop.time()
    assert await ask(hass, "horus_living_remote_power", "on") == "confirmed"
    assert house.sent == ["wakeup", "menu"] and house.when[-1] - began < 2 / SPEED


@pytest.mark.parametrize("atv, sent", [("playing", []), ("buffering", []), ("paused", ["menu"]), ("idle", ["menu"]), ("off", ["wakeup", "menu"])])
async def test_on_with_the_tv_on_never_interrupts_what_plays(hass, house, atv, sent):
    tv = Tv(hass, True); await house.start(tv, atv=atv, home=True)
    assert await ask(hass, "horus_living_remote_power", "on") == "already_reported"
    assert await later(house, len(sent)) == sent and tv.on and tv.keys == 0


async def open_app(hass, name="YouTube"):
    got = await hass.services.async_call("script", "horus_living_open", {"destination": name}, blocking=True, return_response=True)
    assert got["outcome"] == "sent"


async def test_opening_an_app_is_not_followed_by_the_home_screen(hass, house):
    tv = Tv(hass, False); await house.start(tv, atv="off", home=True)
    await open_app(hass); await later(house, 2)
    assert house.keys == ["wakeup", "YouTube"]


@pytest.mark.parametrize("atv", ["off", "paused"])
@pytest.mark.parametrize("gap", [0.1, 0.5, 1, 1.5, 2, 2.5, 3, 3.5, 4, 5])
async def test_on_and_then_an_app_ends_in_the_app(hass, house, atv, gap):
    house.lag = 2
    tv = Tv(hass, False); await house.start(tv, atv=atv, home=True)
    on = hass.async_create_task(ask(hass, "horus_living_remote_power", "on")); await asyncio.sleep(gap / SPEED)
    await open_app(hass); assert await on == "confirmed"; await later(house, 3)
    assert house.keys[-1] == "YouTube" and house.keys.count("menu down") == house.keys.count("menu up")


async def test_an_app_and_then_on_stays_in_the_app(hass, house):
    tv = Tv(hass, False, delay=6); await house.start(tv, atv="off", home=True)
    await open_app(hass); await ask(hass, "horus_living_remote_power", "on"); await later(house, 4)
    assert "menu down" not in house.keys and "YouTube" in house.keys


@pytest.mark.parametrize("second", ["on", "off"])
@pytest.mark.parametrize("gap", [0.2, 0.5, 0.9])
async def test_a_second_press_never_leaves_the_key_down(hass, house, second, gap):
    tv = Tv(hass, True); await house.start(tv, atv="paused", home=True)
    first = hass.async_create_task(ask(hass, "horus_living_remote_power", "on"))
    for _ in range(100):
        if house.keys: break
        await asyncio.sleep(0.001)
    await asyncio.sleep(gap / SPEED)
    await asyncio.gather(first, ask(hass, "horus_living_remote_power", second), return_exceptions=True); await later(house, 2)
    assert house.keys == ["menu down", "menu up"] + (["suspend"] if second == "off" else [])


@pytest.mark.parametrize("state", ["unavailable", "unknown"])
async def test_a_tv_that_does_not_report_does_not_count_as_off(hass, house, state):
    tv = Tv(hass, True); await house.start(tv, atv="playing", home=True); hass.states.async_set(LIVING, state)
    await ask(hass, "horus_living_remote_power", "on"); await later(house, 1)
    assert house.sent == []


async def test_a_second_on_does_not_interrupt_what_was_just_started(hass, house):
    """The TV is on, but Home Assistant has not heard it yet."""
    house.hdmi = False
    tv = Tv(hass, False, delay=15); await house.start(tv, atv="off", home=True)
    first = hass.async_create_task(ask(hass, "horus_living_remote_power", "on")); await later(house, 2)
    hass.states.async_set(ATV, "playing"); assert hass.states.get(LIVING).state == "off"
    await ask(hass, "horus_living_remote_power", "on"); await asyncio.gather(first, return_exceptions=True); await later(house, 3)
    assert house.keys.count("menu down") == 1


@pytest.mark.parametrize("lag", [0, 1, 2.5])
@pytest.mark.parametrize("gap", [0.3, 1, 2, 3, 5])
async def test_on_soon_after_off_wakes_it_and_goes_home(hass, house, lag, gap):
    house.lag = lag
    tv = Tv(hass, True); await house.start(tv, atv="paused", home=True)
    first = hass.async_create_task(ask(hass, "horus_living_remote_power", "off")); await asyncio.sleep(gap / SPEED)
    assert await ask(hass, "horus_living_remote_power", "on") == "confirmed"; await asyncio.gather(first, return_exceptions=True)
    await later(house, 3); assert tv.on and house.keys == ["suspend", "wakeup", "menu down", "menu up"]


async def test_off_during_the_pause_after_waking_drops_the_home_request_before_it_sends_sleep(hass, house):
    tv = Tv(hass, True); await house.start(tv, atv="off", home=True)
    first = hass.async_create_task(ask(hass, "horus_living_remote_power", "on")); await asyncio.sleep(0.5 / SPEED)
    assert house.keys == ["wakeup"] and hass.states.get("script." + H.HOME).state == "on"
    assert await ask(hass, "horus_living_remote_power", "off") == "confirmed"
    await asyncio.gather(first, return_exceptions=True); await later(house, 3)
    assert house.keys == ["wakeup", "suspend"] and not tv.on


async def test_off_drops_a_home_request_that_still_waits(hass, house):
    house.hdmi = house.answers = False
    tv = Tv(hass, False); await house.start(tv, atv="unavailable", home=True)
    first = hass.async_create_task(ask(hass, "horus_living_remote_power", "on")); await asyncio.sleep(1 / SPEED)
    assert hass.states.get("script." + H.HOME).state == "on"
    second = hass.async_create_task(ask(hass, "horus_living_remote_power", "off")); await asyncio.sleep(1 / SPEED)
    assert hass.states.get("script." + H.HOME).state == "off"
    hass.states.async_set(ATV, "idle"); await asyncio.gather(first, second, return_exceptions=True)
    assert "menu" not in house.sent


async def test_an_apple_tv_that_never_answers_does_not_stop_the_tv(hass, house):
    house.hdmi = house.answers = False
    tv = Tv(hass, False); await house.start(tv, atv="unavailable", home=True)
    assert await ask(hass, "horus_living_remote_power", "on") == "confirmed" and tv.on
    await asyncio.sleep(22 / SPEED); assert "menu" not in house.sent and hass.states.get("script." + H.HOME).state == "off"


async def test_off_is_as_before(hass, house):
    tv = Tv(hass, True); await house.start(tv, atv="playing", home=True)
    assert await ask(hass, "horus_living_remote_power", "off") == "confirmed"
    assert (tv.on, tv.keys, house.sent) == (False, 0, ["suspend"])


async def test_the_command_is_one_home_assistant_accepts(hass):
    """Home Assistant's own remote.send_command, not the stub above: its checks must let this through."""
    assert await async_setup_component(hass, "remote", {})
    schema = hass.services.async_services()["remote"]["send_command"].schema
    data = H.created()[H.KEY]["sequence"][-1]["data"]
    assert data == {"command": "menu", "hold_secs": 1}
    checked = schema({"entity_id": [R.ATV_REMOTE], **data})
    assert checked["command"] == ["menu"] and checked["hold_secs"] == 1
